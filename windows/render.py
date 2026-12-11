"""How qwen-local draws things: welcome, answers, tool calls, diffs, checklists. Returns rich renderables.

Only symbols that Windows Terminal draws one column wide and not as emoji are used (checked on the PC): ● ◆ ◇ ✓ ✗
▲ └ ○ ▸ ❯ ∴ ▰ ▱ and box drawing. ⏺ ⏸ ✔ ⚠ come out as coloured emoji there, so they are avoided.
"""
import difflib

from rich import box
from rich.console import Group
from rich.markdown import Heading, Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

ACCENT = "#8b7cf6"       # Qwen purple
ACCENT2 = "#b4a9ff"
DEEP = "#6d5ce8"
OK = "#7fd88f"
ERROR = "#f07178"
WARN = "#ffcb6b"
DIM = "#7a7f8c"
FAINT = "#4b4f5a"
CODE_BG = "#16161e"
THEME = Theme({"markdown.table.header": "bold #b4a9ff", "markdown.table.border": "#4b4f5a",
               "markdown.item.bullet": "#8b7cf6", "markdown.item.number": "#8b7cf6", "markdown.link": "#b4a9ff",
               "markdown.link_url": "underline #7a7f8c", "markdown.block_quote": "italic #b4a9ff",
               "markdown.hr": "#4b4f5a", "markdown.code": "#d7d2ff on #1e1c2e", "rule.line": "#4b4f5a",
               "markdown.strong": "bold #ffffff", "markdown.em": "italic"})
TOOL = "●"
ANSWER = "◆"
ELBOW = "  └ "
INDENT = "    "
MODE_STYLE = {"accept_edits": "#c792ea", "plan": "#5ccfe6", "bypass": ERROR}

# A two-row block font: each letter is (top, bottom), drawn with half blocks.
LETTERS = {"q": ("█▀█", "▀▀█"), "w": ("█ █ █", "▀▄▀▄▀"), "e": ("█▀▀", "██▄"), "n": ("█▄ █", "█ ▀█"),
           "-": ("▄▄", "  "), "l": ("█  ", "█▄▄"), "o": ("█▀█", "█▄█"), "c": ("█▀▀", "█▄▄"), "a": ("▄▀█", "█▀█")}


def blend(a, b, t):
    pa, pb = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


def logo(word="qwen-local"):
    rows = [" ".join(LETTERS[c][r] for c in word) for r in (0, 1)]
    out = Text()
    for r, row in enumerate(rows):
        for i, ch in enumerate(row):
            out.append(ch, style=blend(ACCENT2, DEEP, i / max(1, len(row) - 1)))
        if r == 0:
            out.append("\n")
    return out


def welcome(folder, model, effort, instructions):
    head = Text("\n").join([Text("  ") + line for line in logo().split("\n")])
    info = Text()
    info.append(f"  {model} A3B", style="bold")
    info.append("  ·  abliterated  ·  runs on this PC, nothing leaves it\n", style=DIM)
    info.append(f"  {folder}", style=ACCENT2)
    info.append(f"  ·  effort {effort}", style=DIM)
    if instructions:
        info.append(f"  ·  following {instructions}", style=DIM)
    tips = Text("\n  ")
    for key, what in (("/help", "commands"), ("@", "attach a file"), ("!", "run a command"),
                      ("shift+tab", "plan & edit modes"), ("esc", "stop")):
        tips.append(key, style=ACCENT)
        tips.append(f" {what}   ", style=DIM)
    return Group(Text(""), head, Text(""), info, tips)


def bulleted(renderable, style="white", symbol=TOOL):
    grid = Table.grid(padding=(0, 1))
    grid.add_column(width=1, no_wrap=True)
    grid.add_column()
    grid.add_row(Text(symbol, style=style), renderable)
    return grid


class LeftHeading(Heading):
    """rich centres h1 in a box; keep headings left-aligned and in the accent colours instead."""
    def __rich_console__(self, console, options):
        self.text.justify = "left"
        style = {"h1": f"bold {ACCENT2}", "h2": f"bold {ACCENT2}", "h3": "bold"}.get(self.tag, "bold")
        self.text.stylize(style + " not underline")
        yield self.text


class Answer(Markdown):
    elements = {**Markdown.elements, "heading_open": LeftHeading}


def markdown(content):
    return Answer(content.strip(), code_theme="one-dark", inline_code_lexer="text", inline_code_theme="one-dark")


def answer(content):
    return bulleted(markdown(content), ACCENT, ANSWER)


def you(text):
    """The user's message, echoed above the answer."""
    line = Text("❯ ", style=f"bold {ACCENT}")
    line.append(text.strip(), style="bold")
    return Group(Text(""), line, Text(""))


def steered(text):
    """A message sent while the model was working, echoed where it was sent."""
    line = Text("❯ ", style=f"bold {ACCENT}")
    line.append(text.strip(), style="bold")
    note = Text().append(ELBOW, style=FAINT)
    note.append("added to the current task", style=ACCENT2)
    return Group(Text(""), line, note, Text(""))


