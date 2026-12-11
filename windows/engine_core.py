"""Qt-free engine pieces shared by the desktop app, the engine host and the qwen-local CLI."""
import hashlib
import http.client
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psutil


HERE = Path(__file__).resolve().parent
# 4-bit on Windows: on the RTX 4060 PC it scored 42/42 + 36/37 against 40/42 + 32/37 for UD-IQ2_XS, used half the
# tokens, and writes faster (33 vs 31 tok/s) because the CPU decodes 4-bit experts faster than 2-bit ones.
MODELS = HERE.parent / "models" / "UD-IQ4_XS"
VISION = HERE.parent / "models" / "mmproj-BF16.gguf"
# Earlier default model folders; settings that still point at one get the current folder.
OLD_MODEL_DIRS = (str(HERE.parent / "models" / "UD-IQ2_XS"),)
SERVER = HERE / "runtime" / "llama-server.exe"
DATA = Path(os.environ.get("QWEN_LOCAL_DATA") or Path(os.environ["LOCALAPPDATA"]) / "QwenLocal")
DATA.mkdir(exist_ok=True, parents=True)
STATE = DATA / "engine.json"
CLIENTS = DATA / "clients"
EFFORT = {"off": "Instant", "low": "Think a little", "high": "Think", "xhigh": "Think hard"}
# The first default prompt; settings that still hold it get the current one.
OLD_PROMPTS = ("You are a helpful, direct assistant running locally on the user's PC. Answer the question that was "
               "asked, completely and honestly. Use Markdown for formatting and fenced code blocks for code.",)
# Scored on 44 checkable tasks (math, logic, format rules, code run against tests), two runs each: 41.5/44 and
# 10% fewer tokens, against 40.5/44 for the first prompt.
DEFAULTS = dict(prompt="You are a helpful, direct assistant running locally on the user's PC. "
                "Answer the question that was asked, completely and honestly; if you are unsure, say so instead of "
                "guessing. Follow format instructions exactly. For math, logic and counting, check your result "
                "before answering. Use Markdown for formatting and fenced code blocks for code.",
                effort="low", context=98304, threads=6, mtp=True, focus="Off", apps="",
                focus_all=True, excluded="Code.exe\nCodex.exe\nTaskmgr.exe", auto_approve=False, web=True, tor=False, auto_compact=True,
                reserve=512, extra="", directory=str(MODELS))
# Settings that change how llama-server starts; a change restarts the engine.
ENGINE_KEYS = ("directory", "context", "threads", "mtp", "reserve", "extra")
# Scored on the PC with an 18K-token chat holding 20 facts and 3 late corrections: this prompt kept 20/20 in
# three runs; the first version dropped the user's formatting preference (19/20).
COMPACT_PROMPT = ("Summarize our conversation so far so the summary can fully replace the earlier messages. Start "
                  "with how the user wants you to respond (format, length, language, tone). Then preserve every "
                  "concrete detail exactly: names, dates, times, numbers, prices, booking codes, file names, "
                  "versions, URLs, decisions and their reasons, constraints, and open tasks. When something was "
                  "changed or corrected later, keep only the newest value. Leave out general advice that could "
                  "simply be given again. Include whatever still matters from any earlier summary. Write compact "
                  "Markdown notes under headings, at most about 800 words, and add nothing new.")

IMAGE_DATA = re.compile(r"data:image/[a-z+]+;base64,[A-Za-z0-9+/=]+")
IMAGE_CHARS = 5000  # an image of up to 1280 px is about 1,500 tokens, counted as this many characters


def sized(value):
    """Characters a message list takes as JSON, counting each image as IMAGE_CHARS instead of its data."""
    text = json.dumps(value, ensure_ascii=False)
    return len(IMAGE_DATA.sub("", text)) + IMAGE_CHARS * len(IMAGE_DATA.findall(text))


# Pieces Qwen's tokenizer gives at least one token each: a digit, a run of ASCII letters (about 4 letters a
# token), any other letter or symbol, and a line break or indentation. A single space joins the next word.
TOKEN_PIECES = re.compile(r"[A-Za-z]+|\d|\s*\n\s*|\s{2,}|\S")


