#!/bin/bash
# 停止 dev/local-up.sh 启动的进程（只按它记录的 pid 停止）。
set -uo pipefail
L="$(cd "$(dirname "$0")/.." && pwd)/.local"
for f in "$L"/run/*.pid; do
  [ -f "$f" ] || continue
  pid="$(cat "$f")"
  if kill "$pid" 2>/dev/null; then echo "已停止 $(basename "$f" .pid) (pid $pid)"; fi
  rm -f "$f"
done
