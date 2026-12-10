# Qwen Local CLI (`qwen-local`) — design

Date: 2026-12-10. Status: approved by the user in conversation.

## Goal

A terminal coding assistant for the Windows gaming PC, in the spirit of Claude Code, that runs the same
local Qwen4-35B-A3B model as the Qwen Local desktop app. The user types `qwen-local` in any terminal on the
PC (including VS Code's) and works with the model on the files in that folder.

Written from scratch inside this repo. It does not use any code from PC Code (DonFerlo/pc-code) or other
earlier CLIs. It reuses Qwen Local's own Windows modules: the model and engine settings in `engine.py` and the
file tools in `project.py`.

## Decisions taken with the user

- Runs on the gaming PC only. No Mac client, no network access to the engine.
- Can read, search, write and edit files and run PowerShell commands. Every write, edit and command asks
  first: `y` yes, `n` no, `a` always for the rest of this session.
- One engine is shared by the app and the CLI. Whichever starts first loads the model; the other connects.
  Requests from both queue on the single slot.

## Components

### 1. Engine host — `windows/engine_host.py` (new)

A small background Python process (`pythonw`, no window) that owns `llama-server`.

- **Single instance:** holds an exclusive lock on `%LOCALAPPDATA%\QwenLocal\host.lock`. A second copy exits.
- **Starts the model:** reads `settings.json` merged over `DEFAULTS`, verifies the model (`verified_model`),
  and starts `llama-server` with the arguments the app uses today. The argument list moves out of
  `Engine._serve` into a shared function `server_args(settings, port)`. `llama-server` is put in a job
  object, so it dies if the host dies.
- **Publishes its state** in `%LOCALAPPDATA%\QwenLocal\engine.json`, written atomically:
  `{host_pid, control_port, port, key, state: "loading"|"ready"|"failed", message, settings}`.
  The API key never leaves the PC: both servers listen on 127.0.0.1 only.
- **Control endpoint:** a tiny HTTP server on 127.0.0.1 (`control_port`), protected by the same key:
  - `GET /status` returns the state above.
  - `POST /restart` with new engine settings restarts `llama-server` with them (used by the app's Settings).
- **Clients:** each client creates `%LOCALAPPDATA%\QwenLocal\clients\<pid>`. Every 2 s the host deletes
  entries whose process has exited. When none are left for 10 s, the host stops `llama-server`, deletes
  `engine.json` and exits. This frees the 20 GB of RAM as soon as the last window closes.
- **Memory watchdog:** the low-RAM check from `Engine._serve` moves here unchanged
  (stop when available RAM < 512 MB for 5 s, state `failed` with the same message).

### 2. Engine client — `windows/engine.py` (changed)

`Engine` keeps its public interface (`start(settings)`, `stop()`, `status` signal, `port`, `key`,
`healthy()`), so `app.py` and `Stream` barely change.

- `start(settings)`: register this process in `clients\`, start the host if `engine.json` is missing or its
  host is dead (`pythonw engine_host.py`, detached, not in the app's job), then poll `/status` every 0.5 s and
  emit `status` changes. If the running host uses different engine settings (context, threads, MTP, reserve,
  extra, directory), call `POST /restart`.
- `stop()`: remove this process's client entry. The host decides when to unload.
- `Stream` is unchanged: it talks to `llama-server` on `port` with `key`.

A new Qt-free module, `engine_core.py`, holds what the host and the CLI need without Qt: `DEFAULTS`,
`OLD_PROMPTS`, `OLD_MODEL_DIRS`, `DATA`, `server_args`, `verified_model`, the client connect/register logic,
the sampling settings and `COMPACT_PROMPT`. `engine.py` imports and re-exports these names, so `app.py` and
the tests keep importing from `engine`. The `Engine` QObject wraps the client logic for the app.

### 3. CLI — `windows/cli.py` (new) and `windows/agent.py` (new)

- `agent.py`: the tool loop, with no terminal code, so it can be tested with a fake server.
  - Builds requests: coding system prompt + conversation + tool schema; streams from `llama-server`.
  - Runs tool calls, asking an `approve(call)` callback before `write_file`, `edit_file` and `run_command`.
  - Stops after 40 tool steps in one turn, or after the same call 4 times in a row, and says so.
  - Compacts the conversation with the app's `COMPACT_PROMPT` when the last measured prompt exceeds 80% of
    the context.
- `cli.py`: the terminal interface.
  - Start: `qwen-local` in a folder. Prints the folder, the model status while loading, then `>`.
  - Input with `prompt_toolkit` (history, multi-line paste; Enter sends, Alt+Enter new line).
  - Output with `rich`: answers render as Markdown when complete and stream as plain text before that.
    Thinking streams dimmed. Each tool call is one line, e.g. `● read windows/app.py (120 lines)`.
  - Approval prompt shows the command, or a short diff for edits and writes, then `[y]es / [n]o / [a]lways`.
  - Ctrl+C during an answer stops it (closes the stream); Ctrl+C at the prompt twice, or `/exit`, quits.
  - Commands: `/help`, `/clear` (new conversation), `/compact`, `/think off|low|high|xhigh`, `/exit`.
  - The status line after each answer shows tokens per second and context use, e.g. `33 tok/s · 12% of 64K`.
  - Thinking defaults to `low`, the app's default.
- System prompt: says it is a local coding assistant on Windows in PowerShell, names the working folder,
  asks it to read before editing, keep changes minimal, run the project's tests after changes when they
  exist, and not to commit unless asked. Appends `AGENTS.md`, else `CLAUDE.md`, from the folder if present
  (first 20,000 characters).

### 4. Tools

- File tools: `list_directory`, `read_file`, `search_files`, `write_file`, `edit_file` from `project.py`,
  rooted at the working folder (paths outside it are refused, as in the app).
- `run_command` (new, in `agent.py`): runs one PowerShell command in the working folder with
  `powershell -NoProfile -NonInteractive -Command`, a 120 s default timeout (max 600 s, set by the model),
  stdout and stderr combined, output capped to the first 4,000 and last 12,000 characters, exit code
  reported. The process tree is killed on timeout or Ctrl+C.

### 5. Install

`install.ps1` creates `%LOCALAPPDATA%\QwenLocal\bin\qwen-local.cmd`, which runs
`windows\.venv\Scripts\python.exe windows\cli.py %*`, and adds that folder to the user's PATH if missing.
New terminals (including VS Code after a restart) then find `qwen-local`. `requirements.txt` gains `rich`
and `prompt_toolkit`.

## Error handling

- Engine fails to load: the CLI prints the host's message and the path of `server.log`, then exits 1.
- Engine stops mid-answer (crash, restart from the app's Settings): the answer ends with an error line; the
  next message reconnects, starting the host again if needed.
- Tool errors are returned to the model as the tool result (`Error: ...`), as in the app.
- A denied approval is returned to the model as `The user declined this action.`

## Out of scope (v1)

Mac support, remote access, web search tools, images, saving and resuming CLI sessions, sub-agents, git
integration beyond what `run_command` can do.

## Testing (all on the PC)

- Unit tests with a fake OpenAI-compatible server: tool loop, approvals (`y`/`n`/`a`), step and repeat
  limits, compaction trigger, `run_command` timeout and output capping, path refusal.
- Host tests with a fake `llama-server` executable: single instance, client registration, unload after the
  last client exits, `POST /restart`.
- Existing app tests (`test_desktop`, `test_web`, `test_compact`) still pass.
- Real-model end-to-end: in a temporary folder with a small Python project and a failing test, ask
  `qwen-local` to fix the bug; it must edit the file and run the test, which then passes.
- Shared engine: open the app and the CLI together, confirm one `llama-server` process, both answer, and
  the model unloads within about 15 s after both are closed.
