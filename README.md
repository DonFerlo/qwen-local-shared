# Qwen Local

A local desktop chat app for macOS and Windows that runs **Qwen4-35B-A3B (abliterated)**
fully offline. The SwiftUI version is tuned for Apple Silicon Macs with **16 GB RAM**.
The Windows port uses Qt and llama.cpp's CUDA build on NVIDIA graphics cards (Vulkan on others).

- ChatGPT/Claude-style chat with streaming, Markdown, code blocks, chat history
- **+** menu: attach files (text, code, PDF, Word, RTF, HTML; images on Windows) or **connect a folder** so the model can
  list, read, search, write and edit files in it (writes ask for approval)
- Thinking levels: Instant / Think a little / Think / Think hard
- **macOS focus mode:** while the app is open, every other app is *paused, not quit* (e.g. Netflix in Brave
  just freezes), and their memory is pushed out of RAM so the model gets everything. Quitting the app
  resumes them and shuts the model down; a watchdog does the same if the app crashes.

> **Setting this up with an AI agent?** Point it at [`AGENTS.md`](AGENTS.md): it has exact,
> step-by-step instructions.

## Quick start

### Windows

The Windows desktop port uses the same SC117 model and the same four thinking levels.
It includes streaming chat, Markdown, local history, attachments, and connected-folder tools with
write approvals. llama.cpp shares the model between the graphics card and RAM. Windows uses the 4-bit
`UD-IQ4_XS` quant of the same model: on an RTX 4060 PC with 32 GB RAM it answered more checkable tasks
correctly than `UD-IQ2_XS` (78/79 against 72/79), with half the tokens. It writes code at about 42
tokens per second and prose at about 29: MTP speculative decoding drafts two tokens at a time, which
speeds up code and file edits by 30-40% and costs prose about 10%. The larger `UD-Q4_K_XL` quant does not
fit next to Windows in 32 GB RAM and an 8 GB card (it ran 25% slower and read prompts 9x slower).

**Images.** Attach a PNG, JPG, WebP, BMP or GIF with **+**, drag it in, or paste a screenshot with
Ctrl+V; in the terminal, mention it with `@shot.png` or paste it with Alt+V. Images are scaled to at
most 1280 px. The vision encoder runs on the CPU and reads a screenshot in about 20 seconds; on the
graphics card it would halve the writing speed.
Focus mode is opt-in. Select the desktop apps to pause in Settings → Focus.

Qwen searches the web on its own when a question needs current information, such as news,
releases, prices or the weather, and answers with source links. Questions it can answer by
itself never leave the PC. Links you paste are read before it answers; it reads public HTML
and text pages. Search queries go to Exa. Turn this off in Settings → General for fully
offline chat.

**Browser.** To test or use a website, Qwen drives a hidden Brave with a fresh, empty profile (none
of your logins, cookies or history), including apps on this PC such as `localhost:3000`. It opens
pages, clicks, types, picks options and goes back, and reads what DevTools shows: console errors,
every network request with its headers and body, cookies and storage, load timings, security headers,
and the result of JavaScript it runs in the page. Ask "what is this site about?" and then "test it".
Settings → General (or `/tor on` in the terminal) sends this browser through Tor, which hides your IP
but is slower; the Tor Expert Bundle is downloaded from torproject.org on first use. Web search and
page reading do not go through Tor. The browser closes after 10 idle minutes.

The model gets a 96K-token context by default. 128K is available in Settings → Model, but on an 8 GB
graphics card with MTP on it no longer fits on the card and is about 30% slower. The meter next to the
thinking level shows how much is used. When a conversation nears the limit, Qwen summarizes the
earlier messages and continues from the summary; earlier messages stay visible. Type `/compact`
or click the meter to compact sooner, and turn automatic compaction off in Settings → General.

On 64-bit Windows with Python 3.13, 32 GB RAM and about 35 GB of free space, open PowerShell in the
checkout containing this Windows port and run:

~~~powershell
powershell -ExecutionPolicy Bypass -File .\windows\install.ps1
~~~

The installer resumes interrupted downloads, verifies the repo's SHA-256 checksums, and creates
**Qwen Local** shortcuts on the desktop and in Start. Open either shortcut and wait for the
green ready indicator. Chats and the engine log are in %LOCALAPPDATA%\QwenLocal.
Press Ctrl+N for a new chat, Ctrl+, for settings, and Shift+Enter for a new line.

#### qwen-local in the terminal

The installer also adds a `qwen-local` command. Open a new terminal on the PC (in VS Code too, after
restarting it), go to a project folder and type `qwen-local`. It works on the files in that folder with the
same model as the app: it reads and searches files, edits them, runs PowerShell commands such as your tests,
keeps a checklist for longer tasks, and searches the web and uses the browser above. If the folder has an `AGENTS.md` or `CLAUDE.md`, it follows it.

