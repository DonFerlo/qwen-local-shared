# Setup instructions for AI agents

On Windows, run `powershell -ExecutionPolicy Bypass -File .\windows\install.ps1` from this checkout.
Wait for both model hashes and the installer's READY message. Open **Qwen Local** from Start.
Windows uses the 4-bit `UD-IQ4_XS` quant (needs 32 GB RAM) and the CUDA build of llama.cpp on NVIDIA cards;
rule 6 below is about the Mac.
The steps below apply to macOS.

You are setting up **Qwen Local** on the user's Mac: a native macOS chat app that runs the
abliterated Qwen4-35B-A3B model fully offline. Follow the steps **in order**. Do not skip the
checks. Do not improvise different flags, models or paths; everything below was tuned and
benchmarked on an M2 with 16 GB RAM.

## Hard rules (read first)

1. **The repo must live at `~/qwenlocal`.** The app's default model path and all scripts assume it.
2. **Never start `llama-server` or the app on a partial model.** Only proceed after
   `scripts/download-model.sh` prints `MODEL OK`. A half-downloaded model + this app froze a Mac once.
3. **Gate every run on the build's exit code.** If `app/scripts/bundle.sh` fails, stop and fix the
   error. Never launch an older binary "to test". Do not use `grep` on build output as a gate.
4. **Do not launch the app in a loop or from scripts for testing.** On launch it *freezes (SIGSTOP)
   every other app* on the Mac until it quits. Launch it once, at the end, for the user.
5. **Do not add `-ot` / `--override-tensor` flags** to the engine: they disable `--fit` and push the
   whole model onto the GPU, which exhausts memory.
6. **Do not change the model.** It must be the `SC117` `UD-IQ2_XS` build (the only one that fits 16 GB
   at usable speed). Other quants/uploads were tested and were 2× slower or ran out of memory.

## Step 1: Clone to the right place

```bash
git clone https://github.com/DonFerlo/qwen-local.git ~/qwenlocal
cd ~/qwenlocal
```

If the repo is already somewhere else, move it: `mv <path> ~/qwenlocal`.

## Step 2: Install dependencies

```bash
xcode-select -p >/dev/null 2>&1 || xcode-select --install   # Swift toolchain (user must click Install)
brew install llama.cpp aria2
```

Requirements: Apple Silicon, macOS 14+, **16 GB RAM or more**, **~26 GB free disk**.
`llama-server` must be **build 12977 or newer** (`llama-server --version`); older builds don't know
the `qwen4` architecture. If it's older: `brew upgrade llama.cpp`.

## Step 3: Download the model (the long step)

```bash
~/qwenlocal/scripts/download-model.sh
```

- Downloads 2 files (24.5 GB total) from Hugging Face (`SC117/Qwen4-35B-A3B-abliterated-UD-GGUF`,
  folder `UD-IQ2_XS`) into `~/qwenlocal/models/UD-IQ2_XS/`, then verifies SHA-256 checksums.
- Takes 1–2+ hours depending on the connection. Run it **in the background** and check back; do not
  sit in a foreground loop. Tell the user roughly how long it will take.
- **Success = the last line is `MODEL OK: …`.** Anything else = not done.
- If it stops or errors (network drop), **just run the same command again**: it resumes.
- If it reports a checksum mismatch, delete only the file marked `FAILED` and re-run.
- No Hugging Face login/token is needed.

## Step 4: Build and install the app

```bash
~/qwenlocal/app/scripts/bundle.sh && echo BUILD_OK
```

Proceed only if you see `BUILD_OK` (exit code 0). It installs `~/Applications/Qwen Local.app`.
Build time ~1–3 minutes.

## Step 5: Verify everything

```bash
~/qwenlocal/scripts/doctor.sh
```

Must end with `READY`. If not, apply the printed `fix:` commands top to bottom, then re-run.

## Step 6: Hand over to the user

Tell the user to open **Qwen Local** from `~/Applications` (or run
`open -a "$HOME/Applications/Qwen Local.app"` once for them) and explain:

- On launch, it **pauses (does not quit) all other apps** to give the model all memory, then loads
  the model (~45 s the first time, status in the bottom-left). Clicking a paused app in the Dock
  resumes it. Quitting Qwen Local resumes everything and shuts the model down.
- Expected speed: **~6–14 tokens/s** answering, ~19 tokens/s reading files.
- **+** button: attach files, or connect a folder so the model can read/search/edit files in it
  (writes ask for approval).
- Effort menu: Instant / Think a little / Think / Think hard.
- Settings (⌘,): system prompt, focus mode (pause apps while open / while generating / off),
  apps never to pause, model/engine options.

## Troubleshooting

| Symptom | Fix |
|---|---|
| App says "Model file not found" / "incomplete" | Run `scripts/download-model.sh` until `MODEL OK` |
| "unknown model architecture: qwen4" in `~/Library/Application Support/QwenLocal/server.log` | `brew upgrade llama.cpp`, restart the app |
| "llama-server not found" | `brew install llama.cpp` (app expects `/opt/homebrew/bin/llama-server`) |
| Very slow (<3 tok/s) | Make sure focus mode is "The whole time Qwen Local is open" (Settings → Focus) and restart the model (Model menu → Restart Model) |
| Engine stopped because memory ran out | Something else is using lots of RAM; quit it and Restart Model |
| Other apps still paused after a crash | They auto-resume (watchdog). Manual: `kill -CONT $(cat ~/Library/Application\ Support/QwenLocal/paused.pids)` |

## Repo layout

- `app/`: SwiftUI app (Swift Package). `app/scripts/bundle.sh` builds + installs it.
  - `ServerManager.swift`: launches `llama-server` with the tuned flags (see README).
  - `FocusManager.swift`: pauses/resumes other apps (SIGSTOP/SIGCONT) + crash watchdog.
  - `MemorySqueeze.swift`: pushes paused apps' memory out of RAM before the model loads.
  - `ChatEngine.swift` / `ProjectTools.swift`: chat + folder tools (list/read/search/write/edit).
- `models/UD-IQ2_XS/urls.txt` + `SHA256SUMS.txt`: what the download script fetches/verifies.
- `scripts/download-model.sh`, `scripts/doctor.sh`: setup.
- `scripts/safe-serve.sh`, `safe-bench.sh`, `sustained.sh`, `focus-run.sh`, `focus-bench.sh`: optional
  benchmarking tools, each with a memory watchdog. Only use them if the user asks to re-tune.
