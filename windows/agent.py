"""The qwen-local agent: conversation, tool loop and tools. No terminal code, so it can be tested with a fake server."""
import base64
import datetime as dt
import http.client
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import psutil

from agent_tools import READ_ONLY, SCHEMA as FILE_TOOLS, Files, tool
from engine_core import COMPACT_PROMPT, DATA, HERE, sampling, xml_calls
from permissions import Permissions, command_prefix

RUN_COMMAND = tool("run_command", "Run one Windows PowerShell command in the project folder: tests, builds, scripts, "
                   "git status. Returns the output and the exit code. timeout is in seconds (default 120, at most 600). "
                   "Do not start servers or programs that wait for input.", ["command"],
                   {"command": {"type": "string"}, "timeout": {"type": "integer"}})
SKILL = tool("skill", "Load a skill: a step-by-step method for a kind of task (see Skills in your instructions). "
             "Call it before starting a task that matches a skill, then follow it.", ["name"],
             {"name": {"type": "string"}})
TODO_WRITE = {"type": "function", "function": {
    "name": "todo_write",
    "description": "Replace the visible task checklist. Use it for tasks with three or more steps: list the steps, "
                   "keep exactly one in_progress while you work on it, and mark each completed as soon as it is done.",
    "parameters": {"type": "object", "required": ["todos"], "properties": {"todos": {
        "type": "array", "items": {"type": "object", "required": ["content", "status"], "properties": {
            "content": {"type": "string"},
            "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}}}}}}}}
EXIT_PLAN = tool("exit_plan_mode", "Plan mode only: present your finished plan (Markdown, numbered steps) for the "
                 "user to approve before you change anything.", ["plan"], {"plan": {"type": "string"}})
TOOLS = [*FILE_TOOLS, RUN_COMMAND, TODO_WRITE, SKILL]
PLAN_TOOLS = [t for t in FILE_TOOLS if t["function"]["name"] in READ_ONLY] + [TODO_WRITE, SKILL, EXIT_PLAN]
NAMES = {t["function"]["name"] for t in [*TOOLS, EXIT_PLAN]}
MAX_STEPS = 60
# When the conversation passes this share of the context, old tool results are replaced by a short note (like
# Claude Code's context clearing). It happens at once for all of them, so the prompt cache is rebuilt only rarely.
CLEAR_AT, KEEP_RESULTS = .5, 6
CLEARED = "[Old tool result cleared to save context. Run the tool again if you need it.]"
MAX_REPEATS = 4
COMPACT_AT = .8
HEAD, TAIL = 4000, 12000
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
INIT_PROMPT = ("Look at this project and write an AGENTS.md file in its root for future coding sessions. Include: "
               "what the project is, how to install, build, run and test it (exact commands), the layout of the main "
               "folders and files, and the coding conventions you can see. Keep it under 60 lines and only state "
               "what you checked in the files. If AGENTS.md already exists, improve it instead.")


def first_line(*command):
    try:
        out = subprocess.run(command, capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (out.stdout + out.stderr).strip()
    return text.splitlines()[0] if out.returncode == 0 and text else None


_TOOLCHAIN = None


def toolchain():
    """Which language tools work on this PC, found once per process (Claude Code puts the same in its prompt)."""
    global _TOOLCHAIN
    if _TOOLCHAIN is None:
        notes = []
        working = next(((cmd, v) for cmd in ("python", "py", "python3") if shutil.which(cmd)
                        and (v := first_line(cmd, "--version"))), None)
        if working:
            notes.append(f"Python: run it with `{working[0]}` ({working[1]})."
                         + (" The `python` command does not work on this PC." if working[0] != "python" else ""))
        else:
            notes.append("Python is not installed.")
        node = shutil.which("node") and first_line("node", "--version")
        notes.append(f"Node.js {node} with npm." if node else "Node.js is not installed.")
        git = shutil.which("git") and first_line("git", "--version")
        if git:
            notes.append(git.replace("git version", "Git") + ".")
        _TOOLCHAIN = " ".join(notes)
    return _TOOLCHAIN


def skill_dirs(folder):
    """Built-in skills, then the user's, then the project's (later ones win). Claude's SKILL.md format."""
    return [HERE / "skills", DATA / "skills", folder / ".qwen" / "skills", folder / ".claude" / "skills"]


def load_skills(folder):
    skills = {}
    for base in skill_dirs(folder):
        for path in sorted(base.glob("*/SKILL.md")) if base.is_dir() else []:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            match = re.match(r"---\s*\n(.*?)\n---\s*\n(.*)", text, re.S)
            meta = dict(re.findall(r"^(\w+):\s*(.+)$", match[1], re.M)) if match else {}
            name = meta.get("name", path.parent.name).strip().strip("\"'")
            skills[name] = dict(description=meta.get("description", "").strip().strip("\"'")[:300],
                                body=(match[2] if match else text).strip()[:12000])
    return skills


class Interrupted(Exception):
    """The user stopped the answer (Esc or Ctrl+C); the conversation was left in a valid state."""


class UI:
    """What the agent tells the interface. The CLI and the tests override these."""
    def delta(self, kind, text): pass                  # kind: "thought" or "content"
    def answer_done(self, content): pass
    def tool_started(self, name, args): pass
    def tool_finished(self, name, args, result, ok): pass
    def approve(self, name, args, rule): return "no", ""   # ("yes" | "always" | "no", feedback)
    def approve_plan(self, plan): return "keep", ""      # ("auto" | "manual" | "keep", feedback)
    def todos(self, items): pass
    def mode_changed(self, mode): pass
    def notice(self, text): pass
    def stats(self, timings, context_tokens, usage): pass
    def tick(self): pass                                # raise KeyboardInterrupt to stop


class ChatStream:
    """Streams one chat completion. A background thread reads the socket; the caller's thread consumes the
    events and calls tick() in between, so Esc and Ctrl+C reach it."""

    def __init__(self, port, key, body, tick=lambda: None):
        self.events = queue.Queue()
        self.cancelled = False
        self.tick = tick
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3600)
        self.thread = threading.Thread(target=self._read, args=(key, body), daemon=True)
        self.thread.start()

    def _read(self, key, body):
        try:
            self.conn.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                              {"Content-Type": "application/json", "Authorization": "Bearer " + key})
            reply = self.conn.getresponse()
            if reply.status != 200:
                raise RuntimeError(reply.read().decode(errors="replace")[:1200])
            for line in reply:
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    self.events.put(("done", None))
                    return
                event = json.loads(data)
                if "error" in event:
                    raise RuntimeError(str(event["error"]))
                self.events.put(("event", event))
            raise RuntimeError("The connection ended before the answer finished.")
        except Exception as exc:
            if not self.cancelled:
                self.events.put(("error", str(exc)))
        finally:
            self.conn.close()

    def cancel(self):
        self.cancelled = True
        if self.conn.sock:
            try:
                self.conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def __iter__(self):
        while True:
            self.tick()
            try:
                kind, event = self.events.get(timeout=.05)
            except queue.Empty:
                continue
            if kind == "done":
                return
            if kind == "error":
                raise RuntimeError(event)
            yield event


def kill_tree(proc):
    try:
        for child in psutil.Process(proc.pid).children(recursive=True):
            child.kill()
    except psutil.Error:
        pass
    proc.kill()


def cap(text):
    if len(text) <= HEAD + TAIL:
        return text
    return text[:HEAD] + f"\n[... {len(text) - HEAD - TAIL} characters omitted ...]\n" + text[-TAIL:]


def run_command(folder, command, timeout=120, tick=lambda: None):
    """Run a PowerShell command in folder. A KeyboardInterrupt (Ctrl+C, or Esc via tick) kills it and propagates."""
    timeout = max(1, min(600, int(timeout or 120)))
    script = ("$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "$OutputEncoding=[Text.Encoding]::UTF8\n" + command)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-EncodedCommand", encoded], cwd=folder, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
    chunks = []
    reader = threading.Thread(target=lambda: chunks.extend(iter(lambda: proc.stdout.read(8192), b"")), daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while proc.poll() is None:
            tick()
            if time.monotonic() > deadline:
                timed_out = True
                kill_tree(proc)
                break
            time.sleep(.05)
    except KeyboardInterrupt:
        kill_tree(proc)
        raise
    finally:
        proc.wait()
        reader.join(2)
        proc.stdout.close()
    output = cap(b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n").strip())
    status = f"[timed out after {timeout} s and stopped]" if timed_out else f"[exit code {proc.returncode}]"
    return (output + "\n" if output else "") + status


class Agent:
    def __init__(self, folder, settings, port, key, ui=None, permissions=None):
        self.folder = Path(folder).resolve()
        self.settings = settings
        self.port, self.key = port, key
        self.ui = ui or UI()
        self.permissions = permissions or Permissions(self.folder)
        self.files = Files(self.folder)
        self.skills = load_skills(self.folder)
        self.effort = settings.get("effort", "low")
        self.messages = []
        self.summary = ""
        self.todos = []
        self.context_tokens = 0
        self.totals = dict(prompt=0, completion=0, seconds=0.0, turns=0)

    # --- state ------------------------------------------------------------------------------------------------
    def state(self):
        return dict(messages=self.messages, summary=self.summary, todos=self.todos, effort=self.effort,
                    context_tokens=self.context_tokens)

    def restore(self, data):
        self.messages = data.get("messages", [])
        self.summary = data.get("summary", "")
        self.todos = data.get("todos", [])
        self.effort = data.get("effort", self.effort)
        self.context_tokens = data.get("context_tokens", 0)

    def clear(self):
        self.messages, self.summary, self.todos, self.context_tokens = [], "", [], 0

    # --- requests ---------------------------------------------------------------------------------------------
    def instructions(self):
        for name in INSTRUCTION_FILES:
            path = self.folder / name
            if path.is_file():
                try:
                    return name, path.read_text(encoding="utf-8", errors="replace")[:20000]
                except OSError:
                    pass
        return None, ""

    def system_prompt(self):
        prompt = f"""You are qwen-local, a coding agent running offline on the user's Windows PC. You help with software \
tasks in the project folder {self.folder}: fixing bugs, adding features, refactoring and explaining code. Tool paths \
are relative to that folder.

# How you work
1. Understand the task. If it is ambiguous in a way that matters, ask one short question; otherwise go ahead.
2. Investigate before changing anything: locate the relevant code with grep and glob, then read it. For a bug, \
reproduce it first (run the failing test or command) and trace it to its root cause. Fix the cause where it lives, \
not the symptom, and check the other code that uses what you change.
3. For tasks with three or more steps, write a checklist with todo_write first. Keep exactly one item in_progress \
and mark each item completed as soon as it is done.
4. Make the smallest change that fully solves the task, in the style of the surrounding code. Do not edit tests to \
make them pass unless asked, and do not add features nobody asked for.
5. Verify: run the tests or the program after your change and read the output. If something fails, fix it and run \
it again. Never say something works without having checked it.
6. Finish with a short report: the cause or what you built, the files you changed, and how you verified it.

# Tools
- grep finds code by content and glob finds files by name: use them instead of reading whole folders.
- read_file shows line numbers. Read only the part you need of a long file (offset, limit). You must read a file \
before editing or overwriting it.
- edit_file replaces an exact, unique piece of text: copy it from read_file without the line-number prefixes.
- run_command runs one PowerShell command in the project folder.
- When several lookups are independent, request them in the same step.
- Skills are step-by-step methods. When a task matches one, call skill with its name first and follow it.

# Style
Be concise and direct. Use Markdown, fenced code blocks, and file references like src/app.py:42. Do not commit to \
git unless asked. If the user declines an action, follow their feedback or ask how to proceed instead of retrying.

# Environment
Windows PowerShell. {toolchain()}{" The folder is a git repository." if (self.folder / ".git").exists() else ""}
Today is {dt.date.today().strftime("%A, %d %B %Y")}."""
        if self.skills:
            prompt += "\n\n# Skills\n" + "\n".join(f"- {name}: {s['description']}" for name, s in self.skills.items())
        if self.permissions.mode == "plan":
            prompt += ("\n\nPlan mode is on. You may only read and search files; do not edit files or run commands. "
                       "Investigate what you need, then call exit_plan_mode with a concise numbered plan; put the plan "
                       "only there, not in your message. The user approves it before anything changes.")
        name, text = self.instructions()
        if text:
            prompt += f"\n\nProject instructions from {name}:\n{text}"
        if self.summary:
            prompt += ("\n\nSummary of the earlier part of this session (those messages are no longer shown):\n"
                       + self.summary)
        return prompt

    def body(self, messages, effort=None, tools=True):
        body = dict(model="local", stream=True, stream_options={"include_usage": True},
                    messages=[{"role": "system", "content": self.system_prompt()}, *messages],
                    **sampling(effort or self.effort))
        if tools:
            body["tools"] = PLAN_TOOLS if self.permissions.mode == "plan" else TOOLS
        return body

    def complete(self, body, show=True):
        """Stream one answer. Returns (content, tool_calls). Esc/Ctrl+C raises Interrupted with the partial content."""
        stream = ChatStream(self.port, self.key, body, self.ui.tick)
        content, calls, timings, usage = "", {}, None, None
        started = time.monotonic()
        try:
            for event in stream:
                choice = next(iter(event.get("choices", [])), {})
                delta = choice.get("delta", {})
                for d in delta.get("tool_calls") or []:
                    call = calls.setdefault(d.get("index", 0), {"id": "", "type": "function",
                                                                "function": {"name": "", "arguments": ""}})
                    call["id"] = d.get("id") or call["id"]
                    for field in ("name", "arguments"):
                        call["function"][field] += (d.get("function") or {}).get(field) or ""
                if delta.get("reasoning_content") and show:
                    self.ui.delta("thought", delta["reasoning_content"])
                if delta.get("content"):
                    content += delta["content"]
                    if show:
                        self.ui.delta("content", delta["content"])
                if event.get("usage"):
                    usage = event["usage"]
                    self.context_tokens = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
                timings = event.get("timings") or timings
        except KeyboardInterrupt:
            stream.cancel()
            raise Interrupted(content)
        if usage:
            self.totals["prompt"] += (timings or {}).get("prompt_n", usage.get("prompt_tokens", 0))
            self.totals["completion"] += usage.get("completion_tokens", 0)
        self.totals["seconds"] += time.monotonic() - started
        result = [calls[i] for i in sorted(calls)]
        if not result and "<tool_call>" in content:
            content, result = xml_calls(content, NAMES)
        for n, call in enumerate(result):
            call["id"] = call["id"] or f"call_{len(self.messages)}_{n}"
        if show and timings:
            self.ui.stats(timings, self.context_tokens, usage or {})
        return content, result

    def clear_old_results(self):
        """Replace all but the newest tool results with a note once the context is half full."""
        if self.context_tokens <= CLEAR_AT * self.settings["context"]:
            return False
        results = [m for m in self.messages if m["role"] == "tool" and m["content"] != CLEARED]
        cleared = 0
        for m in results[:-KEEP_RESULTS]:
            if len(m["content"]) > 400:
                m["content"] = CLEARED
                cleared += 1
        if cleared:
            self.ui.notice(f"Cleared {cleared} old tool results to free up context.")
            self.context_tokens = 0  # measured again by the next request
        return bool(cleared)

    def needs_compaction(self):
        return self.context_tokens > COMPACT_AT * self.settings["context"]

    def compact(self):
        """Replace the conversation with a summary written by the model."""
        if not self.messages:
            return False
        body = self.body([*self.messages, {"role": "user", "content": COMPACT_PROMPT}], effort="off", tools=False)
        body.update(max_tokens=2000, temperature=.3, top_p=.8, presence_penalty=0)
        self.ui.notice("Compacting the conversation…")
        summary, _ = self.complete(body, show=False)
        self.summary, self.messages = summary.strip(), []
        self.context_tokens = int(len(self.system_prompt()) / 3.2)
        return True

    # --- the loop ---------------------------------------------------------------------------------------------
    def turn(self, text):
        """Answer one user message, running tools until the model stops calling them."""
        if self.needs_compaction():
            self.compact()
        self.totals["turns"] += 1
        self.messages.append({"role": "user", "content": text})
        previous, repeats = None, 0
        for _ in range(MAX_STEPS):
            self.clear_old_results()
            if self.needs_compaction():
                self.compact()
                self.messages.append({"role": "user", "content": "Continue the task described in the summary."})
            try:
                content, calls = self.complete(self.body(self.messages))
            except Interrupted as stop:
                if str(stop):
                    self.messages.append({"role": "assistant", "content": str(stop) + "\n\n[stopped by the user]"})
                raise
            message = {"role": "assistant", "content": content}
            if calls:
                message["tool_calls"] = calls
            self.messages.append(message)
            if not calls:
                self.ui.answer_done(content)
                return content
            if content:
                self.ui.answer_done(content)
            pending = list(calls)
            try:
                while pending:
                    call = pending[0]
                    name = call["function"]["name"]
                    try:
                        args = json.loads(call["function"]["arguments"] or "{}")
                    except ValueError:
                        args = None
                    signature = (name, call["function"]["arguments"])
                    repeats = repeats + 1 if signature == previous else 1
                    previous = signature
                    if repeats >= MAX_REPEATS:
                        self.ui.notice(f"Stopped: the model called {name} with the same arguments {MAX_REPEATS} "
                                       "times in a row.")
                        for c in pending:
                            self.reply(c, "Stopped: this call was repeated too often.")
                        return None
                    result, stop = self.execute(name, args)
                    self.reply(call, result)
                    pending.pop(0)
                    if stop:
                        for c in pending:
                            self.reply(c, "Skipped: the user stopped to give feedback.")
                        pending = []
            except KeyboardInterrupt:
                for c in pending:
                    self.reply(c, "Interrupted by the user.")
                raise Interrupted("")
        self.ui.notice(f"Stopped after {MAX_STEPS} tool steps. Send a message to continue.")
        return None

    def execute(self, name, args):
        """Run one tool call. Returns (result text, whether to skip the remaining calls of this step)."""
        if name not in NAMES:
            return f"Error: unknown tool {name}.", False
        if not isinstance(args, dict):
            return "Error: the arguments were not valid JSON.", False
        if name == "exit_plan_mode":
            return self.exit_plan(str(args.get("plan", ""))), False
        if name == "todo_write":
            return self.write_todos(args.get("todos")), False
        if name == "skill":
            found = self.skills.get(str(args.get("name", "")).strip())
            self.ui.tool_started(name, args)
            result = found["body"] if found else f"No skill named {args.get('name')!r}. Skills: {', '.join(self.skills)}."
            self.ui.tool_finished(name, args, result, bool(found))
            return result, False
        decision = self.permissions.decide(name, args)
        if decision == "deny":
            self.ui.tool_finished(name, args, "plan mode", False)
            return ("Plan mode is on: you may not change files or run commands. Finish investigating and call "
                    "exit_plan_mode with your plan."), False
        if decision == "ask":
            rule = None
            if name == "run_command":
                rule = command_prefix(str(args.get("command", "")))
            answer, feedback = self.ui.approve(name, args, rule)
            if answer == "always":
                if name == "run_command":
                    self.permissions.allow_command(rule)
                else:
                    self.permissions.mode = "accept_edits"
                    self.ui.mode_changed(self.permissions.mode)
            elif answer != "yes":
                self.ui.tool_finished(name, args, "declined", False)
                if feedback:
                    return f"The user declined this action and said: {feedback}", True
                return "The user declined this action. Ask them how to proceed.", True
        self.ui.tool_started(name, args)
        try:
            if name == "run_command":
                result = run_command(self.folder, args["command"], args.get("timeout", 120), self.ui.tick)
                ok = result.endswith("[exit code 0]")
            else:
                result, ok = self.files.run(name, args), True
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            result, ok = f"Error: {exc}", False
        self.ui.tool_finished(name, args, result, ok)
        return result, False

    def write_todos(self, todos):
        if not isinstance(todos, list) or not all(isinstance(t, dict) and t.get("content") for t in todos):
            return "Error: todos must be a list of {content, status} items."
        self.todos = [{"content": str(t["content"]), "status": t.get("status") if t.get("status") in
                       ("pending", "in_progress", "completed") else "pending"} for t in todos]
        self.ui.todos(self.todos)
        return "Checklist updated."

    def exit_plan(self, plan):
        if self.permissions.mode != "plan":
            return "Plan mode is not on; continue with the task."
        answer, feedback = self.ui.approve_plan(plan)
        if answer == "keep":
            return ("The user wants to keep planning" + (f" and said: {feedback}" if feedback else ".")
                    + " Revise the plan and call exit_plan_mode again.")
        self.permissions.mode = "accept_edits" if answer == "auto" else "default"
        self.ui.mode_changed(self.permissions.mode)
        return "The user approved the plan. Plan mode is off: carry it out now, step by step."

    def reply(self, call, result):
        self.messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"],
                              "content": result})
