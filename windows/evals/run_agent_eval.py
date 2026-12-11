"""Score the qwen-local agent on evals/agent_tasks.py with the real model.

Usage: python evals/run_agent_eval.py LABEL [--suite made|real] [--only a,b] [--effort low] [--repeat N]
Writes one JSON line per task run to evals/results/LABEL.jsonl and prints a summary.
"""
import argparse
import inspect
import os
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
if os.environ.get("AGENT_DIR"):  # an older agent.py to compare against, e.g. from git
    sys.path.insert(0, os.environ["AGENT_DIR"])
sys.stdout.reconfigure(encoding="utf-8")

import engine_core  # noqa: E402
from agent import Agent, UI  # noqa: E402
from agent_tasks import TASKS  # noqa: E402
import real_tasks  # noqa: E402
from real_tasks import TASKS as REAL_TASKS  # noqa: E402
from permissions import Permissions  # noqa: E402

LIMIT = 900  # seconds per task
TRANSCRIPTS = None  # folder for each run's conversation, set in main()


class Recorder(UI):
    def __init__(self, deadline):
        self.deadline, self.calls, self.notices = deadline, [], []

    def tool_started(self, name, args):
        self.calls.append(name)

    def notice(self, text):
        self.notices.append(text)

    def approve(self, name, args, rule):
        return "yes", ""

    def approve_plan(self, plan):
        return "auto", ""

    def tick(self):
        if time.monotonic() > self.deadline:
            raise KeyboardInterrupt


class EngineLost(Exception):
    pass


LOW = []  # (time, available MB, biggest processes) whenever free RAM ran low


