#!/bin/bash
# Guarded benchmark for llama-server on a 16 GB Mac.
# A watchdog kills the engine the moment available memory drops too low, so a bad configuration can't freeze the Mac.
# Usage: MODEL=/path/to/model.gguf safe-bench.sh <label> [llama-server args...]
set -u
LABEL="$1"; shift
MODEL="${MODEL:-$HOME/qwenlocal/models/UD-IQ2_XS/Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00001-of-00002.gguf}"
PORT=8799
OUT="$HOME/qwenlocal/bench"; mkdir -p "$OUT"
LOG="$OUT/$LABEL.log"
MIN_LEVEL=${MIN_LEVEL:-12}   # kern.memorystatus_level = % of memory available; kill below this

if ls "$(dirname "$MODEL")"/*.aria2 >/dev/null 2>&1; then echo "download not finished in $(dirname "$MODEL")"; exit 1; fi

llama-server -m "$MODEL" --host 127.0.0.1 --port $PORT --parallel 1 -fa on -ctk q8_0 -ctv q8_0 --jinja \
  --lazy-mode on --no-ui "$@" > "$LOG" 2>&1 &
PID=$!

echo 100 > "$OUT/$LABEL.mem"
(
  minlvl=100
  while kill -0 $PID 2>/dev/null; do
    lvl=$(sysctl -n kern.memorystatus_level)
    [ "$lvl" -lt "$minlvl" ] && minlvl=$lvl && echo "$minlvl" > "$OUT/$LABEL.mem"
    if [ "$lvl" -lt "$MIN_LEVEL" ]; then
      echo "WATCHDOG: memory available fell to ${lvl}% - killed engine" | tee -a "$LOG"
      kill -9 $PID; break
    fi
    sleep 0.3
  done
) &
WPID=$!

ready=0
for i in $(seq 1 600); do
  kill -0 $PID 2>/dev/null || break
  if curl -s http://127.0.0.1:$PORT/health | grep -q ok; then ready=1; break; fi
  sleep 0.5
done
if [ $ready = 1 ]; then
  echo "[$LABEL] loaded after ~$((i/2))s"
  python3 -I - "$PORT" <<'PY'
import json, sys, urllib.request
port = sys.argv[1]
def run(content, max_tokens):
    body = {"messages": [{"role": "user", "content": content}], "max_tokens": max_tokens, "temperature": 0.7,
            "top_p": 0.8, "top_k": 20, "cache_prompt": False,
            "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"}}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        d = json.load(urllib.request.urlopen(req, timeout=900))
    except Exception as e:
        print("  request failed:", e); return
    t = d["timings"]
    return t, d["choices"][0]["message"]["content"]
r = run("Write a 150-word story about a lighthouse keeper.", 250)
if r: print(f"  answer: {r[0]['predicted_per_second']:.1f} tok/s ({r[0]['predicted_n']} tok)  > {r[1][:90]!r}")
r = run("Explain how a hash map works, in about 200 words.", 250)
if r: print(f"  answer: {r[0]['predicted_per_second']:.1f} tok/s ({r[0]['predicted_n']} tok)")
import os; src = open(os.path.expanduser("~/qwenlocal/app/Sources/QwenLocal/ProjectTools.swift")).read()[:5000]
r = run(f"<file>\n{src}\n</file>\n\nIn one sentence, what does this file do?", 60)
if r: print(f"  read file: {r[0]['prompt_n']} tok at {r[0]['prompt_per_second']:.1f} tok/s  > {r[1][:110]!r}")
PY
else
  echo "[$LABEL] engine did not become ready"; tail -3 "$LOG"
fi
kill $PID 2>/dev/null; sleep 1; kill -9 $PID 2>/dev/null
kill $WPID 2>/dev/null; wait $WPID 2>/dev/null
echo "  lowest memory available: $(cat "$OUT/$LABEL.mem")%"
grep -E "MTL0 \(Apple M2\): [0-9]+ layers \(" "$LOG" | tail -1 | sed 's/^.*MTL0/  GPU:/'
