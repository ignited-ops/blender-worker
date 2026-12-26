#!/bin/bash
# 停掉并移除这台 blender worker 上的常驻服务。
# 只动服务本身：Flamenco、配置、任务记录和渲染结果都留着，需要时请手动删除。
#
# 用法：bash uninstall.sh
#   安装时改过服务名前缀的话，带上同样的 BW_LABEL_PREFIX。
set -euo pipefail

[ "$(uname -s)" = "Darwin" ] || { echo "这个脚本只支持 macOS。" >&2; exit 1; }
BW_HOME="${BW_HOME:-$HOME/blender-worker}"
if [ -z "${BW_LABEL_PREFIX:-}" ] && [ -f "$BW_HOME/daemon.env" ]; then
  BW_LABEL_PREFIX="$(sed -n 's/^BW_LABEL_PREFIX=//p' "$BW_HOME/daemon.env" | head -1)"
fi
BW_LABEL_PREFIX="${BW_LABEL_PREFIX:-com.ignited.blender-worker}"
AGENTS_DIR="${BW_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
uid="$(id -u)"

removed=0
# 后一组是早先版本用的服务名，一并清掉
for label in "$BW_LABEL_PREFIX".{manager,worker,daemon,keepawake} com.ignited.render.{manager,worker,agent,keepawake,cleanup}; do
  loaded=0
  launchctl print "gui/$uid/$label" >/dev/null 2>&1 && loaded=1
  [ "$loaded" = 1 ] || [ -f "$AGENTS_DIR/$label.plist" ] || continue
  [ "$loaded" = 0 ] || launchctl bootout "gui/$uid/$label" 2>/dev/null || true
  rm -f "$AGENTS_DIR/$label.plist"
  echo "已移除 $label"
  removed=$((removed + 1))
done
[ "$removed" -gt 0 ] || echo "没有找到已注册的服务。"

cat <<DONE

常驻服务已经移除。下面这些没有动，确认不再需要时自己删除：
  $BW_HOME                      daemon、配置（里面有口令）和 Flamenco
  /Users/Shared/flamenco        工程文件和渲染结果（安装时改过 BW_STORAGE_DIR 的话在那里）
  ~/Library/Logs/blender-worker 日志
看板上这台 blender worker 会显示为离线，过一段时间（默认 24 小时）自动消失，不用另外处理。
DONE
