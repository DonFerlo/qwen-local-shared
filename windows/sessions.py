"""Saved qwen-local conversations, one folder of sessions per project."""
import datetime as dt
import re
import time
import uuid

from engine_core import DATA, read, save, text_of
from permissions import project_key


ATTACHED = re.compile(r"\[File: [^\]\n]+\]\n.*?\n\[End file\]\s*|I ran this command myself:\n.*?\n\[(?:exit code -?\d+|timed out[^\]]*)\]\s*", re.S)


def typed(content):
    """What the user typed, without attached files or the output of their own !commands."""
    return ATTACHED.sub("", text_of(content)).strip()


def folder_for(project):
    path = DATA / "sessions" / project_key(project)
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_id():
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def store(project, session_id, data):
    """Save a session; sessions without messages are not written."""
    if not data.get("messages") and not data.get("summary"):
        return
    first = next((typed(m["content"]) for m in data.get("messages", []) if m["role"] == "user"), "")
    title = data.get("title") or " ".join(first.split())[:80]
    save(folder_for(project) / f"{session_id}.json",
         dict(data, id=session_id, project=str(project), title=title, updated=time.time()))


def listing(project, limit=20):
    """Saved sessions, newest first: dicts with id, title, updated and message count."""
    found = []
    for path in folder_for(project).glob("*.json"):
        data = read(path, None)
        if data:
            found.append(dict(id=data["id"], title=data.get("title") or "(untitled)", updated=data.get("updated", 0),
                              count=sum(m["role"] == "user" for m in data.get("messages", []))))
    return sorted(found, key=lambda s: s["updated"], reverse=True)[:limit]


def load(project, session_id):
    return read(folder_for(project) / f"{session_id}.json", None)


def ago(timestamp):
    seconds = max(0, time.time() - timestamp)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit} ago"
    return "just now"
