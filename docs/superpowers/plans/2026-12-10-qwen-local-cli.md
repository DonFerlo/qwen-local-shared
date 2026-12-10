# Qwen Local CLI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `qwen-local` terminal coding assistant on the Windows PC that shares one model engine with the
Qwen Local desktop app. Spec: `docs/superpowers/specs/2026-12-10-qwen-local-cli-design.md`.

**Architecture:** A Qt-free `engine_core.py` holds settings, server arguments and the host client protocol.
`engine_host.py` is a background process that owns `llama-server` and unloads it when no client is left.
`engine.py` (Qt) and the new `agent.py` + `cli.py` are clients of the host.

**Tech Stack:** Python 3.13 (windows/.venv), llama.cpp b13101 `llama-server`, `rich`, `prompt_toolkit`,
`psutil`, `pywin32`, `unittest`.

All code runs and is tested on the gaming PC (`C:\Users\patri\qwenlocal`), never on the Mac.
Tests: `cd windows; $env:QT_QPA_PLATFORM="offscreen"; .\.venv\Scripts\python.exe -m unittest <modules>`.

---

### Task 1: Qt-free engine core

**Files:** Create `windows/engine_core.py`; modify `windows/engine.py`; test `windows/test_core.py`.

- [ ] Move `HERE`, `MODELS`, `SERVER`, `DATA`, `EFFORT`, `OLD_PROMPTS`, `OLD_MODEL_DIRS`, `DEFAULTS`, `save`,
      `read`, `verified_model`, `COMPACT_PROMPT`, `xml_calls` into `engine_core.py`; `engine.py` re-exports them.
- [ ] Add `server_args(settings, port)` (the argument list `Engine._serve` builds today), `ENGINE_KEYS`,
      `engine_settings(settings)`, `load_settings()` (settings.json over DEFAULTS, with migrations) and
      `sampling(effort)` (the thinking/sampling fields `request_body` sets today; `request_body` uses it).
- [ ] `DATA` honours `QWEN_LOCAL_DATA`; tests use a temp folder.
- [ ] Test: `server_args` keeps the tuned flags (`--load-mode none`, `-ub 2048`, `-fa on`, q8_0 KV, no MTP
      unless set); `sampling("off")` vs `sampling("low")`; `load_settings` migrates old prompt and model dir.
- [ ] Existing tests pass; commit.

### Task 2: Engine host

**Files:** Create `windows/engine_host.py`; add client functions to `engine_core.py`; test `windows/test_host.py`
with a fake server `windows/tests_fake_server.py`.

- [ ] Host: exclusive `msvcrt` lock on `DATA/host.lock`; control `ThreadingHTTPServer` on 127.0.0.1 with
      bearer key (`GET /status`, `POST /restart`); `engine.json` written atomically on each state change;
      `llama-server` in a kill-on-close job object; low-RAM watchdog; client sweep every 2 s; exit after
      `QWEN_LOCAL_IDLE` seconds (default 10) without clients.
- [ ] `QWEN_LOCAL_TEST_SERVER` (JSON command list) replaces `llama-server` and skips model verification.
- [ ] Core client API: `host_state()`, `register(pid)`, `unregister(pid)`, `ensure_host()` (spawn
      `pythonw engine_host.py` detached, breakaway from job when allowed), `control(path, body=None)`,
      `connect(settings, on_status, cancel)` → `(port, key)` (restarts the host's engine when engine settings
      differ).
- [ ] Tests: start + ready; second host exits; restart with new context; host unloads after the last client.
- [ ] Commit.

### Task 3: App uses the host

**Files:** Modify `windows/engine.py` (`Engine` class), `windows/app.py` only if needed.

- [ ] `Engine.start(settings)` runs `connect` in a thread and emits `status`; keeps watching the host while
      the app runs and emits `failed` if it disappears. `Engine.stop()` unregisters. No job object here.
- [ ] Existing app tests pass; commit.

### Task 4: Agent loop and tools

**Files:** Create `windows/agent.py`; test `windows/test_agent.py` (fake OpenAI server streaming SSE).

- [ ] `stream_chat(port, key, body)` → background reader thread + queue; main thread consumes, so Ctrl+C
      (`KeyboardInterrupt`) works; `cancel()` shuts the socket.
- [ ] `run_command(folder, command, timeout)`: PowerShell, UTF-8 output, new process group, tree kill on
      timeout/interrupt, output capped to first 4,000 + last 12,000 characters, exit code appended.
- [ ] `Agent(folder, settings, port, key, ui)`: system prompt (+ AGENTS.md/CLAUDE.md), tools = project
      `SCHEMA` + `run_command`; `turn(text)` loop with approvals (`y`/`n`/`a`), 40-step limit, 4-repeat
      limit, interrupt keeps the message list valid, compaction at 80% of context; `clear()`, `compact()`.
- [ ] Tests: tool loop, decline, always, step limit, repeat limit, command timeout + capping, outside-path
      refusal, compaction trigger. Commit.

### Task 5: Terminal UI and install

**Files:** Create `windows/cli.py`; modify `windows/install.ps1`, `windows/requirements.txt`, `README.md`.

- [ ] `cli.py`: connect with a status spinner; `prompt_toolkit` input (Enter sends, Alt+Enter newline,
      history in `DATA/cli-history`); `rich` Live tail while streaming, Markdown when done; dim thinking;
      one line per tool; approval prompt with diff preview; slash commands; status line `tok/s · % context`.
- [ ] `install.ps1`: `rich`, `prompt_toolkit` via requirements; `%LOCALAPPDATA%\QwenLocal\bin\qwen-local.cmd`;
      add the folder to the user PATH.
- [ ] README section. Commit.

### Task 6: Verify on the PC

- [ ] All unit tests pass.
- [ ] Real model: temp project with a failing test; `qwen-local` fixes it and runs the test.
- [ ] App + CLI together share one `llama-server`; model unloads after both close.
- [ ] Push.