def watch_memory():
    import psutil
    while True:
        avail = psutil.virtual_memory().available // 2**20
        if avail < 2048:
            procs = []
            for proc in psutil.process_iter(["name", "memory_info"]):
                try:
                    procs.append((proc.info["memory_info"].rss // 2**20, proc.info["name"], proc.pid))
                except (psutil.Error, AttributeError):
                    pass
            LOW.append((time.strftime("%H:%M:%S"), avail, sorted(procs, reverse=True)[:5]))
        time.sleep(.5)


def run_task(spec, state, settings):
    folder = Path(tempfile.mkdtemp(prefix=f"qleval-{spec['name']}-"))
    try:
        for rel, text in spec["files"].items():
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        if spec.get("setup"):
            spec["setup"](folder)
        ui = Recorder(time.monotonic() + spec.get("limit", LIMIT))
        perms = Permissions(folder, "bypass")
        perms.path = folder.parent / f"{folder.name}.perms.json"
        bot = Agent(folder, settings, state["port"], state["key"], ui, perms)
        started, answer, error, peak = time.monotonic(), "", "", 0
        original = bot.complete

        def tracked(body, show=True):
            nonlocal peak
            result = original(body, show)
            peak = max(peak, bot.context_tokens)
            return result
        bot.complete = tracked
        try:
            answer = getattr(bot, "ask", bot.turn)(spec["prompt"]) or ""
        except Exception as exc:  # timeouts arrive as Interrupted
            error = f"{type(exc).__name__}: {exc}"[:300]
            if "WinError 100" in error or "connection" in error.lower():
                raise EngineLost(error)
        seconds = time.monotonic() - started
        if TRANSCRIPTS:
            short = lambda m: {**m, "content": m["content"] if len(str(m.get("content", ""))) < 1500
                               else m["content"][:700] + " [...] " + m["content"][-700:]}
            TRANSCRIPTS.mkdir(parents=True, exist_ok=True)
            n = len(list(TRANSCRIPTS.glob(f"{spec['name']}-*.json"))) + 1
            (TRANSCRIPTS / f"{spec['name']}-{n}.json").write_text(
                json.dumps([short(m) for m in bot.messages], indent=1, ensure_ascii=False), encoding="utf-8")
        check = spec["check"]
        try:
            if "answer" in inspect.signature(check).parameters:
                ok, why = check(folder, answer=answer)
            else:
                ok, why = check(folder)
        except Exception as exc:
            ok, why = False, f"check failed: {exc}"[:300]
        import psutil
        server = next((p.memory_info().rss // 2**20 for p in psutil.process_iter(["name"])
                       if p.info["name"] == "llama-server.exe"), 0)
        return dict(task=spec["name"], ok=bool(ok), server_mb=server, why=why, seconds=round(seconds), calls=len(ui.calls),
                    tools=ui.calls, prompt_tokens=bot.totals["prompt"], written=bot.totals["completion"],
                    peak_context=peak, error=error, notices=ui.notices, answer=answer[-600:])
    finally:
        stop_leftovers(folder)
        shutil.rmtree(folder, ignore_errors=True)


def stop_leftovers(folder):
    """Kill anything still running from this task (e.g. a hung reproduction whose shell was killed),
    so it cannot slow down the tasks after it."""
    import psutil
    venv = str(Path(real_tasks.VENV_PY).parent.parent).lower()
    for proc in psutil.process_iter(["pid", "exe", "cwd", "cmdline"]):
        try:
            if proc.pid == os.getpid():
                continue
            exe = (proc.info["exe"] or "").lower()
            where = (proc.info["cwd"] or "").lower()
            if str(folder).lower() in where or exe.startswith(venv):
                proc.kill()
        except (psutil.Error, OSError):
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("label")
    parser.add_argument("--only", default="")
    parser.add_argument("--effort", default=None)
    parser.add_argument("--attempts", type=int, default=1)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--resume", action="store_true", help="skip tasks already in LABEL.jsonl")
    parser.add_argument("--suite", choices=["made", "real"], default="made",
                        help="made: evals/agent_tasks.py; real: real bug fixes from evals/real_tasks.json")
    args = parser.parse_args()
    threading.Thread(target=watch_memory, daemon=True).start()
    settings = engine_core.load_settings()
    if args.effort:
        settings["effort"] = args.effort
    settings["attempts"] = args.attempts
    state = engine_core.connect(settings, lambda s, m: None, lambda: False, 900)
    global TRANSCRIPTS
    TRANSCRIPTS = HERE / "results" / f"{args.label}-transcripts"
    out = HERE / "results" / f"{args.label}.jsonl"
    out.parent.mkdir(exist_ok=True)
    rows = []
    done = set()
    if args.resume and out.exists():
        done = {json.loads(line)["task"] for line in out.read_text(encoding="utf-8").splitlines() if line.strip()}
    try:
        for _ in range(args.repeat):
            for spec in (REAL_TASKS if args.suite == "real" else TASKS):
                if args.only and spec["name"] not in args.only.split(","):
                    continue
                if spec["name"] in done:
                    continue
                for attempt in range(3):
                    try:
                        row = run_task(spec, state, settings)
                        break
                    except EngineLost as lost:
                        for entry in LOW[-6:]:
                            print("  low RAM:", entry, flush=True)
                        host = engine_core.host_state() or {}
                        print(f"  engine lost during {spec['name']} ({lost}); host says: {host.get('state')} "
                              f"{host.get('message')}; reconnecting", flush=True)
                        time.sleep(5)
                        if host.get("state") == "failed":
                            engine_core.control(host, "POST", "/restart", engine_core.engine_settings(settings))
                        state = engine_core.connect(settings, lambda s, m: None, lambda: False, 900)
                else:
                    continue
                rows.append(row)
                with out.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
                print(f"{'PASS' if row['ok'] else 'FAIL'} {row['task']:20} {row['seconds']:4}s {row['calls']:3} calls "
                      f"peak {row['peak_context']:6} tok  engine {row['server_mb']:6} MB  {'' if row['ok'] else row['why']} {row['error']}", flush=True)
    finally:
        engine_core.unregister()
    passed = sum(r["ok"] for r in rows)
    print(f"\n{args.label}: {passed}/{len(rows)} passed, {sum(r['seconds'] for r in rows)} s, "
          f"{sum(r['written'] for r in rows)} tokens written, mean peak context "
          f"{sum(r['peak_context'] for r in rows) // max(1, len(rows))}")


if __name__ == "__main__":
    main()
