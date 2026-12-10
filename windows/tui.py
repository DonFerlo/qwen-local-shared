"""Terminal input for qwen-local: the prompt box with its footer, completions, menus and the Esc key watcher."""
import msvcrt
import os
import shutil
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.shortcuts import choice
from prompt_toolkit.styles import Style

from project import SKIP

STYLE = Style.from_dict({
    "rule": "#666666", "prompt": "bold", "bottom-toolbar": "noreverse #888888 bg:default",
    "mode-accept_edits": "#b48ead bold", "mode-plan": "#5fafaf bold", "mode-bypass": "#e06c75 bold",
    "completion-menu": "bg:#262626 #bbbbbb", "completion-menu.completion.current": "bg:#d97757 #000000",
    "completion-menu.meta.completion": "bg:#262626 #777777",
    "completion-menu.meta.completion.current": "bg:#d97757 #000000",
})


class EscWatch:
    """Polled while the model works: Esc stops it like Ctrl+C. Other keys typed meanwhile are kept as type-ahead."""

    def __init__(self):
        self.typed = ""

    def tick(self):
        while msvcrt.kbhit():
            key = msvcrt.getwch()
            if key == "\x1b":
                raise KeyboardInterrupt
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


def rule():
    return "─" * max(20, shutil.get_terminal_size().columns - 1)


def make_session(history, completer, footer, on_cycle, on_paste_image=None):
    keys = KeyBindings()

    @keys.add("escape", "v")
    def _(event):
        """Alt+V: attach the image on the clipboard (Windows Terminal keeps Ctrl+V for pasting text)."""
        label = on_paste_image() if on_paste_image else None
        if label:
            event.current_buffer.insert_text(label + " ")

    @keys.add("escape", "enter")
    def _(event):
        event.current_buffer.insert_text("\n")

    @keys.add("s-tab")
    def _(event):
        on_cycle()
        event.app.invalidate()

    return PromptSession(history=FileHistory(str(history)), completer=completer, complete_while_typing=True,
                         key_bindings=keys, style=STYLE, bottom_toolbar=lambda: footer(),
                         reserve_space_for_menu=6)


def prompt(session, default=""):
    message = FormattedText([("class:rule", rule() + "\n"), ("class:prompt", "> ")])
    return session.prompt(message, default=default)


def menu(message, options, default=None):
    """Arrow-key choice. Esc picks the last option (the 'no' answer)."""
    keys = KeyBindings()

    @keys.add("escape", eager=True)
    def _(event):
        event.app.exit(result=options[-1][0])

    return choice(message, options=options, default=default, style=STYLE, symbol="❯", key_bindings=keys)


def ask_text(message):
    try:
        return PromptSession(style=STYLE).prompt(FormattedText([("class:prompt", message)])).strip()
    except (KeyboardInterrupt, EOFError):
        return ""
