"""qwen-local: a coding assistant in the terminal, running the local Qwen4 model on this PC.

Usage: qwen-local [folder] [-c] [-p PROMPT] [--permission-mode MODE]
"""
import argparse
import re
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
for stream in (sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8", errors="replace")

from rich.console import Console, Group
from rich.live import Live
from rich.text import Text

import engine_core
import anim
import render
from images import IMAGE_EXTS, clipboard_image, image_data
import sessions
import tui
from agent import INIT_PROMPT, Agent, Interrupted, UI, run_command
from engine_core import DATA, EFFORT, load_settings
from permissions import LABELS, MODES, Permissions

MODEL = "Qwen4 35B"
EFFORTS = {"off": "off", "low": "low", "medium": "high", "high": "high", "max": "xhigh", "xhigh": "xhigh"}
EFFORT_NAMES = {"off": "off", "low": "low", "high": "high", "xhigh": "max"}
COMMANDS = [("/help", "show commands and keys"), ("/clear", "start a new conversation"),
            ("/compact", "summarize the conversation to free context"),
            ("/effort", "thinking level: off, low, high, max"), ("/plan", "switch plan mode on or off"),
            ("/tor", "send the model's browser through Tor: on or off"),
            ("/permissions", "mode and saved command rules"), ("/init", "write an AGENTS.md for this project"),
            ("/resume", "continue an earlier session"), ("/model", "model and engine status"),
            ("/stats", "tokens, time and speed of this session"), ("/todos", "show the task checklist"),
            ("/exit", "quit")]
KEYS = [("enter", "send"), ("alt+enter", "new line"), ("shift+tab", "cycle modes: edits, plan, bypass"),
        ("esc", "stop an answer or command"), ("@path", "attach a file or image"), ("alt+v", "paste an image"),
        ("!cmd", "run a command yourself"), ("ctrl+c ×2", "quit")]


def activity(name, args):
    """(scene, label, detail) for the animation while a tool runs, or None for tools that finish at once."""
    args = args or {}
    short = render.short
    if name == "web_search":
        return "web", "Searching the web", f"“{short(args.get('query', ''), 70)}”"
    if name == "read_page":
        return "page", "Reading", short(str(args.get("url", "")).split("://")[-1], 80)
    if name == "browser_open":
        return "browser", "Controlling the browser", f"Opening {short(str(args.get('url', '')).split('://')[-1], 70)}"
    if name == "browser_act":
        action, ref, text = str(args.get("action", "")), args.get("ref") or "", str(args.get("text") or "")
        detail = {"click": f"Clicking {ref}", "dblclick": f"Double-clicking {ref}",
                  "type": f"Typing “{short(text, 40)}” into {ref}", "press": f"Pressing {text or 'Enter'}",
                  "select": f"Choosing “{short(text, 40)}” in {ref}", "check": f"Ticking {ref}",
                  "uncheck": f"Unticking {ref}", "hover": f"Hovering over {ref}",
                  "scroll": f"Scrolling to {ref}" if ref else f"Scrolling {text or 'down'}", "back": "Going back",
                  "forward": "Going forward", "reload": "Reloading the page",
                  "wait": f"Waiting {text or 2}s"}.get(action, action)
        return "browser", "Controlling the browser", detail
    if name == "browser_snapshot":
        return "browser", "Controlling the browser", (f"Looking for “{short(args['find'], 40)}”" if args.get("find")
                                                      else "Reading the page")
    if name == "browser_devtools":
        what = " ".join(filter(None, [str(args.get("panel", "")), short(str(args.get("filter") or args.get("selector")
                                      or args.get("expression") or ""), 50)]))
        return "browser", "Inspecting DevTools", what
    if name == "run_command":
        return "terminal", "Running", short(args.get("command", ""), 90)
    return None


class Spinner:
    """The live activity line: a small braille animation (a turning cube while thinking, a globe while searching,
    a browser window with a cursor while controlling the browser...) next to a shimmering label, what it is doing,
    and the time. Redrawn by rich.Live about 15 times a second."""

    def __init__(self, ui, scene="think", label=None, detail=None):
        self.ui, self.scene, self.label, self.detail = ui, scene, label, detail
        self.started = time.monotonic()

    def __rich__(self):
        t = time.monotonic() - self.started
        icon = anim.icon(self.scene, t, "#25223a", "#d4ccff")
        label = self.label or ("Writing" if self.ui.content else "Thinking")
        detail = self.detail
        detail_style = render.DIM
        if detail is None and self.ui.thought and not self.ui.content:
            detail, detail_style = render.short(self.ui.thought.strip().splitlines()[-1], 90), f"italic {render.FAINT}"
        stats = f"{t:.0f}s"
        if self.ui.tokens and self.scene == "think":
            stats += f" · {self.ui.tokens:,} tokens"
        lines = []
        for n, row in enumerate(icon):
            line = Text(" ")
            for ch, colour in row:
                line.append(ch, style=colour)
            line.append("  ")
            if n == 0:
                pass
            elif n == 1:
                for ch, colour in anim.shimmer(label, t, render.ACCENT, "#ffffff"):
                    line.append(ch, style=f"bold {colour}")
            elif n == 2:
                line.append(detail or "", style=detail_style)
            elif n == 3:
                line.append(stats, style=render.DIM)
                line.append("  esc to stop · type to add to the task", style=render.FAINT)
            lines.append(line)
        typed = self.ui.watch.typed if self.ui.watch else ""
        if typed:
            line = Text("\n ")
            line.append("❯ ", style=f"bold {render.ACCENT}")
            line.append(typed[-(shutil.get_terminal_size().columns - 40):])
            line.append("▌", style=render.ACCENT)
            line.append("   enter adds it to the task", style=render.FAINT)
            lines.append(line)
        parts = []
        if self.ui.content:
            rows = max(3, shutil.get_terminal_size().lines - 8)
            parts.append(render.bulleted(Text("\n".join(self.ui.content.splitlines()[-rows:])), render.ACCENT,
                                         render.ANSWER))
            parts.append(Text(""))
        return Group(*parts, *lines)


class Terminal(UI):
    def __init__(self, console, folder, watch):
        self.console, self.folder, self.watch = console, folder, watch
        self.live = None
        self.content = self.thought = ""
        self.tokens = 0
        self.thought_seconds = 0.0
        self.thinking_since = None
        self.before = {}
        self.rate = None
        self.context_tokens = 0

    # live spinner ---------------------------------------------------------------------------------------------
    def spin(self, scene="think", label=None, detail=None):
        """Show the activity animation. A label is only given for tools and commands; thinking has none."""
        self.activity = (scene, label, detail)
        if self.live is None:
            self.spinner = Spinner(self, scene, label, detail)
            self.live = Live(self.spinner, console=self.console, transient=True, refresh_per_second=15)
            self.live.start()

    def stop_live(self):
        if self.live is not None:
            self.live.stop()
            self.live = None

    def start_turn(self):
        self.content = self.thought = ""
        self.tokens = 0
        self.spin()

    def tick(self):
        self.watch.tick()

    def end_thought(self):
        """Close the current thinking stretch, so waiting for the user or for a tool is not counted."""
        if self.thinking_since:
            self.thought_seconds += time.monotonic() - self.thinking_since
            self.thinking_since = None

    def delta(self, kind, text):
        self.tokens += 1
        if kind == "thought":
            self.thinking_since = self.thinking_since or time.monotonic()
            self.thought += text
        else:
            if self.thinking_since:
                self.thought_seconds += time.monotonic() - self.thinking_since
                self.thinking_since = None
            self.content += text
        self.spin()

    def flush(self):
        """Print what was streamed (after Esc or an error) and drop the spinner."""
        self.stop_live()
        if self.content.strip():
            self.console.print(render.answer(self.content))
        self.content = self.thought = ""

    def answer_done(self, content):
        self.stop_live()
        self.end_thought()
        if self.thought_seconds >= 1:
            self.console.print(render.thought(self.thought_seconds))
        self.thought_seconds = 0.0
        if content.strip():
            self.console.print(render.answer(content))
            self.console.print()
        self.content = self.thought = ""

    # tools ----------------------------------------------------------------------------------------------------
    def read_before(self, args):
        try:
            path = (self.folder / str(args.get("path", ""))).resolve()
            return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        except OSError:
            return ""

    def tool_started(self, name, args):
        self.stop_live()
        self.end_thought()
        if name in ("edit_file", "write_file"):
            self.before[id(args)] = self.read_before(args)
        doing = activity(name, args)
        if name == "run_command":
            self.console.print(render.bulleted(render.call_title(name, args), render.ACCENT))
        if doing:
            self.spin(*doing)

    def tool_finished(self, name, args, result, ok):
        self.stop_live()
        before = self.before.pop(id(args), None)
        after = self.read_before(args) if name in ("edit_file", "write_file") and ok else None
        if name != "run_command" or result == "declined" or result == "plan mode":
            self.console.print(render.bulleted(render.call_title(name, args), render.OK if ok else render.ERROR))
        self.console.print(render.tool_result(name, args, result, ok, before, after))
        self.console.print()
        self.spin()

    def approve(self, name, args, rule):
        self.flush()
        self.end_thought()
        before = self.read_before(args) if name != "run_command" else ""
        self.console.print(render.approval_preview(name, args, before))
        if name == "run_command":
            question = "Do you want to run this command?"
            always = (f"Yes, and don't ask again for {rule} commands in {self.folder.name}" if rule else None)
        else:
            question = (f"Do you want to make this edit to {args.get('path')}?" if name == "edit_file"
                        else f"Do you want to create {args.get('path')}?" if not before
                        else f"Do you want to overwrite {args.get('path')}?")
            always = "Yes, allow all edits during this session (shift+tab)"
        options = [("yes", "Yes")] + ([("always", always)] if always else [])
        options.append(("no", "No, and tell qwen-local what to do differently (esc)"))
        answer = tui.menu(question, options)
        feedback = tui.ask_text("  What should it do instead? (Enter to skip) ") if answer == "no" else ""
        self.console.print()
        return answer, feedback

    def approve_plan(self, plan):
        self.flush()
        self.end_thought()
        self.console.print(render.plan_panel(plan))
        answer = tui.menu("Would you like to proceed?", [("auto", "Yes, and auto-accept edits"),
                                                         ("manual", "Yes, and manually approve edits"),
                                                         ("keep", "No, keep planning (esc)")])
        feedback = tui.ask_text("  What should change in the plan? (Enter to skip) ") if answer == "keep" else ""
        self.console.print()
        return answer, feedback

    def todos(self, items):
        self.stop_live()
        self.end_thought()
        self.console.print(render.bulleted(Text("Checklist", style="bold"), render.ACCENT))
        self.console.print(render.todo_list(items))
        self.console.print()
        self.spin()

    def mode_changed(self, mode):
        self.stop_live()
        self.console.print(Text("  " + (LABELS[mode] or "Back to asking before edits and commands"),
                                style=render.MODE_STYLE.get(mode, render.DIM)))

    def notice(self, text):
        warning = text.startswith(("Stopped", "Error"))
        if not warning and self.live is not None:
            self.spinner.detail = text.rstrip("…. ")      # e.g. "Connecting to the Tor network" under the animation
            return
        self.flush()
        self.console.print(Text(("  ▲ " if warning else "  · ") + text, style=render.WARN if warning else render.DIM))

    def stats(self, timings, context_tokens, usage):
        self.rate = timings.get("predicted_per_second") or self.rate
        self.context_tokens = context_tokens


class PrintUI(UI):
    """-p: no questions; actions the permission mode does not allow are declined."""
    def __init__(self):
        self.last = ""

    def answer_done(self, content):
        self.last = content

    def approve(self, name, args, rule):
        return "no", "Not allowed in non-interactive mode."

    def approve_plan(self, plan):
        self.last = plan
        return "keep", "Non-interactive mode: stop here."


def attach_files(text, folder, console, images=()):
    """Expand @path mentions into attached file contents; images (and pasted ones) become image parts."""
    attached, images = [], list(images)
    for match in re.finditer(r"(?<!\S)@([^\s]+)", text):
        rel = match[1].rstrip(".,;:!?)")
        path = (folder / rel).resolve()
        if path.is_file() and path.is_relative_to(folder) and path.suffix.lower() in IMAGE_EXTS:
            try:
                images.append(image_data(path))
            except ValueError as exc:
                console.print(Text(f"  {rel}: {exc}", style="red"))
                continue
            console.print(render.bulleted(Text.assemble(("Attach", "bold"), f" {rel}"), render.OK))
            console.print(render.elbow("image"))
        elif path.is_file() and path.is_relative_to(folder):
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            attached.append(f"[File: {rel}]\n{content[:60000]}\n[End file]")
            console.print(render.bulleted(Text.assemble(("Attach", "bold"), f" {rel}"), render.OK))
            console.print(render.elbow(render.plural(len(content.splitlines()), "line")))
    return engine_core.with_images("\n\n".join([*attached, text]) if attached else text, images)


def footer(bot, ui, settings):
    width = shutil.get_terminal_size().columns - 1
    mode = bot.permissions.mode
    if LABELS[mode]:
        left = [(f"class:mode-{mode}", "  " + LABELS[mode]), ("class:hint", "  shift+tab")]
    else:
        left = [("class:key", "  /"), ("class:hint", " commands  "), ("class:key", "@"), ("class:hint", " files  "),
                ("class:key", "!"), ("class:hint", " shell  "), ("class:key", "shift+tab"), ("class:hint", " modes")]
    fraction = ui.context_tokens / settings["context"] if ui.context_tokens else 0
    bar = render.meter(fraction)
    filled = bar.count("▰")
    right = [("class:info", f"{MODEL} · {EFFORT_NAMES[bot.effort]}" + (" · tor" if settings.get("tor") else "") + "  "),
             ("class:meter.high" if fraction > .7 else "class:meter", bar[:filled]),
             ("class:meter.empty", bar[filled:]), ("class:info", f" {100 * fraction:.0f}% ")]
    pad = max(1, width - sum(len(t) for _, t in left) - sum(len(t) for _, t in right))
    return [*left, ("", " " * pad), *right]


def run(argv=None):
    parser = argparse.ArgumentParser(prog="qwen-local", description="Coding assistant running Qwen4 35B on this PC.")
    parser.add_argument("folder", nargs="?", default=".", help="project folder (default: current folder)")
    parser.add_argument("-c", "--continue", dest="resume_last", action="store_true",
                        help="continue the last session in this folder")
    parser.add_argument("-p", "--print", dest="once", metavar="PROMPT", help="answer once, print it and exit")
    parser.add_argument("--permission-mode", choices=MODES, default="default")
    args = parser.parse_args(argv)
    folder = Path(args.folder).resolve()
    if not folder.is_dir():
        print(f"Not a folder: {folder}", file=sys.stderr)
        return 2
    settings = load_settings()
    if args.once:
        return print_mode(folder, settings, args)
    console = Console(highlight=False, theme=render.THEME)
    watch = tui.EscWatch()
    ui = Terminal(console, folder, watch)

    def connect():
        with console.status("Starting the engine…", spinner_style=render.ACCENT) as status:
            return engine_core.connect(settings, lambda state, message: status.update(message))

    try:
        state = connect()
    except (RuntimeError, KeyboardInterrupt) as exc:
        console.print(Text(f"The model could not start: {exc}", style="red"))
        console.print(Text(f"Engine log: {DATA / 'server.log'}", style="dim"))
        return 1
    bot = Agent(folder, settings, state["port"], state["key"], ui, Permissions(folder, args.permission_mode))
    session_id = sessions.new_id()

    def steer(text):
        """Enter while the model works: show the message where it was sent and add it to the task."""
        console.print(render.steered(text))
        bot.steer(text)

    watch.on_submit = steer
    console.print(render.welcome(folder, MODEL, EFFORT_NAMES[bot.effort], bot.instructions()[0]))
    if args.resume_last:
        found = sessions.listing(folder, 1)
        if found:
            session_id = resume(bot, ui, folder, found[0]["id"], console)
        else:
            console.print(Text("  No earlier session in this folder.", style="dim"))

    def cycle():
        bot.permissions.cycle()

    pasted = []

    def paste_image():
        try:
            image = clipboard_image()
        except Exception:
            image = None
        if image is None:
            return None
        pasted.append(image_data(image))
        return f"[Image #{len(pasted)}]"

    session = tui.make_session(DATA / "cli-history", tui.Completions(folder, COMMANDS),
                               lambda: footer(bot, ui, settings), cycle, paste_image)
    interrupts, pending = 0, ""
    while True:
        try:
            if bot.inbox:     # sent just as the last task ended (or during a ! command): it is the next message
                text = "\n\n".join(bot.inbox)
                bot.inbox.clear()
            else:
                text = tui.prompt(session, default=watch.take()).strip()
                if text:
                    console.print(render.you(text))
            interrupts = 0
        except KeyboardInterrupt:
            interrupts += 1
            if interrupts >= 2:
                return 0
            console.print(Text("  Press Ctrl+C again to exit", style="dim"))
            continue
        except EOFError:
            return 0
        if not text:
            continue
        if text.startswith("!"):
            pending += shell(text[1:].strip(), folder, ui, console)
            continue
        if text.startswith("/"):
            outcome = command(text, bot, ui, folder, console, settings, session_id)
            if outcome == "exit":
                return 0
            if isinstance(outcome, tuple):  # ("resume", id) or ("turn", prompt)
                if outcome[0] == "resume":
                    session_id = outcome[1]
                    continue
                text = outcome[1]
            else:
                continue
        host = engine_core.host_state()
        if not host or host["state"] != "ready" or host["port"] != bot.port:
            try:
                state = connect()
                bot.port, bot.key = state["port"], state["key"]
            except RuntimeError as exc:
                console.print(Text(f"The model could not start: {exc}", style="red"))
                continue
        message = attach_files(pending + text, folder, console, pasted)
        pending = ""
        pasted.clear()
        started, written = time.monotonic(), bot.totals["completion"]
        try:
            ui.start_turn()
            bot.turn(message)
            console.print(render.turn_stats(time.monotonic() - started, bot.totals["completion"] - written, ui.rate))
        except (Interrupted, KeyboardInterrupt):
            ui.flush()
            console.print(render.elbow("Stopped. Tell it what to do differently, or just carry on.", render.WARN))
        except RuntimeError as exc:
            ui.flush()
            console.print(render.elbow(f"Error: {exc}", render.ERROR))
        finally:
            ui.stop_live()
            sessions.store(folder, session_id, bot.state())


def shell(command_text, folder, ui, console):
    """'!command': run it directly and keep its output for the next message."""
    if not command_text:
        return ""
    console.print(render.bulleted(render.call_title("run_command", {"command": command_text}), render.ACCENT))
    ui.spin("terminal", "Running", render.short(command_text, 90))
    try:
        result = run_command(folder, command_text, 600, ui.watch.tick)
    except KeyboardInterrupt:
        ui.stop_live()
        console.print(render.elbow("Stopped", render.WARN))
        return ""
    ui.stop_live()
    ok = result.endswith("[exit code 0]")
    console.print(render.tool_result("run_command", {}, result, ok))
    console.print()
    return f"I ran this command myself:\n$ {command_text}\n{result}\n\n"


def resume(bot, ui, folder, session_id, console):
    data = sessions.load(folder, session_id)
    if not data:
        console.print(Text("  That session could not be read.", style="red"))
        return sessions.new_id()
    bot.restore(data)
    ui.context_tokens = bot.context_tokens
    console.print(Text.assemble(("  Resumed ", render.DIM), (data.get("title", ""), f"bold {render.ACCENT2}")))
    shown = [m for m in bot.messages if m["role"] in ("user", "assistant") and m.get("content")][-4:]
    for m in shown:
        if m["role"] == "user":
            console.print(render.you(render.short(sessions.typed(m["content"]) or "(attached files)", 200)))
        else:
            console.print(render.answer(m["content"]))
    console.print()
    return session_id


def command(text, bot, ui, folder, console, settings, session_id):
    name, _, value = text.partition(" ")
    value = value.strip().lower()
    dim = lambda message: console.print(Text("  " + message, style=render.DIM))
    if name in ("/exit", "/quit"):
        return "exit"
    if name == "/help":
        console.print(Text("  Commands", style=f"bold {render.ACCENT2}"))
        for cmd, help_text in COMMANDS:
            console.print(Text.assemble(("    " + cmd.ljust(14), render.ACCENT), (help_text, render.DIM)))
        console.print(Text("\n  Keys", style=f"bold {render.ACCENT2}"))
        for key, help_text in KEYS:
            console.print(Text.assemble(("    " + key.ljust(14), render.ACCENT), (help_text, render.DIM)))
        console.print()
    elif name == "/clear":
        sessions.store(folder, session_id, bot.state())
        bot.clear()
        ui.context_tokens = 0
        dim("New conversation. The previous one is saved; /resume brings it back.")
        return ("resume", sessions.new_id())
    elif name == "/compact":
        try:
            ui.spin("think", "Compacting", "Summarizing the conversation to free context")
            done = bot.compact()
            ui.stop_live()
            ui.context_tokens = bot.context_tokens
            dim("Compacted. The summary replaces the earlier messages." if done else "Nothing to compact.")
        except (Interrupted, KeyboardInterrupt, RuntimeError) as exc:
            ui.stop_live()
            dim(f"Compaction stopped: {exc}" if isinstance(exc, RuntimeError) else "Compaction stopped.")
    elif name == "/effort":
        if value not in EFFORTS:
            value = tui.menu("Thinking effort", [(k, f"{k} — {EFFORT[EFFORTS[k]]}") for k in ("off", "low", "high", "max")],
                             default=EFFORT_NAMES[bot.effort])
        bot.effort = EFFORTS[value]
        dim(f"Effort set to {EFFORT_NAMES[bot.effort]} ({EFFORT[bot.effort]})")
    elif name == "/tor":
        if value not in ("on", "off"):
            value = tui.menu("Model's browser", [("on", "on — through Tor: hides your IP, slower, some sites block it"),
                                                  ("off", "off — fast, private profile, your normal IP")],
                             default="on" if settings.get("tor") else "off")
        if value in ("on", "off"):
            settings["tor"] = value == "on"
            engine_core.save(engine_core.DATA / "settings.json",
                             engine_core.read(engine_core.DATA / "settings.json", {}) | {"tor": settings["tor"]})
            dim("The browser now goes through Tor (it starts on first use)." if settings["tor"]
                else "Tor off. The browser uses your normal connection.")
    elif name == "/plan":
        bot.permissions.mode = "default" if bot.permissions.mode == "plan" else "plan"
        dim(LABELS[bot.permissions.mode] or "Plan mode off")
    elif name == "/permissions":
        perms = bot.permissions
        dim(f"Mode: {LABELS[perms.mode] or 'ask before edits and commands'} (Shift+Tab to change)")
        if not perms.rules:
            dim("No saved command rules for this project. Choose 'don't ask again' when approving a command.")
        else:
            options = [(r, f"Remove: {r}") for r in perms.rules] + [("", "Done (esc)")]
            picked = tui.menu("Commands allowed without asking in this project:", options)
            if picked:
                perms.remove(picked)
                dim(f"Removed {picked}")
    elif name == "/init":
        return ("turn", INIT_PROMPT)
    elif name == "/resume":
        found = [s for s in sessions.listing(folder) if s["id"] != session_id]
        if not found:
            dim("No earlier sessions in this folder.")
        else:
            options = [(s["id"], f"{render.short(s['title'], 60)}  ·  {render.plural(s['count'], 'message')} · {sessions.ago(s['updated'])}")
                       for s in found] + [("", "Cancel (esc)")]
            picked = tui.menu("Resume which session?", options)
            if picked:
                sessions.store(folder, session_id, bot.state())
                return ("resume", resume(bot, ui, folder, picked, console))
    elif name == "/model":
        host = engine_core.host_state() or {}
        backend = engine_core.HERE / "runtime" / "backend.txt"
        fraction = ui.context_tokens / settings["context"]
        pairs = [("Model", f"{MODEL} A3B abliterated · {Path(settings['directory']).name}"),
                 ("Context", f"{render.meter(fraction)} {100 * fraction:.0f}% of {settings['context'] // 1024}K tokens"),
                 ("Effort", f"{EFFORT_NAMES[bot.effort]} ({EFFORT[bot.effort]})"),
                 ("Engine", f"{host.get('state', 'not running')} · llama.cpp "
                            f"{backend.read_text().strip() if backend.exists() else ''} · shared with the app"),
                 ("Browser", "private Brave · through Tor" if settings.get("tor") else "private Brave · direct")]
        if ui.rate:
            pairs.append(("Speed", f"{ui.rate:.0f} tokens/s (last answer)"))
        console.print(render.rows(pairs))
        console.print()
    elif name == "/stats":
        t = bot.totals
        rate = t["completion"] / t["seconds"] if t["seconds"] else 0
        fraction = ui.context_tokens / settings["context"]
        console.print(render.rows([("Turns", str(t["turns"])), ("Read", f"{t['prompt']:,} tokens"),
                                   ("Written", f"{t['completion']:,} tokens"),
                                   ("Model time", f"{t['seconds']:.0f} s · {rate:.0f} tokens/s overall"),
                                   ("Context", f"{render.meter(fraction)} {100 * fraction:.0f}% of "
                                               f"{settings['context'] // 1024}K")]))
        console.print()
    elif name == "/todos":
        if bot.todos:
            console.print(render.todo_list(bot.todos))
        else:
            dim("No checklist yet. The model makes one for tasks with several steps.")
    else:
        dim(f"Unknown command {name}. Type /help.")
    return None


def print_mode(folder, settings, args):
    try:
        state = engine_core.connect(settings)
    except RuntimeError as exc:
        print(f"The model could not start: {exc}", file=sys.stderr)
        return 1
    ui = PrintUI()
    bot = Agent(folder, settings, state["port"], state["key"], ui, Permissions(folder, args.permission_mode))
    try:
        bot.turn(attach_files(args.once, folder, Console(file=sys.stderr, highlight=False)))
    except (Interrupted, KeyboardInterrupt):
        return 130
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(ui.last.strip())
    return 0


def main(argv=None):
    try:
        return run(argv)
    finally:
        engine_core.unregister()


if __name__ == "__main__":
    sys.exit(main())
