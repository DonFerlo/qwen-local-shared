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
import browser
import web_access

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
EXIT_PLAN = tool("exit_plan_mode", "Plan mode only: present your finished plan (Markdown, numbered steps) for the "
                 "user to approve before you change anything.", ["plan"], plan="string")
WEB_TOOLS = [*web_access.SCHEMA, *browser.SCHEMA]
TOOLS = [*FILE_TOOLS, RUN_COMMAND, TODO_WRITE, *WEB_TOOLS]
PLAN_TOOLS = [t for t in FILE_TOOLS if t["function"]["name"] in ("list_directory", "read_file", "search_files")]
PLAN_TOOLS += [TODO_WRITE, *WEB_TOOLS, EXIT_PLAN]
NAMES = {t["function"]["name"] for t in [*TOOLS, EXIT_PLAN]}
MAX_STEPS = 60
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


class Steered(Exception):
    """The user sent a message while the model was writing: stop this answer so the next one can read it."""


STEER_NOTE = "[The user added this while you were working. Take it into account and carry on with the task.]"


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


class Agent:
    def __init__(self, folder, settings, port, key, ui=None, permissions=None):
        self.folder = Path(folder).resolve()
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
        self.inbox = []          # messages the user sent while the model was working
        self.streaming = False   # True while an answer is being written: a message then pauses it
        self.paused = False

    # --- steering ---------------------------------------------------------------------------------------------
    def steer(self, text):
        """Add a message to the task in progress. While the model is writing, its answer stops at once and the next
        one reads the message; while a tool runs, the tool finishes first. Called from the UI's tick."""
        text = text.strip()
        if not text:
            return
        self.inbox.append(text)
        if self.streaming:
            raise Steered()

    def deliver(self):
        """Put waiting messages into the conversation, before the model's next answer."""
        if not self.inbox:
            return
        text = STEER_NOTE + "\n" + "\n\n".join(self.inbox)
        self.inbox.clear()
        self.messages.append({"role": "user", "content": text})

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
        prompt = ("You are qwen-local, a coding assistant that runs fully offline on the user's Windows PC. "
                  f"You work in the folder {self.folder}. File paths in tools are relative to it. "
                  "Use the tools to look at files before answering questions about them or changing them. "
                  "Prefer edit_file for small changes and write_file for new files. run_command runs Windows "
                  "PowerShell in the folder: use it for tests, builds and other checks. After changing code, run "
                  "the project's tests when it has any. Keep changes minimal and focused on the request. Do not "
                  "commit to git unless the user asks. If the user declines an action, follow their feedback or "
                  "ask how to proceed instead of retrying it. For tasks with three or more steps, keep a checklist "
                  "with todo_write. When you finish, say briefly what you changed and what you checked. Use Markdown "
                  "and fenced code blocks.\nToday is " + dt.date.today().strftime("%A, %d %B %Y") + ".")
        prompt += ("\n\nYou can search the web with web_search and read pages with read_page when the task needs "
                   "current information or documentation. " + browser.PROMPT)
        if self.settings.get("tor"):
            prompt += " The browser goes through Tor, so pages load slowly and some sites block it."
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
        self.streaming = show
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
        except Steered:
            stream.cancel()
            self.paused = True
            self.totals["seconds"] += time.monotonic() - started
            return content, []
        finally:
            self.streaming = False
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
    def turn(self, text):
        """Answer one user message, running tools until the model stops calling them."""
        if self.needs_compaction():
            self.compact()
        self.totals["turns"] += 1
        self.messages.append({"role": "user", "content": text})
        previous, repeats = None, 0
        for _ in range(MAX_STEPS):
            if self.needs_compaction():
                self.compact()
                self.messages.append({"role": "user", "content": "Continue the task described in the summary."})
            self.deliver()
            try:
                content, calls = self.complete(self.body(self.messages))
            except Interrupted as stop:
                if str(stop):
                    self.messages.append({"role": "assistant", "content": str(stop) + "\n\n[stopped by the user]"})
                raise
            if self.paused:                     # the user added a message: keep what was written, then read it
                self.paused = False
                if content.strip():
                    self.messages.append({"role": "assistant", "content": content + "\n\n[paused: the user added a "
                                                                                       "message]"})
                    self.ui.answer_done(content.rstrip() + " …")
                continue
            message = {"role": "assistant", "content": content}
            if calls:
                message["tool_calls"] = calls
            self.messages.append(message)
            if not calls:
                self.ui.answer_done(content)
                if self.inbox:                  # it arrived as the answer finished: answer that too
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
        if name == "search_files":
            hint = self.search_hint(str(args.get("query", "")))
            if hint:
                self.ui.tool_finished(name, args, hint, False)
                return hint, False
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
            if name in web_access.NAMES:
                result, ok = self.web(name, args), True
            elif name in browser.NAMES:
                result = browser.run_browser_tool(name, args, tor=bool(self.settings.get("tor")),
                                                  limit=self.page_limit(), tick=self.ui.tick, status=self.ui.notice)
                ok = True
            elif name == "run_command":
                result = run_command(self.folder, args["command"], args.get("timeout", 120), self.ui.tick)
                ok = result.endswith("[exit code 0]")
            else:
                result, ok = run_tool(self.folder, name, args), True
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            result, ok = f"Error: {exc}", False
        self.ui.tool_finished(name, args, result, ok)
        return result, False

    def page_limit(self):
        """At most a quarter of the context for one page or DevTools panel (about 3.2 characters a token)."""
        return int(self.settings["context"] * 3.2 / 4)

    def web(self, name, args):
        """web_search and read_page, in a thread so Esc still stops the turn."""
        cancelled, box = threading.Event(), {}

        def work():
            try:
                box["result"] = web_access.run_web_tool(name, args, cancelled, self.page_limit())
            except Exception as exc:
                box["error"] = exc
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            while worker.is_alive():
                self.ui.tick()
                worker.join(.05)
        except KeyboardInterrupt:
            cancelled.set()
            raise
        if "error" in box:
            raise box["error"]
        return box["result"]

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
