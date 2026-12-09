#!/bin/bash
# Checks every requirement for Qwen Local and prints the exact fix for anything missing.
# Exit code 0 = ready to use. Never starts the model.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
fail=0
ok()  { echo "  OK    $1"; }
bad() { echo "  FAIL  $1"; echo "        fix: $2"; fail=1; }
echo "Qwen Local doctor"

[ "$(uname -m)" = arm64 ] && ok "Apple Silicon" || bad "not Apple Silicon ($(uname -m))" "this project only supports M-series Macs"
v=$(sw_vers -productVersion); [ "${v%%.*}" -ge 14 ] && ok "macOS $v" || bad "macOS $v is too old" "macOS 14 or newer is required"
ram=$(( $(sysctl -n hw.memsize) / 1024 / 1024 / 1024 ))
[ "$ram" -ge 16 ] && ok "${ram} GB RAM" || bad "${ram} GB RAM" "16 GB or more is required"
[ "$ROOT" = "$HOME/qwenlocal" ] && ok "repo at ~/qwenlocal" \
  || bad "repo is at $ROOT" "move it: mv \"$ROOT\" ~/qwenlocal  (the app and scripts expect this path)"
command -v brew >/dev/null && ok "Homebrew" || bad "Homebrew missing" "install from https://brew.sh"
command -v swift >/dev/null && ok "Swift $(swift --version 2>&1 | sed -n 's/.*Swift version \([0-9.]*\).*/\1/p' | head -1)" \
  || bad "Swift toolchain missing" "xcode-select --install"

if [ -x /opt/homebrew/bin/llama-server ]; then
  b=$(/opt/homebrew/bin/llama-server --version 2>&1 | sed -n 's/.*build \([0-9]*\).*/\1/p' | head -1)
  [ "${b:-0}" -ge 12977 ] && ok "llama-server build $b" || bad "llama-server build ${b:-?} is older than 12977 (no Qwen4 support)" "brew upgrade llama.cpp"
else
  bad "llama-server missing" "brew install llama.cpp"
fi

D="$ROOT/models/UD-IQ2_XS"
s1=$(stat -f %z "$D/Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00001-of-00002.gguf" 2>/dev/null || echo 0)
s2=$(stat -f %z "$D/Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00002-of-00002.gguf" 2>/dev/null || echo 0)
if [ "$s1" = 12954108000 ] && [ "$s2" = 11520258240 ] && ! ls "$D"/*.aria2 >/dev/null 2>&1; then
  ok "model files present (sizes match; run scripts/download-model.sh to verify checksums)"
else
  bad "model not downloaded / incomplete" "scripts/download-model.sh"
fi

[ -x "$HOME/Applications/Qwen Local.app/Contents/MacOS/QwenLocal" ] && ok "app installed in ~/Applications" \
  || bad "app not installed" "app/scripts/bundle.sh"

[ $fail = 0 ] && echo "READY: open -a \"\$HOME/Applications/Qwen Local.app\"" || echo "NOT READY: apply the fixes above, top to bottom"
exit $fail