def elbow(text, style=DIM):
    """The └ line under a tool call; continuation lines are indented to match."""
    lines = text.splitlines() or [""]
    out = Text().append(ELBOW, style=FAINT)
    out.append(lines[0], style=style)
    for line in lines[1:]:
        out.append("\n" + INDENT + line, style=style)
    return out


def short(text, width=80):
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width - 1] + "…"


TITLES = {"read_file": "Read", "list_directory": "List", "search_files": "Search", "write_file": "Write",
          "edit_file": "Edit", "run_command": "Run", "todo_write": "Checklist", "exit_plan_mode": "Plan",
          "web_search": "Search the web", "read_page": "Fetch", "browser_open": "Open",
          "browser_snapshot": "Look at the page", "browser_devtools": "DevTools"}


def call_title(name, args):
    args = args or {}
    if name == "browser_act":
        action = str(args.get("action", "act"))
        title = Text(action.capitalize(), style="bold")
        what = " ".join(filter(None, [f'"{short(args["text"], 40)}"' if args.get("text") else "",
                                      ("into " if action == "type" else "") + str(args["ref"]) if args.get("ref") else ""]))
        if what:
            title.append(" " + what)
        return title
    title = Text(TITLES.get(name, name.replace("_", " ")), style="bold")
    detail = {"read_file": args.get("path"), "list_directory": args.get("path") or ".",
              "write_file": args.get("path"), "edit_file": args.get("path"),
              "run_command": short(args.get("command", ""), 100),
              "search_files": f'"{short(args.get("query", ""), 40)}"'
                              + (f' in {args["path"]}' if args.get("path") not in (None, "", ".") else ""),
              "web_search": f'"{short(args.get("query", ""), 60)}"', "read_page": short(args.get("url", ""), 80),
              "browser_open": short(args.get("url", ""), 80),
              "browser_snapshot": f'find "{short(args["find"], 40)}"' if args.get("find") else None,
              "browser_devtools": " ".join(filter(None, [str(args.get("panel", "")),
                                  short(args.get("filter") or args.get("selector") or args.get("expression") or "", 50)])),
              }.get(name)
    if name == "read_file" and args.get("start"):
        detail = f"{detail}:{args['start']}" + (f"-{args['end']}" if args.get("end") else "")
    if detail:
        title.append(" " + str(detail), style="" if name != "run_command" else ACCENT2)
    return title


def diff_lines(old, new, limit=40):
    """Unified diff with line numbers. Returns (Text, added, removed)."""
    old_lines, new_lines = old.splitlines(), new.splitlines()
    out, added, removed, shown = Text(), 0, 0, 0
    width = len(str(max(len(old_lines), len(new_lines), 1)))
    for group in difflib.SequenceMatcher(None, old_lines, new_lines).get_grouped_opcodes(2):
        if shown:
            out.append(INDENT + "⋮\n", style=FAINT)
        for tag, i1, i2, j1, j2 in group:
            rows = []
            if tag == "equal":
                rows = [(i1 + k + 1, " ", old_lines[i1 + k], DIM) for k in range(i2 - i1)]
            if tag in ("replace", "delete"):
                rows += [(i1 + k + 1, "-", old_lines[i1 + k], "#f4a3a8 on #3a1d24") for k in range(i2 - i1)]
                removed += i2 - i1
            if tag in ("replace", "insert"):
                rows += [(j1 + k + 1, "+", new_lines[j1 + k], "#a8e6b0 on #1b3526") for k in range(j2 - j1)]
                added += j2 - j1
            for number, sign, line, style in rows:
                if shown < limit:
                    out.append(f"{INDENT}{number:>{width}} ", style=FAINT)
                    out.append(f"{sign} {line}\n", style=style)
                shown += 1
    if shown > limit:
        out.append(f"{INDENT}… +{shown - limit} more lines\n", style=DIM)
    out.rstrip()
    return out, added, removed


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}{'es' if word.endswith(('ch', 'sh', 's', 'x')) else 's'}"


