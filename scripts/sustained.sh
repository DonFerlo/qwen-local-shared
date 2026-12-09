#!/bin/bash
# Starts the guarded engine with the given extra args, runs 3 answers + a file read, reports speed/SSD reads/memory.
pi() { vm_stat | awk '/Pageins/ {gsub("\\.","",$2); print $2}'; }
nohup "$HOME/qwenlocal/scripts/safe-serve.sh" "$@" > /dev/null 2>&1 &
until curl -s http://127.0.0.1:8799/health | grep -q ok || ! pgrep -f safe-serve.sh >/dev/null; do sleep 1; done
for i in 1 2 3 4; do
  a=$(pi)
  if [ $i = 4 ]; then
    PROMPT="$(head -c 5000 "$HOME/qwenlocal/app/Sources/QwenLocal/ProjectTools.swift")"; MAXT=60
  else PROMPT="Write about 200 words on topic $i of: why the sky is blue / how vaccines work / the history of chess."; MAXT=220; fi
  python3 -I - "$PROMPT" $MAXT $i <<'PY'
import json, sys, urllib.request
p, maxt, i = sys.argv[1], int(sys.argv[2]), sys.argv[3]
if i == "4": p = f"<file>\n{p}\n</file>\n\nIn one sentence, what does this file do?"
b = {"messages": [{"role": "user", "content": p}], "max_tokens": maxt, "temperature": 0.7, "top_p": 0.8, "top_k": 20,
     "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"}}
try:
    d = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8799/v1/chat/completions",
        json.dumps(b).encode(), {"Content-Type": "application/json"}), timeout=900))
    t = d["timings"]
    if i == "4": print(f"file read: {t['prompt_n']} tok at {t['prompt_per_second']:.1f} tok/s", end="")
    else: print(f"answer {i}: {t['predicted_per_second']:.1f} tok/s", end="")
except Exception as e:
    print(f"run {i} failed: {e}", end="")
PY
  b=$(pi); echo "  | SSD re-reads $(( (b-a)*16/1024 )) MB | memory available $(sysctl -n kern.memorystatus_level)%"
done
pkill -f safe-serve.sh; sleep 2
grep WATCHDOG "$HOME/qwenlocal/bench/serve.log" || true
