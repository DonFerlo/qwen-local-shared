"""The coding agent's file tools, modelled on Claude Code's: glob, grep, read with line ranges, and edits that
need a prior read. Paths are relative to the project folder and may not leave it."""
import difflib
import fnmatch
import os
import re
import tempfile
from pathlib import Path

from project import SKIP, decode

READ_LIMIT = 500          # lines per read_file call unless the model asks for more
READ_CHARS = 60_000
LINE_CHARS = 2000
GREP_LIMIT = 80           # matching lines (content mode) or files (files mode)
GLOB_LIMIT = 200


def tool(name, description, required, properties):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
SCHEMA = [
    tool("glob", "Find files by name pattern, such as '**/*.py' or 'src/**/test_*.js'. Returns paths, most recently "
         "changed first. Use it to find files when you know (part of) their name.", ["pattern"],
         {"pattern": S, "path": dict(S, description="folder to search in (default: the project)")}),
    tool("grep", "Search file contents with a regular expression (Python syntax). Use it first to locate code: "
         "definitions, callers, error messages, config keys. output 'content' (default) returns matching lines as "
         "path:line: text; 'files' returns only the paths. glob limits the files searched, e.g. '*.py'.", ["pattern"],
         {"pattern": S, "path": S, "glob": S, "output": {"type": "string", "enum": ["content", "files"]},
          "context": dict(I, description="lines of context around each match (content mode)"),
          "ignore_case": B}),
    tool("read_file", f"Read a text file with line numbers. Reads up to {READ_LIMIT} lines; for a long file read the "
         "relevant range with offset (first line, 1-based) and limit. Read a file before editing it.", ["path"],
         {"path": S, "offset": I, "limit": I}),
    tool("list_directory", "List a folder's files and subfolders, depth 1-4 (default 2).", [],
         {"path": S, "depth": I}),
    tool("edit_file", "Replace old_text with new_text in a file you have read. old_text must match the file exactly "
         "(including indentation) and only once, unless replace_all is true; include enough surrounding lines to make "
         "it unique. Returns the edited region.", ["path", "old_text", "new_text"],
         {"path": S, "old_text": S, "new_text": S, "replace_all": B}),
    tool("write_file", "Create a new file, or replace a whole file you have read. Prefer edit_file for changes to "
         "existing files.", ["path", "content"], {"path": S, "content": S}),
]
READ_ONLY = {"glob", "grep", "read_file", "list_directory"}


def stamp(path):
    """What identifies a version of a file: a change within the same clock tick still changes the size."""
    info = path.stat()
    return info.st_mtime_ns, info.st_size