**Permissions.** Shift+Tab cycles the mode shown under the input: asking before every edit and command,
accepting edits automatically, plan mode, and bypassing all questions. In plan mode it only reads; it then
shows a plan and asks whether to carry it out. When it asks to run a command, you can allow that kind of
command for the project from then on; `/permissions` lists and removes those rules.

**Scoring.** `windows/evals/run_agent_eval.py` scores the agent on 24 coding tasks with hidden tests, using
the real model (`AGENT_DIR=<folder with another agent.py>` compares versions). A Claude Code-style rewrite
(grep/glob tools, read-before-edit, skills, longer instructions) passed the same tasks but took 60% longer,
so the simpler agent stays.

**Commands.** `/effort off|low|high|max` sets how much it thinks, `/plan` toggles plan mode, `/tor on|off`
switches the browser's Tor route, `/init` writes
an `AGENTS.md`, `/resume` reopens an earlier session (`qwen-local -c` continues the last one), `/model`,
`/stats`, `/todos`, `/clear`, `/compact` and `/exit`. Type `@` to attach a file or image, Alt+V to paste a screenshot, and `!` to run a command
yourself. `qwen-local -p "question"` answers once and exits.

Enter sends, Alt+Enter adds a line, and Esc or Ctrl+C stops an answer or a running command. To steer it while it works,
just type and press Enter: the message joins the task in progress instead of waiting for it to
finish. If the model is writing, it pauses at once and reads it; a running command or page load finishes
first. The app and
`qwen-local` share one copy of the model, so both can be open at once; the model unloads about 10 seconds
after the last one closes.

### macOS

```bash
git clone https://github.com/DonFerlo/qwen-local.git ~/qwenlocal          # must be this path
brew install llama.cpp aria2                    # llama.cpp build 12977+ (Qwen4 support)
~/qwenlocal/scripts/download-model.sh           # 24.5 GB, resumable, verifies checksums
~/qwenlocal/app/scripts/bundle.sh               # builds + installs ~/Applications/Qwen Local.app
~/qwenlocal/scripts/doctor.sh                   # must say READY
open -a "$HOME/Applications/Qwen Local.app"
```

Requirements: Apple Silicon, macOS 14+, 16 GB RAM, ~26 GB free disk, Xcode Command Line Tools.

## The model

[`SC117/Qwen4-35B-A3B-abliterated-UD-GGUF`](https://huggingface.co/SC117/Qwen4-35B-A3B-abliterated-UD-GGUF),
quant `UD-IQ2_XS` (2 split files). It's a mixture-of-experts model: 35B parameters total, ~3B used
per token, so it computes like a small model but all experts must stay reachable in memory.
Weights are **not** in this repo; `scripts/download-model.sh` fetches them.

## Tuning (what was tested on an M2 / 16 GB)

The app runs `llama-server` with:

```
-c 16384 -t 4 --parallel 1 -fa on -ctk q8_0 -ctv q8_0 --jinja
--fit on --fit-target 5120 --lazy-mode on --no-ui
```

| Setting | Result |
|---|---|
| **Chosen config + focus mode + memory squeeze** | **~6–14 tok/s answers, ~19 tok/s file reading**, memory stays ≥23% free |
| Other uploads / quants of the same model | 3–6 tok/s |
| `--fit-target` 3072 / 4096 | memory drops to ≤13% free, near-freeze |
| MTP speculative decoding | ~2× slower |
| `-t 6` | slower than `-t 4` |
| `-ub 1024/2048` | faster file reading, slower answers |
| `--mlock` | fails (macOS wired-memory limit) |
| `-ot …=CPU` overrides | disables `--fit`, everything lands on GPU, out of memory |

Why focus mode matters: the model is memory-mapped from disk, so under memory pressure macOS evicts
*the model* first and re-reads it from SSD on every token. Pausing other apps, then briefly
allocating memory to force their pages into compression/swap ("squeeze"), keeps the model in RAM.

## Repo layout

```
app/                     SwiftUI app (Swift Package); app/scripts/bundle.sh builds + installs it
models/UD-IQ2_XS/        urls.txt + SHA256SUMS.txt (weights are downloaded here)
scripts/download-model.sh  download + verify the model
scripts/doctor.sh          check all requirements
scripts/safe-*.sh, sustained.sh, focus-*.sh   optional benchmark tools with memory watchdogs
```

App data lives in `~/Library/Application Support/QwenLocal/` (chats, engine log).
