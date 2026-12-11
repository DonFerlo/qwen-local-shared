"""Terminal input for qwen-local: the prompt box with its footer, completions, menus and the Esc key watcher."""
import msvcrt
import os
import shutil
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import has_completions
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.shortcuts import choice
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame
from prompt_toolkit.widgets.base import Border

from project import SKIP

ACCENT, ACCENT2, DIM, FAINT = "#8b7cf6", "#b4a9ff", "#7a7f8c", "#4b4f5a"
STYLE = Style.from_dict({
    "rule": FAINT, "prompt": f"bold {ACCENT}", "frame.border": "#3d3a5c", "hint": DIM, "key": ACCENT,
    "mode-accept_edits": "#c792ea bold", "mode-plan": "#5ccfe6 bold", "mode-bypass": "#f07178 bold",
    "meter": ACCENT, "meter.empty": FAINT, "meter.high": "#ffcb6b", "info": DIM,
    "qmenu": "#bbbbc8", "qmenu.meta": DIM, "qmenu.current": f"bg:#2a2640 {ACCENT2} bold",
    "qmenu.current.meta": "bg:#2a2640 #bbbbc8",
    # choice() menus for approvals and settings
    "selected-option": f"{ACCENT2} bold", "number": FAINT, "frame.border.choice": "#3d3a5c",
    "completion-menu": "bg:#1e1c2e #bbbbbb", "completion-menu.completion.current": f"bg:{ACCENT} #000000",
})
for name, char in (("TOP_LEFT", "╭"), ("TOP_RIGHT", "╮"), ("BOTTOM_LEFT", "╰"), ("BOTTOM_RIGHT", "╯")):
    setattr(Border, name, char)


class EscWatch:
    """Polled while the model works: Esc stops it like Ctrl+C. Text typed meanwhile shows under the animation;
    Enter sends it into the task in progress (on_submit). Unsent text becomes the start of the next message."""

    def __init__(self):
        self.typed = ""
        self.on_submit = None

    def tick(self):
        while msvcrt.kbhit():
            key = msvcrt.getwch()
            if key == "\x1b":
                raise KeyboardInterrupt
            if key in ("\r", "\n"):
                if self.typed.strip() and self.on_submit:
                    text, self.typed = self.typed, ""
                    self.on_submit(text)       # may raise Steered, to pause the answer being written
                continue
            if key in ("\x00", "\xe0"):  # arrow and function keys arrive as two characters
                msvcrt.getwch()
            elif key == "\x08":
                self.typed = self.typed[:-1]
            elif key.isprintable():
                self.typed += key

    def take(self):
        typed, self.typed = self.typed, ""
        return typed


class Completions(Completer):
    """/commands at the start of the input, @files anywhere."""

    def __init__(self, folder, commands):
        self.folder = Path(folder)
        self.commands = commands
        self.files = None

    def project_files(self):
        if self.files is None:
            self.files = []
            for root, dirs, names in os.walk(self.folder):
                dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
                base = Path(root).relative_to(self.folder)
                self.files += [str(base / n).replace("\\", "/").removeprefix("./") for n in sorted(names)]
                if len(self.files) > 5000:
                    break
        return self.files

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if text.startswith("/") and " " not in text:
            for name, help_text in self.commands:
                if name.startswith(text):
                    yield Completion(name, -len(text), display_meta=help_text)
            return
        word = text.rsplit(None, 1)[-1] if text.strip() else ""
        if word.startswith("@"):
            query = word[1:].casefold()
            found = [f for f in self.project_files() if query in f.casefold()]
            found.sort(key=lambda f: (not f.casefold().startswith(query), not Path(f).name.casefold().startswith(query),
                                      len(f)))
            for path in found[:30]:
                yield Completion("@" + path, -len(word))


