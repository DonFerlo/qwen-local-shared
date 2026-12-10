"""The qwen-local agent: conversation, tool loop and tools. No terminal code, so it can be tested with a fake server."""
import base64
import datetime as dt
import http.client
import json
import queue
import socket
import subprocess
import threading
import time
from pathlib import Path

import psutil

from engine_core import COMPACT_PROMPT, sampling, xml_calls
from project import SCHEMA as FILE_TOOLS, run_tool, tool

RUN_COMMAND = tool("run_command", "Run one Windows PowerShell command in the project folder, with user approval. "
                   "Use it for tests, builds, git status and similar checks. Returns the output and exit code. "
                   "timeout is in seconds (default 120, at most 600).", ["command"], command="string",
                   timeout="integer")
TOOLS = [*FILE_TOOLS, RUN_COMMAND]
NAMES = {t["function"]["name"] for t in TOOLS}
APPROVAL = {"write_file": "edits", "edit_file": "edits", "run_command": "commands"}
MAX_STEPS = 40
MAX_REPEATS = 4
COMPACT_AT = .8
HEAD, TAIL = 4000, 12000
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")


class Interrupted(Exception):
    """The user pressed Ctrl+C; the conversation was left in a valid state."""


class UI:
    """What the agent tells the interface. The CLI and the tests override these."""
    def delta(self, kind, text): pass            # kind: "thought" or "content"
    def answer_done(self, content): pass
    def tool_started(self, name, args): pass
    def tool_finished(self, name, args, result, ok): pass
    def approve(self, name, args): return "n"    # "y", "n" or "a" (always, for this kind of action)
    def notice(self, text): pass
    def stats(self, timings, context_tokens): pass


class ChatStream:
    """Streams one chat completion. A background thread reads the socket; the caller's thread consumes the
    events, so Ctrl+C reaches it between events."""

    def __init__(self, port, key, body):
        self.events = queue.Queue()
        self.cancelled = False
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
            try:
                kind, event = self.events.get(timeout=.1)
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


def run_command(folder, command, timeout=120):
    """Run a PowerShell command in folder. Ctrl+C (KeyboardInterrupt) kills it and propagates."""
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
            if time.monotonic() > deadline:
                timed_out = True
                kill_tree(proc)
                break
            time.sleep(.05)
    except KeyboardInterrupt:
        kill_tree(proc)
        raise
    proc.wait()
    reader.join(2)
    output = cap(b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n").strip())
    status = f"[timed out after {timeout} s and stopped]" if timed_out else f"[exit code {proc.returncode}]"
    return (output + "\n" if output else "") + status


class Agent:
    def __init__(self, folder, settings, port, key, ui=None):
        self.folder = Path(folder).resolve()
        self.settings = settings
        self.port, self.key = port, key
        self.ui = ui or UI()
        self.effort = settings.get("effort", "low")
        self.messages = []
        self.summary = ""
        self.allowed = set()
        self.context_tokens = 0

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
                  "commit to git unless the user asks. The user approves each edit and command; if they decline "
                  "one, ask how to proceed instead of retrying it. When you finish, say briefly what you changed "
                  "and what you checked. Use Markdown and fenced code blocks.\n"
                  "Today is " + dt.date.today().strftime("%A, %d %B %Y") + ".")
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
            body["tools"] = TOOLS
        return body

    def complete(self, body, show=True):
        """Stream one answer. Returns (content, tool_calls). Ctrl+C raises Interrupted with the partial content."""
        stream = ChatStream(self.port, self.key, body)
        content, calls, timings = "", {}, None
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
        result = [calls[i] for i in sorted(calls)]
        if not result and "<tool_call>" in content:
            content, result = xml_calls(content, NAMES)
        for call in result:
            call["id"] = call["id"] or f"call_{len(self.messages)}_{call['function']['name']}"
        if show and timings:
            self.ui.stats(timings, self.context_tokens)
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

    def clear(self):
        self.messages, self.summary, self.context_tokens = [], "", 0

    def run_tool(self, name, args):
        if name == "run_command":
            return run_command(self.folder, args["command"], args.get("timeout", 120))
        return run_tool(self.folder, name, args)

    def turn(self, text):
        """Answer one user message, running tools until the model stops calling them."""
        if self.needs_compaction():
            self.compact()
        self.messages.append({"role": "user", "content": text})
        previous, repeats = None, 0
        for _ in range(MAX_STEPS):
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
                    self.reply(call, self.execute(name, args))
                    pending.pop(0)
            except KeyboardInterrupt:
                for c in pending:
                    self.reply(c, "Interrupted by the user.")
                raise Interrupted("")
        self.ui.notice(f"Stopped after {MAX_STEPS} tool steps. Send a message to continue.")
        return None

    def execute(self, name, args):
        if name not in NAMES:
            return f"Error: unknown tool {name}."
        if not isinstance(args, dict):
            return "Error: the arguments were not valid JSON."
        kind = APPROVAL.get(name)
        if kind and kind not in self.allowed:
            answer = self.ui.approve(name, args)
            if answer == "a":
                self.allowed.add(kind)
            elif answer != "y":
                self.ui.tool_finished(name, args, "declined", False)
                return "The user declined this action."
        self.ui.tool_started(name, args)
        try:
            result = self.run_tool(name, args)
            ok = not (name == "run_command" and not result.endswith("[exit code 0]"))
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            result, ok = f"Error: {exc}", False
        self.ui.tool_finished(name, args, result, ok)
        return result

    def reply(self, call, result):
        self.messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"],
                              "content": result})
