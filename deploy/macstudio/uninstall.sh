#!/bin/bash
# 停止并移除 Mac Studio 上的常驻服务。不删除 Flamenco、配置和渲染结果。
set -euo pipefail
LABEL_PREFIX="${LABEL_PREFIX_OVERRIDE:-com.ignited.render}"
for name in manager worker agent keepawake cleanup; do
  label="$LABEL_PREFIX.$name"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/$label.plist"
  echo "已移除 $label"
done
echo "完成。Flamenco 程序、配置和渲染结果都还在，需要时请手动删除。"
