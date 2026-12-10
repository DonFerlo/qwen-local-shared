"""qwen-local: a coding assistant in the terminal, running the local Qwen4 model on this PC.

Usage: qwen-local [folder]     (default: the current folder)
"""
import argparse
import difflib
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
for stream in (sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8", errors="replace")

from prompt_toolkit import PromptSession
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.spinner import Spinner
from rich.text import Text

import engine_core
from agent import APPROVAL, Agent, Interrupted, UI
from engine_core import DATA, EFFORT, load_settings

HELP = """Commands:
  /help                      this list
  /clear                     start a new conversation
  /compact                   summarize the conversation to free context
  /think off|low|high|xhigh  thinking level (now: {effort})
  /exit                      quit (also Ctrl+D or Ctrl+C twice)
Enter sends, Alt+Enter adds a line. Ctrl+C stops an answer or a command."""


def short(text, width=90):
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width - 1] + "…"


class Terminal(UI):
    def __init__(self, console):
        self.console = console
        self.live = None
        self.thought = ""
        self.content = ""
        self.thinking_since = None
        self.thought_for = 0.0
        self.rate = None
        self.context_tokens = 0

    # Streaming: a transient live tail while the answer comes in, then the finished Markdown.
    def tail(self, text, style=""):
        rows = max(3, shutil.get_terminal_size().lines - 4)
        return Text("\n".join(text.splitlines()[-rows:]), style=style)

    def show(self, renderable):
        if self.live is None:
            self.live = Live(renderable, console=self.console, transient=True, refresh_per_second=10)
            self.live.start()
        else:
            self.live.update(renderable)

    def stop_live(self):
        if self.live is not None:
            self.live.stop()
            self.live = None

    def delta(self, kind, text):
        if kind == "thought":
            if self.thinking_since is None:
                self.thinking_since = time.monotonic()
            self.thought += text
            if not self.content:
                self.show(Group(Spinner("dots", text=Text("Thinking…", style="dim")), self.tail(self.thought, "dim")))
            return
        if self.thinking_since is not None and not self.content:
            self.thought_for += time.monotonic() - self.thinking_since
            self.thinking_since = None
        self.content += text
        self.show(self.tail(self.content))

    def end_thinking(self):
        if self.thinking_since is not None:
            self.thought_for += time.monotonic() - self.thinking_since
            self.thinking_since = None
        if self.thought:
            self.console.print(Text(f"✻ Thought for {self.thought_for:.0f}s", style="dim italic"))
        self.thought, self.thought_for = "", 0.0

    def answer_done(self, content):
        self.stop_live()
        self.end_thinking()
        if content.strip():
            self.console.print(Markdown(content.strip()))
        self.content = ""

    def flush(self):
        """After Ctrl+C or an error: drop the live tail but keep what was written."""
        self.stop_live()
        self.end_thinking()
        if self.content.strip():
            self.console.print(Markdown(self.content.strip()))
        self.content = ""

    # Tools
    def label(self, name, args):
        args = args or {}
        path = args.get("path") or "."
        return {"read_file": f"read {path}", "list_directory": f"list {path}",
                "search_files": f"search “{short(args.get('query', ''), 40)}”" + (f" in {path}" if path != "." else ""),
                "write_file": f"write {path}", "edit_file": f"edit {path}",
                "run_command": f"run {short(args.get('command', ''), 80)}"}.get(name, name)

    def tool_started(self, name, args):
        self.flush()
        if name == "run_command":
            self.show(Spinner("dots", text=Text(self.label(name, args), style="cyan")))

    def tool_finished(self, name, args, result, ok):
        self.stop_live()
        line = Text("● ", style="green" if ok else "red")
        line.append(self.label(name, args), style="bold" if ok else "")
        if result == "declined":
            line.append("  declined", style="yellow")
        elif name == "read_file" and ok:
            line.append(f"  ({len(result.splitlines())} lines)", style="dim")
        elif name == "search_files" and ok:
            found = 0 if result == "(no matches)" else len(result.splitlines())
            line.append(f"  ({found} matches)", style="dim")
        elif name == "write_file" and ok:
            line.append(f"  ({len(args.get('content', '').splitlines())} lines)", style="dim")
        elif name == "run_command":
            line.append("  " + result.rsplit("\n", 1)[-1].strip("[]"), style="dim" if ok else "red")
        elif not ok:
            line.append("  " + short(result, 100), style="red")
        self.console.print(line)
        if name == "run_command" and not ok and result != "declined":
            body = result.rsplit("\n", 1)[0].splitlines()[-6:]
            if body:
                self.console.print(Text("\n".join("  " + r for r in body), style="dim"))

    def preview(self, name, args, folder):
        if name == "run_command":
            return Text("  " + args.get("command", ""), style="cyan")
        path = folder / str(args.get("path", ""))
        try:
            old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        except OSError:
            old = ""
        new = (old.replace(args.get("old_text", ""), args.get("new_text", ""), 1) if name == "edit_file"
               else args.get("content", ""))
        lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2))[2:]
        out = Text()
        for row in lines[:40]:
            out.append("  " + row + "\n", style="green" if row.startswith("+") else
                       "red" if row.startswith("-") else "cyan" if row.startswith("@@") else "dim")
        if len(lines) > 40:
            out.append(f"  … {len(lines) - 40} more lines\n", style="dim")
        return out

    def approve(self, name, args):
        self.flush()
        kind = APPROVAL[name]
        title = {"run_command": "Run this command?", "edit_file": f"Edit {args.get('path')}?",
                 "write_file": f"Write {args.get('path')}?"}[name]
        self.console.print(Text(title, style="bold yellow"))
        self.console.print(self.preview(name, args, self.folder))
        while True:
            answer = self.console.input(f"[bold]Allow?[/] \\[y]es / \\[n]o / \\[a]lways allow {kind} this session: ")
            answer = answer.strip().lower()[:1]
            if answer in ("y", "n", "a"):
                return answer

    def notice(self, text):
        self.flush()
        self.console.print(Text(text, style="yellow"))

    def stats(self, timings, context_tokens):
        self.rate = timings.get("predicted_per_second") or self.rate
        self.context_tokens = context_tokens


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qwen-local", description="Coding assistant running Qwen4 35B on this PC.")
    parser.add_argument("folder", nargs="?", default=".", help="project folder (default: current folder)")
    folder = Path(parser.parse_args(argv).folder).resolve()
    if not folder.is_dir():
        print(f"Not a folder: {folder}", file=sys.stderr)
        return 2
    console = Console(highlight=False)
    settings = load_settings()
    console.print(Text.assemble(("qwen-local", "bold"), " · Qwen4 35B on this PC", ("  " + str(folder), "dim")))
    ui = Terminal(console)
    ui.folder = folder

    def connect():
        with console.status("Starting the engine…") as status:
            return engine_core.connect(settings, lambda state, message: status.update(message))

    try:
        try:
            state = connect()
        except RuntimeError as exc:
            console.print(Text(f"The model could not start: {exc}", style="red"))
            console.print(Text(f"Engine log: {DATA / 'server.log'}", style="dim"))
            return 1
        bot = Agent(folder, settings, state["port"], state["key"], ui)
        name, _ = bot.instructions()
        console.print(Text(f"Ready. {EFFORT[bot.effort]}" + (f" · using {name}" if name else "")
                           + " · /help for commands", style="dim"))
        keys = KeyBindings()

        @keys.add("escape", "enter")
        def _(event):
            event.current_buffer.insert_text("\n")

        session = PromptSession(history=FileHistory(str(DATA / "cli-history")), key_bindings=keys)
        interrupts = 0
        while True:
            try:
                text = session.prompt("> ").strip()
                interrupts = 0
            except KeyboardInterrupt:
                interrupts += 1
                if interrupts >= 2:
                    return 0
                console.print(Text("Press Ctrl+C again or type /exit to quit.", style="dim"))
                continue
            except EOFError:
                return 0
            if not text:
                continue
            if text.startswith("/"):
                command, _, value = text.partition(" ")
                value = value.strip()
                if command in ("/exit", "/quit"):
                    return 0
                if command == "/help":
                    console.print(HELP.format(effort=bot.effort), markup=False)
                elif command == "/clear":
                    bot.clear()
                    console.print(Text("New conversation.", style="dim"))
                elif command == "/think" and value in EFFORT:
                    bot.effort = value
                    console.print(Text(f"Thinking: {EFFORT[value]}", style="dim"))
                elif command == "/think":
                    console.print(Text(f"Thinking is {bot.effort}. Use /think off|low|high|xhigh.", style="dim"))
                elif command == "/compact":
                    try:
                        done = bot.compact()
                        console.print(Text("Compacted." if done else "Nothing to compact.", style="dim"))
                    except (Interrupted, RuntimeError) as exc:
                        ui.flush()
                        console.print(Text(f"Compaction failed: {exc}" if isinstance(exc, RuntimeError)
                                           else "Stopped.", style="yellow"))
                else:
                    console.print(Text(f"Unknown command {command}. Type /help.", style="yellow"))
                continue
            host = engine_core.host_state()
            if not host or host["state"] != "ready" or host["port"] != bot.port:
                try:
                    state = connect()
                    bot.port, bot.key = state["port"], state["key"]
                except RuntimeError as exc:
                    console.print(Text(f"The model could not start: {exc}", style="red"))
                    continue
            try:
                bot.turn(text)
            except Interrupted:
                ui.flush()
                console.print(Text("Stopped.", style="yellow"))
            except RuntimeError as exc:
                ui.flush()
                console.print(Text(f"Error: {exc}", style="red"))
            except KeyboardInterrupt:
                ui.flush()
                console.print(Text("Stopped.", style="yellow"))
            parts = []
            if ui.rate:
                parts.append(f"{ui.rate:.0f} tok/s")
            if ui.context_tokens:
                parts.append(f"{100 * ui.context_tokens / settings['context']:.0f}% of {settings['context'] // 1024}K")
            if parts:
                console.print(Text(" · ".join(parts), style="dim"))
    finally:
        ui.stop_live()
        engine_core.unregister()


if __name__ == "__main__":
    sys.exit(main())