def count_tokens(value):
    """A cautious token count for text, or for messages as JSON (images as IMAGE_CHARS each). Dense JSON is about
    1.5 characters a token and prose about 4, so a flat characters-per-token rule badly undercounts JSON."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    images = len(IMAGE_DATA.findall(text))
    if images:
        text = IMAGE_DATA.sub("", text)
    tokens = 0
    for piece in TOKEN_PIECES.findall(text):
        tokens += (len(piece) + 3) // 4 if piece[0].isascii() and piece[0].isalpha() else 1
    return tokens + images * IMAGE_CHARS // 3


def fit_tokens(text, limit, hint=""):
    """text cut to about limit tokens: most of its start and some of its end, with a note of what was left out."""
    if count_tokens(text) <= limit:
        return text
    lo, hi = 0, len(text)               # the longest start that fits in three quarters of the limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count_tokens(text[:mid]) <= limit * 3 // 4:
            lo = mid
        else:
            hi = mid - 1
    head = lo
    lo, hi = 0, len(text) - head        # then the longest end that fits in the rest
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count_tokens(text[len(text) - mid:]) <= limit // 4:
            lo = mid
        else:
            hi = mid - 1
    tail = lo
    left = len(text) - head - tail
    note = f"\n[… {left:,} characters left out: too long for the context."
    return text[:head] + note + (f" {hint}" if hint else "") + "]\n" + text[len(text) - tail:]


def with_images(text, images):
    """Message content: plain text, or text followed by image parts when there are images (data URLs)."""
    if not images:
        return text
    return [{"type": "text", "text": text}, *({"type": "image_url", "image_url": {"url": url}} for url in images)]


def text_of(content):
    """The text of message content that may carry image parts."""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
    return content or ""


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        # Windows refuses the replace while another process has the file open for reading (the app and the CLI
        # read engine.json every half second), so retry briefly.
        for attempt in range(50):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 49:
                    raise
                time.sleep(.02)
    finally:
        tmp.unlink(missing_ok=True)


def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default
    except (OSError, ValueError):
        return default


def load_settings():
    """The user's saved settings over the defaults, with values from earlier versions updated."""
    settings = DEFAULTS | read(DATA / "settings.json", {})
    if settings["prompt"] in OLD_PROMPTS:
        settings["prompt"] = DEFAULTS["prompt"]
    if settings["directory"] in OLD_MODEL_DIRS:
        settings["directory"] = DEFAULTS["directory"]
    return settings


def engine_settings(settings):
    return {k: settings[k] for k in ENGINE_KEYS}


def verified_model(directory):
    files = []
    stamp = []
    for line in (MODELS / "SHA256SUMS.txt").read_text().splitlines():
        digest, filename = line.split()
        path = Path(directory) / filename
        if not path.is_file():
            raise RuntimeError(f"Missing {filename}. Run windows/download-model.ps1.")
        st = path.stat()
        stamp.append([str(path.resolve()), st.st_size, st.st_mtime_ns, digest])
        files.append((path, digest))
    cache = DATA / "verified-model.json"
    if read(cache, []) != stamp:
        for path, digest in files:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError(f"Model checksum mismatch in {path.name}.")
        save(cache, stamp)
    return files[0][0]


def server_args(settings, model, port):
    """llama-server's command line for these settings."""
    args = [str(SERVER), "-m", str(model), "--port", str(port),
            "-a", "local", "-c", str(settings["context"]), "-t", str(settings["threads"]),
            "--parallel", "1", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--jinja",
            "--fit", "on", "--fit-target", str(settings["reserve"]), "--lazy-mode", "on",
            # 2048-token batches read prompts about 4x faster on CUDA. The model is copied into RAM: about 18 GB
            # that stays put. Memory-mapped it grew to 25 GB over a long session (Windows keeps every page it
            # touched, including the layers already copied to the GPU), until free RAM fell under 0.5 GB.
            "--load-mode", "none", "-b", "2048", "-ub", "2048",
            # RAM the server adds on top of the model during a session. The prompt cache keeps earlier
            # conversation states so switching chats is quick, and context checkpoints (68 MB each for this
            # model) let it rewind without re-reading the prompt. The defaults, 8 GB and 32 checkpoints, took the
            # PC under 0.5 GB of free RAM in long sessions; with Discord and a browser open even 2 GB and 32 did.
            # Now at most about 1.6 GB; the cost is re-reading a long chat (about 20 s) after switching chats.
            "--cache-ram", "1024", "--ctx-checkpoints", "8"]
    if settings["mtp"]:
        # Measured on the RTX 4060 with 96K context: drafting 2 tokens writes code 35% and edits 40% faster and
        # prose 10% slower; 3 tokens costs prose 17%. A q8_0 draft cache leaves room for the model's own layers.
        args += ["--spec-type", "draft-mtp", "--spec-draft-n-max", "2", "-ctkd", "q8_0", "-ctvd", "q8_0"]
    if VISION.exists():
        # Image input. The vision encoder runs on the CPU: on the GPU this llama.cpp build fails with a CUDA error,
        # and on the CPU it costs 0.7 GB of RAM and no speed.
        args += ["--mmproj", str(VISION), "--no-mmproj-offload"]
    args += shlex.split(settings["extra"])
    args += ["--offline", "--no-ui", "--host", "127.0.0.1"]
    return args


