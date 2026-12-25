#!/bin/bash
# 清理超过保留期的渲染结果。默认只预览，加 --delete 才真正删除。
#
# 用法：cleanup-renders.sh [--dir 目录] [--days 天数] [--delete]
#   --dir     渲染结果目录，默认 /Users/Shared/flamenco/renders
#   --days    保留天数，默认 30。按文件的最后修改时间计算
#   --delete  真正删除。不加时只列出会被删除的内容
set -euo pipefail

DIR="/Users/Shared/flamenco/renders"; DAYS=30; DELETE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dir)    DIR="$2"; shift 2 ;;
    --days)   DAYS="$2"; shift 2 ;;
    --delete) DELETE=1; shift ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

case "$DAYS" in ''|*[!0-9]*) echo "错误: --days 必须是正整数" >&2; exit 2 ;; esac
[ "$DAYS" -ge 1 ] || { echo "错误: --days 至少为 1" >&2; exit 2; }
[ -d "$DIR" ] || { echo "错误: 目录不存在：$DIR" >&2; exit 1; }
DIR="$(cd "$DIR" && pwd -P)"
# 防止配置写错时删到别的地方：只接受名为 renders 的目录。
[ "$(basename "$DIR")" = "renders" ] || { echo "错误: 为安全起见，只清理名为 renders 的目录，收到：$DIR" >&2; exit 1; }

echo "[$(date '+%F %T')] 目录 $DIR，保留 $DAYS 天，$([ "$DELETE" = 1 ] && echo 删除模式 || echo 预览模式)"

count="$(find "$DIR" -type f -mtime +"$DAYS" | wc -l | tr -d ' ')"
kb="$(find "$DIR" -type f -mtime +"$DAYS" -exec du -k {} + 2>/dev/null | awk '{s+=$1} END {print s+0}')"
echo "过期文件 $count 个，约 $((kb / 1024)) MB"

if [ "$count" = 0 ]; then
  exit 0
fi
if [ "$DELETE" != 1 ]; then
  echo "涉及的目录（前 50 个）："
  find "$DIR" -type f -mtime +"$DAYS" -exec dirname {} \; | sort -u | head -50 | sed 's/^/  /'
  echo "以上只是预览。确认后加 --delete 执行。"
  exit 0
fi

find "$DIR" -type f -mtime +"$DAYS" -delete
# 清掉删空的目录，但保留 renders 本身和成员的一级目录。
find "$DIR" -mindepth 2 -type d -empty -delete
echo "已删除。"
