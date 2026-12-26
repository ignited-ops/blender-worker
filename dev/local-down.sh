#!/bin/bash
# 停止 dev/local-up.sh 启动的进程。每个进程启动时都单独放在一个进程组里，这里按组停止，
# 并等它们真正退出后才返回（这样紧接着重新启动不会撞上还没释放的端口）。
set -uo pipefail
L="$(cd "$(dirname "$0")/.." && pwd)/.local"
groups=()
for f in "$L"/run/*.pid; do
  [ -f "$f" ] || continue
  pid="$(cat "$f")"
  if kill -TERM -- "-$pid" 2>/dev/null; then
    echo "已停止 $(basename "$f" .pid) (进程组 $pid)"
    groups+=("$pid")
  fi
  rm -f "$f"
done
for _ in $(seq 1 50); do
  alive=0
  for pid in ${groups[@]+"${groups[@]}"}; do
    kill -0 -- "-$pid" 2>/dev/null && alive=1
  done
  [ "$alive" = 0 ] && exit 0
  sleep 0.2
done
for pid in ${groups[@]+"${groups[@]}"}; do
  kill -KILL -- "-$pid" 2>/dev/null && echo "进程组 $pid 没有按时退出，已强制结束"
done
exit 0
