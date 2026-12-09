#!/bin/bash
# Runs safe-bench.sh with other apps frozen (like focus mode), and always thaws them afterwards.
PIDS=$(perl -e 'alarm 10; exec @ARGV' "$HOME/qwenlocal/app/.build/release/QwenLocal" --focus-pids)
[ -z "$PIDS" ] && { echo "no apps to freeze"; exit 1; }
STATE="$HOME/Library/Application Support/QwenLocal/paused.pids"
mkdir -p "$(dirname "$STATE")"; printf "%s\n" $PIDS > "$STATE"
thaw() { for p in $PIDS; do kill -CONT $p 2>/dev/null; done; rm -f "$STATE"; echo "apps resumed"; }
trap thaw EXIT INT TERM
# Failsafe: thaw after 15 minutes no matter what happens to this script.
nohup bash -c "sleep 900; for p in $PIDS; do kill -CONT \$p 2>/dev/null; done" >/dev/null 2>&1 &
for p in $PIDS; do kill -STOP $p 2>/dev/null; done
echo "froze $(echo $PIDS | wc -w | tr -d ' ') processes"
"$HOME/qwenlocal/scripts/safe-bench.sh" "$@"
