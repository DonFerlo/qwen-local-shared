#!/bin/bash
# Downloads the model (2 files, 24.5 GB total) into models/UD-IQ2_XS/ and verifies SHA-256 checksums.
# Safe to re-run: resumes a partial download, and exits immediately if the model is already complete.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$ROOT/models/UD-IQ2_XS"
F1="Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00001-of-00002.gguf"   # 12,954,108,000 bytes
F2="Qwen4-35B-A3B-abliterated-UD-IQ2_XS-00002-of-00002.gguf"   # 11,520,258,240 bytes
TOTAL=$((12954108000 + 11520258240))
cd "$DIR"

size() { [ -f "$1" ] && stat -f %z "$1" || echo 0; }
complete() { [ "$(size "$F1")" = 12954108000 ] && [ "$(size "$F2")" = 11520258240 ] && ! ls ./*.aria2 >/dev/null 2>&1; }

if complete && shasum -a 256 -s -c SHA256SUMS.txt; then
  echo "MODEL OK: already downloaded and verified in $DIR"; exit 0
fi

# Disk space: need the remaining bytes + 1 GB headroom.
have=$(( $(size "$F1") + $(size "$F2") ))
need=$(( TOTAL - have + 1024*1024*1024 ))
free=$(( $(df -k "$DIR" | awk 'NR==2 {print $4}') * 1024 ))
if [ "$free" -lt "$need" ]; then
  echo "ERROR: not enough disk space. Need $((need/1024/1024/1024)) GB free, have $((free/1024/1024/1024)) GB."; exit 1
fi

if ! command -v aria2c >/dev/null; then
  command -v brew >/dev/null || { echo "ERROR: Homebrew is required (https://brew.sh)"; exit 1; }
  brew install aria2
fi

touch "$ROOT/models/.metadata_never_index"   # keep Spotlight from indexing 24 GB of weights
echo "Downloading ~$(( (TOTAL-have)/1024/1024/1024 )) GB into $DIR (resumable; re-run this script if it stops)…"
aria2c -i urls.txt -d "$DIR" -c -x 8 -s 8 -k 4M -j 2 \
  --max-tries=0 --retry-wait=5 --file-allocation=none --auto-file-renaming=false \
  --summary-interval=30 --console-log-level=warn --download-result=hide

complete || { echo "ERROR: download incomplete (wrong file sizes). Re-run this script to resume."; exit 1; }
echo "Verifying checksums (takes ~1-2 minutes)…"
if shasum -a 256 -c SHA256SUMS.txt; then
  echo "MODEL OK: downloaded and verified in $DIR"
else
  echo "ERROR: checksum mismatch. Delete the file marked FAILED above and re-run this script."; exit 1
fi