class InputBox:
    """The message box: a rounded frame with the input, the status line right under it, and below that the
    matching /commands or @files. It is erased after Enter; the CLI prints the message itself."""

    MENU_ROWS = 8

    def __init__(self, history, completer, footer, on_cycle, on_paste_image=None):
        self.buffer = Buffer(history=FileHistory(str(history)), completer=completer, complete_while_typing=True,
                             multiline=True)
        keys = KeyBindings()

        @keys.add("enter")
        def _(event):
            buffer = event.current_buffer
            state = buffer.complete_state
            if state and state.completions:
                picked = state.current_completion or state.completions[0]
                buffer.apply_completion(picked)
                if not picked.text.startswith("/"):
                    buffer.insert_text(" ")
                    return
            event.app.exit(result=buffer.text)

        @keys.add("escape", "enter")
        def _(event):
            event.current_buffer.insert_text("\n")

        @keys.add("escape", "v")
        def _(event):
            """Alt+V: attach the image on the clipboard (Windows Terminal keeps Ctrl+V for pasting text)."""
            label = on_paste_image() if on_paste_image else None
            if label:
                event.current_buffer.insert_text(label + " ")

        @keys.add("s-tab")
        def _(event):
            on_cycle()
            event.app.invalidate()

        @keys.add("c-c")
        def _(event):
            if event.current_buffer.text:
                event.current_buffer.reset()
            else:
                event.app.exit(exception=KeyboardInterrupt)

        @keys.add("c-d")
        def _(event):
            if not event.current_buffer.text:
                event.app.exit(exception=EOFError)

        def prefix(line, wrapped):
            return [("class:prompt", "❯ ")] if line == 0 and wrapped == 0 else [("", "  ")]

        body = Window(BufferControl(self.buffer), wrap_lines=True, dont_extend_height=True,
                      height=Dimension(min=1, max=12), get_line_prefix=prefix)
        menu = ConditionalContainer(Window(FormattedTextControl(self.menu), dont_extend_height=True),
                                    filter=has_completions)
        root = HSplit([Frame(body), Window(FormattedTextControl(footer), height=1, dont_extend_height=True), menu])
        self.app = Application(layout=Layout(root, focused_element=body), key_bindings=keys, style=STYLE,
                               full_screen=False, erase_when_done=True)

    def menu(self):
        state = self.buffer.complete_state
        if not state:
            return []
        items, current = state.completions, state.complete_index or 0
        top = max(0, min(current - self.MENU_ROWS // 2, len(items) - self.MENU_ROWS))
        width = max((len(c.text) for c in items[top:top + self.MENU_ROWS]), default=0) + 4
        out = []
        for n, item in enumerate(items[top:top + self.MENU_ROWS], top):
            on = n == current if state.complete_index is not None else n == 0
            style = "class:qmenu.current" if on else "class:qmenu"
            out.append((style, ("  ❯ " if on else "    ") + item.text.ljust(width)))
            out.append((style.replace("current", "current.meta") if on else "class:qmenu.meta",
                        item.display_meta_text or ""))
            out.append(("", "\n"))
        if len(items) > self.MENU_ROWS:
            out.append(("class:hint", f"    {len(items)} matches · ↑↓ to choose · enter to pick\n"))
        return out[:-1] if out and out[-1] == ("", "\n") else out

    def ask(self, default=""):
        self.buffer.reset(Document(default, len(default)))
        text = self.app.run()
        if text.strip():
            self.buffer.history.append_string(text)
        return text


def make_session(history, completer, footer, on_cycle, on_paste_image=None):
    return InputBox(history, completer, footer, on_cycle, on_paste_image)


def prompt(session, default=""):
    return session.ask(default)


def menu(message, options, default=None):
    """Arrow-key choice. Esc picks the last option (the 'no' answer)."""
    keys = KeyBindings()

    @keys.add("escape", eager=True)
    def _(event):
        event.app.exit(result=options[-1][0])

    return choice(FormattedText([("bold", message)]), options=options, default=default, style=STYLE, symbol="❯",
                  key_bindings=keys)


def ask_text(message):
    try:
        return PromptSession(style=STYLE).prompt(FormattedText([("class:prompt", message)])).strip()
    except (KeyboardInterrupt, EOFError):
        return ""
