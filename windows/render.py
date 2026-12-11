"""How qwen-local draws things: welcome box, answers, tool calls, diffs, todos. Returns rich renderables."""
import difflib

from rich import box
from rich.console import Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

ACCENT = "#d97757"
BULLET = "⏺"
ELBOW = "  ⎿  "
INDENT = "     "


def welcome(folder, model, effort, instructions):
    # Only plain ASCII inside the box: Windows consoles draw some symbols (✻, ·) one column wider than rich
    # expects, which breaks the right border.
    body = Text()
    body.append("Welcome to qwen-local!", style="bold " + ACCENT)
    body.append("\n\n  /help for help, /model for model and engine status\n", style="dim")
    body.append(f"\n  cwd: {folder}", style="dim")
    body.append(f"\n  model: {model}, effort: {effort}", style="dim")
    if instructions:
        body.append(f"\n  using {instructions}", style="dim")
    tips = Text("\n Tips for getting started:\n\n", style="dim")
    tips.append(" 1. Ask for a change, a bug fix, or how something works\n", style="dim")
    tips.append(" 2. Use @ to attach a file or image, Alt+V to paste a screenshot, ! to run a command\n", style="dim")
    tips.append(" 3. Shift+Tab switches modes: accept edits, plan mode, bypass\n", style="dim")
    tips.append(" 4. Run /init to write an AGENTS.md for this project", style="dim")
    return Group(Panel(body, box=box.ROUNDED, border_style=ACCENT, expand=False, padding=(0, 1)), tips)


def bulleted(renderable, style="white"):
    grid = Table.grid(padding=(0, 1))
    grid.add_column(width=1, no_wrap=True)
    grid.add_column()
    grid.add_row(Text(BULLET, style=style), renderable)
    return grid


def answer(content):
    return bulleted(Markdown(content.strip()))


def elbow(text, style="dim"):
    """The ⎿ line under a tool call; continuation lines are indented to match."""
    lines = text.splitlines() or [""]
    out = Text(ELBOW, style="dim")
    out.append(lines[0], style=style)
    for line in lines[1:]:
        out.append("\n" + INDENT + line, style=style)
    return out


def short(text, width=80):
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width - 1] + "…"


TITLES = {"read_file": "Read", "list_directory": "List", "search_files": "Search", "write_file": "Write",
          "edit_file": "Update", "run_command": "Bash", "todo_write": "Update Todos", "exit_plan_mode": "Plan",
          "web_search": "Web Search", "read_page": "Fetch", "browser_open": "Browser", "browser_act": "Browser",
          "browser_snapshot": "Browser", "browser_devtools": "DevTools"}


def call_title(name, args):
    args = args or {}
    title = Text(TITLES.get(name, name), style="bold")
    detail = {"read_file": args.get("path"), "list_directory": args.get("path") or ".",
              "write_file": args.get("path"), "edit_file": args.get("path"),
              "run_command": short(args.get("command", ""), 100),
              "search_files": f'pattern: "{short(args.get("query", ""), 40)}"'
                              + (f', path: "{args["path"]}"' if args.get("path") not in (None, "", ".") else ""),
              "web_search": f'"{short(args.get("query", ""), 60)}"', "read_page": short(args.get("url", ""), 80),
              "browser_open": short(args.get("url", ""), 80),
              "browser_act": " ".join(str(args[k]) for k in ("action", "ref") if args.get(k))
                             + (f' "{short(args["text"], 40)}"' if args.get("text") else ""),
              "browser_snapshot": f'find: "{short(args["find"], 40)}"' if args.get("find") else "snapshot",
              "browser_devtools": " ".join(filter(None, [str(args.get("panel", "")),
                                  short(args.get("filter") or args.get("selector") or args.get("expression") or "", 50)])),
              }.get(name)
    if detail:
        title.append(f"({detail})")
    return title


def diff_lines(old, new, limit=40):
    """Unified diff with line numbers, Claude Code style. Returns (Text, added, removed)."""
    old_lines, new_lines = old.splitlines(), new.splitlines()
    out, added, removed, shown = Text(), 0, 0, 0
    width = len(str(max(len(old_lines), len(new_lines), 1)))
    for group in difflib.SequenceMatcher(None, old_lines, new_lines).get_grouped_opcodes(2):
        if shown:
            out.append(INDENT + "...\n", style="dim")
        for tag, i1, i2, j1, j2 in group:
            rows = []
            if tag == "equal":
                rows = [(i1 + k + 1, " ", old_lines[i1 + k], "dim") for k in range(i2 - i1)]
            if tag in ("replace", "delete"):
                rows += [(i1 + k + 1, "-", old_lines[i1 + k], "on #4b1d1d") for k in range(i2 - i1)]
                removed += i2 - i1
            if tag in ("replace", "insert"):
                rows += [(j1 + k + 1, "+", new_lines[j1 + k], "on #1d3b23") for k in range(j2 - j1)]
                added += j2 - j1
            for number, sign, line, style in rows:
                if shown < limit:
                    out.append(f"{INDENT}{number:>{width}} {sign} {line}\n", style=style)
                shown += 1
    if shown > limit:
        out.append(f"{INDENT}… +{shown - limit} more lines\n", style="dim")
    out.rstrip()
    return out, added, removed


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}{'es' if word.endswith(('ch', 'sh', 's', 'x')) else 's'}"