class Files:
    """The tools for one project folder. Remembers which files were read, so edits can require it."""

    def __init__(self, folder):
        self.root = Path(folder).resolve()
        self.seen = {}  # resolved path -> (modification time, size) when last read or written

    # --- paths ------------------------------------------------------------------------------------------------
    def resolve(self, rel, must_exist=True):
        rel = Path(rel or ".")
        if rel.anchor or any(":" in p for p in rel.parts):
            raise ValueError("Use a path relative to the project folder.")
        target = (self.root / rel).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("That path is outside the project folder.")
        if must_exist and not target.exists():
            hint = self.similar(rel.name)
            raise ValueError(f"{rel} does not exist." + (f" Did you mean: {', '.join(hint)}?" if hint else ""))
        return target

    def rel(self, path):
        return path.relative_to(self.root).as_posix()

    def walk(self, base):
        for folder, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
            for name in sorted(files):
                yield Path(folder) / name

    def similar(self, name):
        names = {}
        for path in self.walk(self.root):
            names.setdefault(path.name, self.rel(path))
            if len(names) > 5000:
                break
        return [names[n] for n in difflib.get_close_matches(name, list(names), 3, .6)]

    # --- tools ------------------------------------------------------------------------------------------------
    def run(self, name, args):
        return getattr(self, name)(**{k: v for k, v in args.items() if v is not None})

    def glob(self, pattern, path="."):
        base = self.resolve(path)
        pattern = pattern.replace("\\", "/")
        found = [p for p in self.walk(base)
                 if fnmatch.fnmatch(p.relative_to(base).as_posix(), pattern)
                 or ("/" not in pattern and fnmatch.fnmatch(p.name, pattern))
                 or (pattern.startswith("**/") and fnmatch.fnmatch(p.relative_to(base).as_posix(), pattern[3:]))]
        found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        lines = [self.rel(p) for p in found[:GLOB_LIMIT]]
        if len(found) > GLOB_LIMIT:
            lines.append(f"[{len(found) - GLOB_LIMIT} more; narrow the pattern]")
        return "\n".join(lines) or "No files match."

    def grep(self, pattern, path=".", glob=None, output="content", context=0, ignore_case=False):
        try:
            regex = re.compile(pattern, re.I if ignore_case else 0)
        except re.error as exc:
            raise ValueError(f"Invalid regular expression: {exc}. Escape special characters such as ( [ . with \\.")
        base = self.resolve(path)
        paths = [base] if base.is_file() else self.walk(base)
        context = max(0, min(10, int(context or 0)))
        lines, files, matches = [], [], 0
        for file in paths:
            if glob and not fnmatch.fnmatch(file.name, glob) and not fnmatch.fnmatch(self.rel(file), glob):
                continue
            try:
                if file.stat().st_size > 3_000_000:
                    continue
                text = decode(file.read_bytes()).splitlines()
            except (OSError, ValueError):
                continue
            hits = [n for n, line in enumerate(text) if regex.search(line)]
            if not hits:
                continue
            files.append(self.rel(file))
            if output == "files":
                continue
            shown = set()
            for n in hits:
                matches += 1
                for k in range(max(0, n - context), min(len(text), n + context + 1)):
                    if k not in shown:
                        shown.add(k)
                        sep = ":" if k == n else "-"
                        lines.append(f"{self.rel(file)}{sep}{k + 1}{sep} {text[k][:300]}")
                if context:
                    lines.append("--")
                if len(lines) >= GREP_LIMIT:
                    lines.append(f"[stopped after {GREP_LIMIT} lines; narrow the pattern or the path]")
                    return "\n".join(lines)
        if output == "files":
            return "\n".join(files[:GREP_LIMIT]) or "No matches."
        return "\n".join(lines) or "No matches."

    def list_directory(self, path=".", depth=2):
        base = self.resolve(path)
        depth = max(1, min(4, int(depth)))
        out = []
        for folder, dirs, files in os.walk(base):
            level = len(Path(folder).relative_to(base).parts)
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
            for d in dirs:
                out.append(self.rel(Path(folder) / d) + "/")
            out.extend(self.rel(Path(folder) / f) for f in sorted(files))
            if level + 1 >= depth:
                dirs.clear()
            if len(out) >= 400:
                out.append("[more entries not shown]")
                break
        return "\n".join(sorted(out)) or "(empty)"

    def read_file(self, path, offset=1, limit=READ_LIMIT):
        target = self.resolve(path)
        if target.is_dir():
            raise ValueError(f"{path} is a folder; use list_directory.")
        with target.open("rb") as stream:
            lines = decode(stream.read(8_000_000)).splitlines()
        offset, limit = max(1, int(offset)), max(1, int(limit))
        chunk = lines[offset - 1:offset - 1 + limit]
        text, size = [], 0
        for n, line in enumerate(chunk, offset):
            entry = f"{n}: {line[:LINE_CHARS]}"
            size += len(entry)
            if size > READ_CHARS:
                break
            text.append(entry)
        self.seen[target] = stamp(target)
        end = offset + len(text) - 1
        if not lines:
            return "(empty file)"
        note = "" if offset == 1 and end >= len(lines) else \
            f"\n[showing lines {offset}-{end} of {len(lines)}; use offset and limit to read other parts]"
        return "\n".join(text) + note

    def check_read(self, target):
        if target.exists() and self.seen.get(target) != stamp(target):
            what = "has changed since you read it" if target in self.seen else "has not been read yet"
            raise ValueError(f"{self.rel(target)} {what}. Read it with read_file first, then edit.")

    def edit_file(self, path, old_text, new_text, replace_all=False):
        target = self.resolve(path)
        self.check_read(target)
        raw = target.read_bytes()
        original = decode(raw)
        crlf = "\r\n" in original
        text = original.replace("\r\n", "\n")
        old, new = old_text.replace("\r\n", "\n"), new_text.replace("\r\n", "\n")
        if old == new:
            raise ValueError("old_text and new_text are the same.")
        count = text.count(old) if old else 0
        if count == 0:
            raise ValueError("old_text was not found in the file." + self.closest(text, old))
        if count > 1 and not replace_all:
            raise ValueError(f"old_text appears {count} times. Include more surrounding lines to make it unique, or "
                             "set replace_all to change every occurrence.")
        start = text.index(old)
        updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        self.save(target, raw, updated.replace("\n", "\r\n") if crlf else updated)
        first = text[:start].count("\n") + 1
        shown = updated.splitlines()
        lo, hi = max(0, first - 3), min(len(shown), first + new.count("\n") + 3)
        region = "\n".join(f"{n}: {shown[n - 1]}" for n in range(lo + 1, hi + 1))
        return (f"Edited {self.rel(target)}" + (f" ({count} replacements)" if replace_all and count > 1 else "")
                + f". The file now reads, around the change:\n{region}")

    def closest(self, text, old):
        """The file's lines most like the first line of old_text, to show why an edit did not match."""
        lines = text.splitlines()
        first = next((l for l in old.splitlines() if l.strip()), "")
        best = difflib.get_close_matches(first, lines, 1, .5)
        if not best:
            return " Read the file again and copy the text exactly."
        n = lines.index(best[0])
        around = "\n".join(f"{k + 1}: {lines[k]}" for k in range(max(0, n - 2), min(len(lines), n + 3)))
        return f" The most similar lines are:\n{around}\nCopy the text exactly, including indentation."

    def write_file(self, path, content):
        target = self.resolve(path, must_exist=False)
        if target.is_dir():
            raise ValueError(f"{path} is a folder.")
        self.check_read(target)
        existed = target.exists()
        raw = target.read_bytes() if existed else b""
        self.save(target, raw, content)
        return f"{'Replaced' if existed else 'Created'} {self.rel(target)} ({len(content.splitlines())} lines)."

    def save(self, target, raw, content):
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            payload = raw[:2] + content.encode("utf-16-le" if raw[:2] == b"\xff\xfe" else "utf-16-be")
        else:
            try:
                raw.decode("utf-8")
                encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
            except UnicodeDecodeError:
                encoding = "cp1252"
            payload = content.encode(encoding)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
            tmp = Path(out.name)
        try:
            tmp.write_bytes(payload)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        self.seen[target] = stamp(target)
