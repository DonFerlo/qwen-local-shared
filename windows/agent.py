"""The qwen-local agent: conversation, tool loop and tools. No terminal code, so it can be tested with a fake server."""
import base64
import datetime as dt
import functools
import http.client
import json
import os
import queue
import socket
import subprocess
import threading
import time
from pathlib import Path

import psutil

from engine_core import COMPACT_PROMPT, sampling, xml_calls
from permissions import Permissions, command_prefix
from project import SCHEMA as FILE_TOOLS, run_tool, tool

RUN_COMMAND = tool("run_command", "Run one Windows PowerShell command in the project folder. Use it for tests, "
                   "builds, git status and similar checks. Returns the output and exit code. timeout is in seconds "
                   "(default 120, at most 600).", ["command"], command="string", timeout="integer")
TODO_WRITE = {"type": "function", "function": {
    "name": "todo_write",
    "description": "Replace the visible task checklist. Use it for tasks with three or more steps: list the steps, "
                   "keep exactly one in_progress while you work on it, and mark each completed as soon as it is done.",
    "parameters": {"type": "object", "required": ["todos"], "properties": {"todos": {
        "type": "array", "items": {"type": "object", "required": ["content", "status"], "properties": {
            "content": {"type": "string"},
            "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}}}}}}}}
EXPLORE = tool("explore", "Ask a helper to investigate the code and answer one question, such as where something is "
               "handled or how a feature works. It searches and reads with its own fresh context and returns a short "
               "report with file paths and line numbers, so your own context stays small. Use it for broad searches; "
               "read the files it names yourself before you edit them.", ["question"], question="string")
SAVE_NOTE = tool("save_note", "Save one line to this project's notes (.qwen/NOTES.md), which you see in every future "
                 "session: how to build or test the project, where things live, a pitfall you hit. Skip what the "
                 "notes already say.", ["note"], note="string")
EXIT_PLAN = tool("exit_plan_mode", "Plan mode only: present your finished plan (Markdown, numbered steps) for the "
                 "user to approve before you change anything.", ["plan"], plan="string")
TOOLS = [*FILE_TOOLS, RUN_COMMAND, TODO_WRITE, EXPLORE, SAVE_NOTE]
READ_ONLY = [t for t in FILE_TOOLS if t["function"]["name"] in ("list_directory", "read_file", "search_files")]
PLAN_TOOLS = [*READ_ONLY, TODO_WRITE, EXPLORE, SAVE_NOTE, EXIT_PLAN]
HELPER_TOOLS = READ_ONLY
NAMES = {t["function"]["name"] for t in [*TOOLS, EXIT_PLAN]}
EDITS = {"write_file", "edit_file"}
MAX_STEPS = 60
HELPER_STEPS = 15
# A finished answer after code changes is sent back for a check at most this often per message.
VERIFY_NUDGES = 2
DOC_SUFFIXES = {".md", ".txt", ".rst", ".adoc"}
# Long sessions: once past this many tokens, finishing a checklist step clears old tool output (each step then
# starts with a small context); past CLEAR_ALWAYS of the window it is cleared at every step.
CLEAR_FROM, CLEAR_ALWAYS, KEEP_RESULTS = 16000, .5, 6
CLEARED = "[Old tool output cleared to keep the context small; run the tool again if you need it.]"
NOTES = Path(".qwen") / "NOTES.md"
NOTES_CHARS = 6000
MAX_REPEATS = 4
COMPACT_AT = .8
HEAD, TAIL = 4000, 12000
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
INIT_PROMPT = ("Look at this project and write an AGENTS.md file in its root for future coding sessions. Include: "
               "what the project is, how to install, build, run and test it (exact commands), the layout of the main "
               "folders and files, and the coding conventions you can see. Keep it under 60 lines and only state "
               "what you checked in the files. If AGENTS.md already exists, improve it instead.")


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


@functools.lru_cache(maxsize=1)
def main_python():
    """Folders of the PC's main Python (the one `py` starts), or [] when there is none."""
    try:
        exe = subprocess.run(["py", "-c", "import sys; print(sys.executable)"], capture_output=True, text=True,
                             timeout=15, creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return []
    home = Path(exe).parent if exe else None
    return [str(home), str(home / "Scripts")] if home and (home / "python.exe").is_file() else []


def command_env(folder):
    """The environment for the model's commands. Other programs' virtual environments are dropped from PATH and the
    main Python goes first: Hermes puts its own venv early on PATH, so `pip install` would otherwise change Hermes."""
    env = dict(os.environ)
    for name in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    folder = Path(folder).resolve()
    kept = []
    for entry in env.get("PATH", "").split(os.pathsep):
        try:
            path = Path(entry)
            foreign_venv = bool(entry) and (path.parent / "pyvenv.cfg").is_file() and not path.resolve().is_relative_to(folder)
        except OSError:
            foreign_venv = False
        if not foreign_venv:
            kept.append(entry)
    env["PATH"] = os.pathsep.join(main_python() + kept)
    return env


def run_command(folder, command, timeout=120, tick=lambda: None):
    """Run a PowerShell command in folder. A KeyboardInterrupt (Ctrl+C, or Esc via tick) kills it and propagates."""
    timeout = max(1, min(600, int(timeout or 120)))
    script = ("$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "$OutputEncoding=[Text.Encoding]::UTF8\n" + command)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-EncodedCommand", encoded], cwd=folder, env=command_env(folder), stdin=subprocess.DEVNULL,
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


class HelperUI(UI):
    """What an explore helper shows: nothing of its own, but Esc and Ctrl+C still reach it."""
    def __init__(self, parent):
        self.parent = parent

    def tick(self):
        self.parent.tick()


class Agent:
    def __init__(self, folder, settings, port, key, ui=None, permissions=None, role="main"):
        self.folder = Path(folder).resolve()
        self.role = role
        self.settings = settings
        self.port, self.key = port, key
        self.ui = ui or UI()
        self.permissions = permissions or Permissions(self.folder)
        self.effort = settings.get("effort", "low")
        self.messages = []
        self.summary = ""
        self.todos = []
        self.context_tokens = 0
        self.totals = dict(prompt=0, completion=0, seconds=0.0, turns=0)
        self.changes = {}        # files this attempt changed: path -> original bytes, or None if it was new
        self.turn_edits = []     # code files changed while answering the current message
        self.check = None        # exit code of the last command run after the latest edit, None if none ran
        self.nudges = 0
        self.steps_done = 0      # completed checklist items, to notice when a step finishes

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

    def notes(self):
        try:
            return (self.folder / NOTES).read_text(encoding="utf-8", errors="replace")[-NOTES_CHARS:]
        except OSError:
            return ""

    def system_prompt(self):
        if self.role == "helper":
            return (f"You are a code-search helper working in {self.folder}. Answer the question by searching and "
                    "reading files with the tools (file paths are relative to that folder). Then reply in at most "
                    "250 words: the relevant files with line numbers, and how they fit together. Report what you "
                    "found in the files, not guesses, and do not propose changes unless asked.")
        prompt = ("You are qwen-local, a coding assistant that runs fully offline on the user's Windows PC. "
                  f"You work in the folder {self.folder}. File paths in tools are relative to it. "
                  "Use the tools to look at files before answering questions about them or changing them. "
                  "Prefer edit_file for small changes and write_file for new files. run_command runs Windows "
                  "PowerShell in the folder: use it for tests, builds and other checks. After changing code, run "
                  "the project's tests when it has any. Keep changes minimal and focused on the request. Do not "
                  "commit to git unless the user asks. If the user declines an action, follow their feedback or "
                  "ask how to proceed instead of retrying it. For tasks with three or more steps, keep a checklist "
                  "with todo_write. For a bug, first reproduce it with a failing test or a short script, then fix "
                  "the cause and run that check again. For a change across several files, look around first and "
                  "list the steps with todo_write before editing. Use explore for broad questions about the code. "
                  "When you learn something about the project worth knowing next time, save it with save_note. "
                  "When you finish, say briefly what you changed and what you checked. Use Markdown "
                  "and fenced code blocks.\nToday is " + dt.date.today().strftime("%A, %d %B %Y") + ".")
        if self.permissions.mode == "plan":
            prompt += ("\n\nPlan mode is on. You may only read and search files; do not edit files or run commands. "
                       "Investigate what you need, then call exit_plan_mode with a concise numbered plan; put the plan "
                       "only there, not in your message. The user approves it before anything changes.")
        name, text = self.instructions()
        if text:
            prompt += f"\n\nProject instructions from {name}:\n{text}"
        notes = self.notes()
        if notes:
            prompt += f"\n\nYour notes about this project from earlier sessions ({NOTES.as_posix()}):\n{notes}"
        if self.summary:
            prompt += ("\n\nSummary of the earlier part of this session (those messages are no longer shown):\n"
                       + self.summary)
        return prompt

    def body(self, messages, effort=None, tools=True):
        body = dict(model="local", stream=True, stream_options={"include_usage": True},
                    messages=[{"role": "system", "content": self.system_prompt()}, *messages],
                    **sampling(effort or self.effort))
        if tools:
            body["tools"] = (HELPER_TOOLS if self.role == "helper" else
                             PLAN_TOOLS if self.permissions.mode == "plan" else TOOLS)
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
    def ask(self, text):
        """Answer one user message. With settings["attempts"] > 1, an attempt that changed code but did not pass its
        own check is undone (its file edits, and the conversation) and the message is tried again."""
        attempts = max(1, min(5, int(self.settings.get("attempts", 1) or 1)))
        if attempts == 1 or self.permissions.mode == "plan":
            return self.turn(text)
        saved = json.loads(json.dumps(self.state()))
        for n in range(1, attempts + 1):
            self.changes = {}
            answer = self.turn(text)
            if (answer is not None and self.verified()) or n == attempts:
                return answer
            self.ui.notice(f"Attempt {n} of {attempts} did not pass its own check. Undoing its file changes "
                           "and trying again.")
            self.undo_changes()
            self.restore(json.loads(json.dumps(saved)))
            self.ui.todos(self.todos)

    def verified(self):
        """Whether the last message's code changes were followed by a command that passed (or nothing changed)."""
        return not self.turn_edits or self.check == "0"

    def undo_changes(self):
        for path, original in self.changes.items():
            try:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(original)
            except OSError as exc:
                self.ui.notice(f"Could not undo {path.name}: {exc}")
        self.changes = {}

    def verification_nudge(self):
        """A message sending the model back to check its code change, or None when it may finish."""
        if (self.role == "helper" or not self.settings.get("verify", True) or self.permissions.mode == "plan"
                or not self.turn_edits or self.nudges >= VERIFY_NUDGES):
            return None
        files = ", ".join(sorted(set(self.turn_edits))[:5])
        if self.check is None:
            text = (f"You changed {files} but have not run anything since. Before you finish, run the tests or a "
                    "short reproduction that exercises the change, and report the actual result.")
        elif self.check != "0":
            text = ("The last command you ran after your change failed. Fix the problem and run it again; if that "
                    "failure is unrelated to your change (it failed the same way before), say so explicitly.")
        else:
            return None
        self.nudges += 1
        return "Automatic check: " + text

    def clear_old_results(self):
        """Shorten tool results except the most recent ones; they can be fetched again."""
        results = [m for m in self.messages if m["role"] == "tool"]
        for message in results[:-KEEP_RESULTS]:
            content = message["content"]
            if len(content) > 400 and not content.startswith(CLEARED):
                first = content.strip().splitlines()[0][:120] if content.strip() else ""
                message["content"] = CLEARED + (f" It began: {first}" if first else "")

    def turn(self, text):
        """Answer one user message, running tools until the model stops calling them."""
        if self.needs_compaction():
            self.compact()
        self.totals["turns"] += 1
        self.turn_edits, self.check, self.nudges = [], None, 0
        self.messages.append({"role": "user", "content": text})
        previous, repeats = None, 0
        for _ in range(HELPER_STEPS if self.role == "helper" else MAX_STEPS):
            if self.needs_compaction():
                self.compact()
                self.messages.append({"role": "user", "content": "Continue the task described in the summary."})
            elif self.context_tokens > CLEAR_ALWAYS * self.settings["context"]:
                self.clear_old_results()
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
                nudge = self.verification_nudge()
                if nudge:
                    self.ui.notice("Checking the change before finishing…")
                    self.messages.append({"role": "user", "content": nudge})
                    continue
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
        if self.role != "helper":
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
        if name == "explore":
            return self.explore(str(args.get("question", ""))), False
        if name == "search_files":
            hint = self.search_hint(str(args.get("query", "")))
            if hint:
                self.ui.tool_finished(name, args, hint, False)
                return hint, False
        if name == "save_note":
            self.ui.tool_started(name, args)
            result = self.save_note(args.get("note", ""))
            self.ui.tool_finished(name, args, result, not result.startswith("Error"))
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
                if self.turn_edits:
                    self.check = result.rsplit("[exit code ", 1)[-1].rstrip("]") if "[exit code " in result else "timeout"
            else:
                if name in EDITS:
                    self.remember(args.get("path"))
                result, ok = run_tool(self.folder, name, args), True
                if name in EDITS and Path(str(args.get("path", ""))).suffix.lower() not in DOC_SUFFIXES:
                    self.turn_edits.append(str(args.get("path")))
                    self.check = None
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
        done = sum(t["status"] == "completed" for t in self.todos)
        if done > self.steps_done and self.context_tokens > CLEAR_FROM:
            self.clear_old_results()  # a step is finished: the next one starts with a small context
        self.steps_done = done
        return "Checklist updated."

    def search_hint(self, query):
        """The model sometimes searches for a file path as if it were text; say how to do what it meant."""
        q = query.strip().strip("\"'")
        if not q or not any(sep in q for sep in "/\\") and "." not in q:
            return None
        try:
            target = (self.folder / q).resolve()
            if not target.is_relative_to(self.folder):
                return None
            if target.is_file():
                return (f"'{q}' is a file path, and search_files looks for text inside files. Use read_file to see "
                        f"it, or search_files with path='{q}' and the text you are looking for as query.")
            if target.is_dir() and any(sep in q for sep in "/\\"):
                return (f"'{q}' is a folder. Use list_directory to see it, or search_files with path='{q}' and "
                        "the text you are looking for as query.")
        except (OSError, ValueError):
            pass
        return None

    def remember(self, rel):
        """Keep a file's original content the first time this attempt changes it, so the attempt can be undone."""
        try:
            path = (self.folder / str(rel)).resolve()
            if path.is_relative_to(self.folder) and path not in self.changes:
                self.changes[path] = path.read_bytes() if path.is_file() else None
        except OSError:
            pass

    def explore(self, question):
        if not question.strip():
            return "Error: ask a question."
        self.ui.tool_started("explore", {"question": question})
        helper = Agent(self.folder, self.settings, self.port, self.key, HelperUI(self.ui),
                       Permissions(self.folder, "plan"), role="helper")
        helper.effort = "low" if self.effort == "off" else self.effort
        try:
            answer = helper.turn(question)
        except Interrupted:
            raise KeyboardInterrupt
        except Exception as exc:
            answer = f"Error: the helper failed: {exc}"
        for key in ("prompt", "completion", "seconds"):
            self.totals[key] += helper.totals[key]
        result = (answer or "The helper ran out of steps before answering; search more narrowly.").strip()[:4000]
        self.ui.tool_finished("explore", {"question": question}, result, bool(answer))
        return result

    def save_note(self, note):
        note = " ".join(str(note).split())[:300]
        if not note:
            return "Error: the note is empty."
        path = self.folder / NOTES
        existing = self.notes() if path.is_file() else ""
        if note.casefold() in existing.casefold():
            return "That is already in the notes."
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            if not existing:
                stream.write("# Project notes (kept by qwen-local)\n\n")
            stream.write(f"- {note}\n")
        return f"Saved to {NOTES.as_posix()}."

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
