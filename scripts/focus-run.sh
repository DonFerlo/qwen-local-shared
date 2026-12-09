#!/bin/bash
# Freeze other apps (focus mode), squeeze their memory out of RAM, run a command, always thaw afterwards.
BIN="$HOME/qwenlocal/app/.build/release/QwenLocal"
PIDS=$(perl -e 'alarm 10; exec @ARGV' "$BIN" --focus-pids)
STATE="$HOME/Library/Application Support/QwenLocal/paused.pids"
mkdir -p "$(dirname "$STATE")"; printf "%s\n" $PIDS > "$STATE"
thaw() { for p in $PIDS; do kill -CONT $p 2>/dev/null; done; rm -f "$STATE"; echo "apps resumed"; }
trap thaw EXIT INT TERM
nohup bash -c "sleep 900; for p in $PIDS; do kill -CONT \$p 2>/dev/null; done" >/dev/null 2>&1 &
for p in $PIDS; do kill -STOP $p 2>/dev/null; done
echo "froze $(echo $PIDS | wc -w | tr -d ' ') processes"
perl -e 'alarm 120; exec @ARGV' "$BIN" --squeeze 14
"$@"
