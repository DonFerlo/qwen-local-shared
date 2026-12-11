"""Local attachments and the five project tools used by the Swift app."""
import os
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from PySide6.QtGui import QTextDocumentFragment
from legacy_doc import extract_text
from pypdf import PdfReader
from striprtf.striprtf import rtf_to_text

from images import IMAGE_EXTS, image_data


SKIP = {".git", ".build", "build", "dist", "node_modules", ".venv", "venv",
        "__pycache__", ".cache", "target", "DerivedData", "Pods", ".gradle", ".next"}
MAX_CHARS = 120_000


def decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\x00" in data:
        raise ValueError("This file is binary.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def attachment(path):
    path = Path(path)
    ext = path.suffix.lower()
    if ext in IMAGE_EXTS:
        return {"name": path.name, "content": "", "image": image_data(path), "truncated": False}
    if ext == ".pdf":
        sections = []
        size = 0
        for page in PdfReader(path).pages:
            part = page.extract_text() or ""
            sections.append(part)
            size += len(part)
            if size > MAX_CHARS:
                break
        text = "\n".join(sections)
    elif ext in {".docx", ".odt"}:
        member = "word/document.xml" if ext == ".docx" else "content.xml"
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo(member).file_size > 64_000_000:
                raise ValueError("Document is too large to extract.")
            root = ElementTree.fromstring(archive.read(member))
        text = "\n".join("".join(p.itertext()) for p in root.iter() if p.tag.rsplit("}", 1)[-1] in {"p", "h"})
    elif ext == ".doc":
        if path.stat().st_size > 64_000_000:
            raise ValueError("Document is too large to extract.")
        text = extract_text(path.read_bytes()).text
    elif ext == ".rtfd" and path.is_dir():
        text = rtf_to_text(decode((path / "TXT.rtf").read_bytes()))
    else:
        with path.open("rb") as stream:
            data = stream.read(4 * MAX_CHARS + 4)
        text = decode(data)
        if ext == ".rtf":
            text = rtf_to_text(text)
        elif ext in {".htm", ".html"}:
            text = QTextDocumentFragment.fromHtml(text).toPlainText()
    if not text.strip():
        raise ValueError("The file contains no extractable text.")
    return {"name": path.name, "content": text[:MAX_CHARS], "truncated": len(text) > MAX_CHARS}


def tool(name, description, required, **fields):
    props = {k: {"type": v} for k, v in fields.items()}
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": required}}}


SCHEMA = [
    tool("list_directory", "List entries in a project folder, depth 1–4.", [], path="string", depth="integer"),
    tool("read_file", "Read a text file, optionally by 1-based inclusive line range.", ["path"],
         path="string", start_line="integer", end_line="integer"),
    tool("search_files", "Find lines containing a string, case-insensitive.", ["query"], path="string", query="string"),
    tool("write_file", "Create or replace a file with user approval.", ["path", "content"], path="string", content="string"),
    tool("edit_file", "Replace a unique exact match with user approval.", ["path", "old_text", "new_text"],
         path="string", old_text="string", new_text="string"),
]


def entries(root, depth):
    for folder, dirs, files in os.walk(root, followlinks=False):
        base = Path(folder)
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (base / d).is_junction()
                        and not (base / d).is_symlink())
        for name in [*dirs, *sorted(files)]:
            path = base / name
            if not path.is_symlink() and not path.is_junction():
                yield path
        if len(base.relative_to(root).parts) + 1 >= depth:
            dirs.clear()


def run_tool(folder, name, args):
    root = Path(folder).resolve(strict=True)
    rel = Path(args.get("path") or ".")
    if rel.anchor or any(":" in p or os.path.isreserved(p) for p in rel.parts if p != ".."):
        raise ValueError("Use a relative project path.")
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Path is outside the connected folder.")
    if name == "list_directory":
        lines = []
        for p in entries(target, min(4, max(1, int(args.get("depth", 2))))):
            lines.append(str(p.relative_to(root)) + ("/" if p.is_dir() else ""))
            if len(lines) >= 500:
                break
        return "\n".join(lines) or "(empty)"
    if name == "search_files":
        query = args["query"].casefold()
        if not query:
            raise ValueError("Supply a search string.")
        lines = []
        for path in [target] if target.is_file() else entries(target, 100):
            try:
                if not path.is_file() or path.stat().st_size > 2_000_000:
                    continue
                for n, line in enumerate(decode(path.read_bytes()).splitlines(), 1):
                    at = line.casefold().find(query)
                    if at >= 0:
                        if len(line) > 400:     # a long line (minified code, one-line JSON): show around the match
                            start = max(0, at - 150)
                            line = ("…" if start else "") + line[start:start + 400] + "…"
                        lines.append(f"{path.relative_to(root)}:{n}: {line}")
                        if len(lines) >= 100:
                            return "\n".join(lines)
            except (OSError, ValueError):
                continue
        return "\n".join(lines) or "(no matches)"
    if name == "read_file":
        with target.open("rb") as stream:
            lines = decode(stream.read(4_000_000)).splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = int(args.get("end_line", len(lines)))
        return "\n".join(f"{n}: {line}" for n, line in enumerate(lines[start-1:end], start))[:40000]
    if name not in {"write_file", "edit_file"}:
        raise ValueError(f"Unknown tool {name}")
    if name == "edit_file":
        raw = target.read_bytes()
        original = decode(raw)
        old, new = args["old_text"], args["new_text"]
        if "\r\n" in original and "\r\n" not in old:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if not old or original.count(old) != 1:
            raise ValueError("The old text must match exactly once.")
        content = original.replace(old, new, 1)
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            payload = raw[:2] + content.encode("utf-16-le" if raw[:2] == b"\xff\xfe" else "utf-16-be")
        else:
            try:
                raw.decode("utf-8")
                encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
            except UnicodeDecodeError:
                encoding = "cp1252"
            payload = content.encode(encoding)
    else:
        payload = args["content"].encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
        tmp = Path(out.name)
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return f"Saved {target.relative_to(root)}"