def tool_result(name, args, result, ok, before=None, after=None):
    """The └ summary (and diff) under a finished tool call."""
    args = args or {}
    if result == "declined":
        what = {"run_command": "command", "edit_file": f"edit to {args.get('path')}",
                "write_file": f"write to {args.get('path')}"}.get(name, name)
        return elbow(f"You declined the {what}", ERROR)
    if result == "plan mode":
        return elbow("Not allowed in plan mode", WARN)
    if not ok and name != "run_command":
        return elbow(short(result, 200), ERROR)
    if name == "read_file":
        return elbow(plural(len(result.splitlines()), "line"))
    if name == "list_directory":
        return elbow(plural(0 if result == "(empty)" else len(result.splitlines()), "entry").replace("entrys", "entries"))
    if name == "search_files":
        return elbow(plural(0 if result == "(no matches)" else len(result.splitlines()), "match"))
    if name in ("edit_file", "write_file") and after is not None:
        diff, added, removed = diff_lines(before or "", after)
        if name == "write_file" and not before:
            head = Text("\n".join(INDENT + line for line in after.splitlines()[:8]), style=DIM)
            more = len(after.splitlines()) - 8
            return Group(elbow(f"New file, {plural(len(after.splitlines()), 'line')}"), head,
                         *([Text(f"{INDENT}… +{more} lines", style=DIM)] if more > 0 else []))
        summary = Text().append(ELBOW, style=FAINT)
        summary.append(f"+{added}", style=OK)
        summary.append(" ")
        summary.append(f"-{removed}", style=ERROR)
        return Group(summary, diff)
    if name == "run_command":
        body, _, status = result.rpartition("\n")
        if not _:
            body, status = "", result
        lines = body.splitlines()
        shown = lines[:4] if ok else lines[-6:]
        extra = len(lines) - len(shown)
        out = Text().append(ELBOW, style=FAINT)
        if shown:
            for n, line in enumerate(shown):
                out.append(("" if n == 0 else "\n" + INDENT) + short(line, 160), style=DIM if ok else ERROR)
            if extra > 0:
                out.append(f"\n{INDENT}… +{extra} lines", style=FAINT)
            out.append("\n" + INDENT)
        status = status.strip("[]")
        out.append(("✓ " if ok else "✗ ") + status, style=OK if ok else ERROR)
        return out
    if name == "web_search":
        return elbow(plural(len([l for l in result.splitlines() if l.startswith("URL: ")]), "result"))
    if name == "read_page":
        return elbow(f"{short(result.splitlines()[0] if result else 'the page', 70)} · "
                     f"{len(result) // 1000}K characters")
    if name.startswith("browser_"):
        lines = result.splitlines()
        if name == "browser_devtools":
            text = "\n".join(short(l, 140) for l in lines[:3]) + (f"\n… +{len(lines) - 3} lines" if len(lines) > 3 else "")
            return elbow(text or "(nothing)")
        title = next((l for l in lines[:3] if l and not l.startswith(("Done:", "URL: ", "DevTools: "))), "")
        url = next((l[5:] for l in lines[:4] if l.startswith("URL: ")), "")
        out = Text().append(ELBOW, style=FAINT)
        out.append(short(title, 60), style="")
        if url:
            out.append("  " + short(url, 80), style=DIM)
        warn = next((l[10:].replace(" (see browser_devtools)", "") for l in lines[:5] if l.startswith("DevTools: ")), "")
        if warn:
            out.append(f"\n{INDENT}▲ {warn}", style=WARN)
        return out
    return elbow(short(result, 200))


def todo_list(items):
    done = sum(item["status"] == "completed" for item in items)
    head = Text().append(ELBOW, style=FAINT)
    head.append(f"{done}/{len(items)} done", style=DIM)
    out = Text()
    for n, item in enumerate(items):
        status = item["status"]
        mark, style = {"completed": ("✓ ", DIM), "in_progress": ("▸ ", f"bold {ACCENT2}")}.get(status, ("○ ", ""))
        out.append(INDENT)
        out.append(mark, style=OK if status == "completed" else style)
        out.append(item["content"], style=style)
        if n < len(items) - 1:
            out.append("\n")
    return Group(head, out)


def thought(seconds):
    return Text(f"∴ Thought for {seconds:.0f}s", style=f"italic {DIM}")


def turn_stats(seconds, tokens, rate):
    parts = [f"{seconds:.0f}s"]
    if tokens:
        parts.append(f"{tokens:,} tokens")
    if rate:
        parts.append(f"{rate:.0f} tok/s")
    return Text("  " + " · ".join(parts), style=FAINT)


def approval_preview(name, args, before):
    """What the approval menu shows above the choices."""
    if name == "run_command":
        return Panel(Text(args.get("command", ""), style=f"bold {ACCENT2}"), title="Run this command?",
                     title_align="left", box=box.ROUNDED, border_style=ACCENT, expand=True, padding=(0, 1))
    after = (before.replace(args.get("old_text", ""), args.get("new_text", ""), 1) if name == "edit_file"
             else args.get("content", ""))
    diff, _, _ = diff_lines(before or "", after)
    title = ("Edit " if name == "edit_file" else "Create " if not before else "Overwrite ") + str(args.get("path"))
    return Panel(diff if diff.plain.strip() else Text("(no changes)", style=DIM), title=title, title_align="left",
                 box=box.ROUNDED, border_style=ACCENT, expand=True)


def plan_panel(plan):
    return Panel(markdown(plan or "(empty plan)"), title="Plan", title_align="left", subtitle="ready to build?",
                 subtitle_align="right", box=box.ROUNDED, border_style=ACCENT, expand=True, padding=(0, 2))


def rows(pairs, key_width=12):
    """Aligned 'key  value' lines for /model, /stats and /help."""
    out = Text()
    for n, (key, value) in enumerate(pairs):
        out.append(("\n" if n else "") + "  " + key.ljust(key_width), style=f"bold {ACCENT2}")
        out.append(value)
    return out


def meter(fraction, width=10):
    fraction = max(0.0, min(1.0, fraction))
    filled = round(fraction * width)
    return "▰" * filled + "▱" * (width - filled)
