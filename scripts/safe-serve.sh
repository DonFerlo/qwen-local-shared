#!/bin/bash
# Runs llama-server (same flags as the app) on port 8799 with the memory watchdog, until killed.
MODEL="${MODEL:-$HOME/qwenlocal/models/UD-IQ2_XS/Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00001-of-00002.gguf}"
LOG="$HOME/qwenlocal/bench/serve.log"; mkdir -p "$(dirname "$LOG")"
llama-server -m "$MODEL" --host 127.0.0.1 --port 8799 -c 16384 -t 4 --parallel 1 -fa on -ctk q8_0 -ctv q8_0 \
  --jinja --fit on --fit-target ${FIT_TARGET:-5120} --lazy-mode on --no-ui "$@" > "$LOG" 2>&1 &
PID=$!
trap 'kill $PID 2>/dev/null; sleep 1; kill -9 $PID 2>/dev/null; exit' TERM INT
while kill -0 $PID 2>/dev/null; do
  lvl=$(sysctl -n kern.memorystatus_level)
  if [ "$lvl" -lt 12 ]; then echo "WATCHDOG: memory ${lvl}% - killed engine" | tee -a "$LOG"; kill -9 $PID; fi
  sleep 0.3
done