def sampling(effort):
    """Thinking switch and Qwen's recommended sampling for a thinking level."""
    thinking = effort != "off"
    return dict(chat_template_kwargs={"enable_thinking": thinking, "reasoning_effort": effort,
                                      "preserve_thinking": False}, top_k=20, min_p=0, repeat_penalty=1,
                temperature=1.0 if thinking else .7, top_p=.95 if thinking else .8,
                presence_penalty=0 if thinking else 1.5)


def xml_calls(text, names):
    """Some templates leave Qwen's XML calls in the visible completion."""
    calls = []
    def convert(match):
        body = match[1]
        fn = re.search(r"<function=([^>\n]+)>", body)
        if not fn or fn[1] not in names:
            return match[0]
        args = dict(re.findall(r"<parameter=([^>\n]+)>\n?(.*?)\n?</parameter>", body, re.S))
        calls.append({"id":uuid.uuid4().hex, "type":"function",
                      "function":{"name":fn[1], "arguments":json.dumps(args)}})
        return ""
    cleaned = re.sub(r"<tool_call>(.*?)</tool_call>", convert, text, flags=re.S)
    return cleaned.strip(), calls


# --- Engine host client -------------------------------------------------------------------------------------
# One background process (engine_host.py) owns llama-server. The app and the CLI register as clients; the host
# unloads the model when none is left.

def alive(pid):
    try:
        return psutil.Process(int(pid)).is_running()
    except (psutil.Error, ValueError, TypeError):
        return False


def host_state():
    """The running host's published state, or None when no host is running."""
    state = read(STATE, None)
    return state if state and alive(state.get("host_pid")) else None


def register(pid=None):
    CLIENTS.mkdir(exist_ok=True)
    (CLIENTS / str(pid or os.getpid())).touch()


def unregister(pid=None):
    (CLIENTS / str(pid or os.getpid())).unlink(missing_ok=True)


def ensure_host():
    """Start the engine host unless one is running. A second host started at the same time exits by itself."""
    if host_state():
        return
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    command = [str(pythonw if pythonw.exists() else python), str(HERE / "engine_host.py")]
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        # Outlive the terminal or app that started it, when its job allows that.
        subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        subprocess.Popen(command, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def control(state, method, path, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", state["control_port"], timeout=timeout)
    try:
        conn.request(method, path, json.dumps(body).encode() if body is not None else None,
                     {"Authorization": "Bearer " + state["key"], "Content-Type": "application/json"})
        reply = conn.getresponse()
        data = json.load(reply)
        if reply.status != 200:
            raise RuntimeError(data.get("error", f"engine host answered {reply.status}"))
        return data
    finally:
        conn.close()


def connect(settings, on_status=lambda state, message: None, cancelled=lambda: False, timeout=900):
    """Register this process, start the host if needed and wait until the model is ready.
    Returns the ready state (port and key of llama-server). Raises RuntimeError when loading fails."""
    register()
    wanted = engine_settings(settings)
    deadline = time.monotonic() + timeout
    restarted = False
    last = None
    while not cancelled():
        state = host_state()
        if not state:
            ensure_host()
            for _ in range(100):
                state = host_state()
                if state or cancelled():
                    break
                time.sleep(.1)
            if not state:
                raise RuntimeError("The engine host did not start. See server.log in " + str(DATA))
        try:
            status = control(state, "GET", "/status")
        except (OSError, ValueError, RuntimeError):
            time.sleep(.5)
            continue
        if status["settings"] != wanted and not restarted:
            control(state, "POST", "/restart", wanted)
            restarted = True
            continue
        if (status["state"], status["message"]) != last:
            last = (status["state"], status["message"])
            on_status(*last)
        if status["state"] == "ready" and status["settings"] == wanted:
            return status
        if status["state"] == "failed":
            raise RuntimeError(status["message"])
        if time.monotonic() > deadline:
            raise RuntimeError("The engine did not finish loading. See server.log in " + str(DATA))
        time.sleep(.5)
    raise RuntimeError("cancelled")