def tool_result(name, args, result, ok, before=None, after=None):
    """The ⎿ summary (and diff) under a finished tool call."""
    args = args or {}
    if result == "declined":
        what = {"run_command": "command", "edit_file": f"update to {args.get('path')}",
                "write_file": f"write to {args.get('path')}"}.get(name, name)
        return elbow(f"User rejected {what}", "red")
    if result == "plan mode":
        return elbow("Not allowed in plan mode", "yellow")
    if not ok and name != "run_command":
        return elbow(short(result, 200), "red")
    if name == "read_file":
        return elbow(f"Read {plural(len(result.splitlines()), 'line')}")
    if name == "list_directory":
        return elbow(f"Listed {plural(0 if result == '(empty)' else len(result.splitlines()), 'path')}")
    if name == "search_files":
        return elbow(f"Found {plural(0 if result == '(no matches)' else len(result.splitlines()), 'match')}")
    if name in ("edit_file", "write_file") and after is not None:
        diff, added, removed = diff_lines(before or "", after)
        if name == "write_file" and not before:
            head = Text("\n".join(INDENT + line for line in after.splitlines()[:8]), style="dim")
            more = len(after.splitlines()) - 8
            return Group(elbow(f"Wrote {plural(len(after.splitlines()), 'line')} to {args.get('path')}"), head,
                         *( [Text(f"{INDENT}… +{more} lines", style="dim")] if more > 0 else []))
        summary = f"Updated {args.get('path')} with {plural(added, 'addition')} and {plural(removed, 'removal')}"
        return Group(elbow(summary), diff)
    if name == "web_search":
        return elbow(f"Found {plural(len([l for l in result.splitlines() if l.startswith('URL: ')]), 'result')}")
    if name == "read_page":
        return elbow(f"Read {short(result.splitlines()[0] if result else 'the page', 70)} "
                     f"({len(result) // 1000} K characters)")
    if name.startswith("browser_"):
        lines = result.splitlines()
        if name == "browser_devtools":
            return elbow("\n".join(lines[:3]) + (f"\n… +{len(lines) - 3} lines" if len(lines) > 3 else ""))
        top = [l for l in lines[:4] if l and not l.startswith("URL: ")][:2]
        warn = next((l for l in lines[:5] if l.startswith("DevTools: ")), "")
        return elbow("\n".join(short(l, 100) for l in top + ([warn] if warn and warn not in top else [])),
                     "yellow" if warn else "dim")
    if name == "run_command":
        body, _, status = result.rpartition("\n")
        if not _:
            body, status = "", result
        lines = body.splitlines()
        shown = "\n".join(lines[:4] if ok else lines[-6:])
        extra = len(lines) - (4 if ok else 6)
        text = (shown + (f"\n… +{extra} lines" if extra > 0 else "")) if shown else "(no output)"
        if not ok:
            text += "\n" + status.strip("[]")
        return elbow(text, "dim" if ok else "red")
    return elbow(short(result, 200))


def todo_list(items):
    out = Text()
    for n, item in enumerate(items):
        status = item["status"]
        mark = "☒ " if status == "completed" else "☐ "
        style = "dim strike" if status == "completed" else "bold" if status == "in_progress" else ""
        out.append(ELBOW if n == 0 else INDENT, style="dim")
        out.append(mark + item["content"], style=style)
        if n < len(items) - 1:
            out.append("\n")
    return out


def approval_preview(name, args, before):
    """What the approval menu shows above the choices."""
    if name == "run_command":
        return Panel(Text(args.get("command", ""), style="bold"), title="Bash command", title_align="left",
                     box=box.ROUNDED, border_style=ACCENT, expand=True)
    after = (before.replace(args.get("old_text", ""), args.get("new_text", ""), 1) if name == "edit_file"
             else args.get("content", ""))
    diff, _, _ = diff_lines(before or "", after)
    title = ("Edit file " if name == "edit_file" else "Create file " if not before else "Overwrite file ") + \
        str(args.get("path"))
    return Panel(diff if diff.plain.strip() else Text("(no changes)", style="dim"), title=title, title_align="left",
                 box=box.ROUNDED, border_style=ACCENT, expand=True)


def plan_panel(plan):
    return Panel(Markdown(plan.strip() or "(empty plan)"), title="Ready to code? Here is the plan:",
                 title_align="left", box=box.ROUNDED, border_style=ACCENT, expand=True)
