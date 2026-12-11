"""Permission modes and saved command rules for qwen-local."""
import hashlib
import re
import shlex

from engine_core import DATA, read, save

# Shift+Tab cycles through these, in this order.
MODES = ("default", "accept_edits", "plan", "bypass")
# ⏸ and ⏺ are drawn as coloured emoji in Windows Terminal, so the modes use ▸ and ◇.
LABELS = {"default": "", "accept_edits": "▸▸ accept edits on", "plan": "◇ plan mode on",
          "bypass": "▸▸ bypass permissions on"}
# Reading and the private browser need no approval: the browser has no logins and cannot touch the project.
READ_TOOLS = {"list_directory", "read_file", "search_files", "todo_write", "web_search", "read_page",
              "browser_open", "browser_act", "browser_snapshot", "browser_devtools"}
EDIT_TOOLS = {"write_file", "edit_file"}
# A saved rule never matches a command that chains, pipes, redirects or substitutes: "py -m unittest; del x"
# must not run because "py -m unittest" was allowed.
UNSAFE = re.compile(r"[;&|`<>\n\r]|\$\(|@\(")


def project_key(folder):
    return hashlib.sha256(str(folder).casefold().encode()).hexdigest()[:16]


def command_prefix(command):
    """The rule suggested for 'always allow': the leading words of a simple command, up to three, stopping at the
    first argument that looks like a path, a file or a quoted value. None for chained or unparsable commands."""
    if UNSAFE.search(command):
        return None
    try:
        words = shlex.split(command, posix=False)
    except ValueError:
        return None
    prefix = []
    for word in words[:3]:
        if prefix and re.search(r"[\\/.\"':=*]", word):
            break
        prefix.append(word)
    return " ".join(prefix) or None


def matches(rule, command):
    if UNSAFE.search(command):
        return False
    words = command.split()
    return words[:len(rule.split())] == rule.split()


class Permissions:
    def __init__(self, folder, mode="default"):
        self.path = DATA / "permissions" / (project_key(folder) + ".json")
        self.mode = mode
        self.rules = read(self.path, {}).get("commands", [])

    def cycle(self):
        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        return self.mode

    def allow_command(self, rule):
        if rule and rule not in self.rules:
            self.rules.append(rule)
            self.save()

    def remove(self, rule):
        self.rules = [r for r in self.rules if r != rule]
        self.save()

    def save(self):
        self.path.parent.mkdir(exist_ok=True)
        save(self.path, {"commands": self.rules})

    def decide(self, name, args):
        """'allow', 'ask' or 'deny' for one tool call in the current mode."""
        if name in READ_TOOLS or name == "exit_plan_mode":
            return "allow"
        if self.mode == "plan":
            return "deny"
        if self.mode == "bypass":
            return "allow"
        if name in EDIT_TOOLS:
            return "allow" if self.mode == "accept_edits" else "ask"
        if name == "run_command":
            command = str(args.get("command", ""))
            return "allow" if any(matches(rule, command) for rule in self.rules) else "ask"
        return "ask"
