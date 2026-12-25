#!/bin/bash
# 把 Mac Studio 上的渲染结果取回到本机。支持断点续传，重复运行只补缺失的文件。
#
# 用法：fetch-renders.sh <中转服务器地址> <远端目录> [本地目录] [--video-only]
#   远端目录    渲染结果目录里的相对路径，例如 xiaoming 或 xiaoming/2026-12-25_101500/shot01
#   本地目录    默认 ./renders
#   --video-only  只取视频（mp4/mov/mkv/webm），不取图片序列
#
# 例子：fetch-renders.sh http://render-relay.example.internal:8080 xiaoming ~/Desktop/renders --video-only
set -euo pipefail

VIDEO_ONLY=0; ARGS=()
for a in "$@"; do
  case "$a" in
    --video-only) VIDEO_ONLY=1 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) ARGS+=("$a") ;;
  esac
done
[ "${#ARGS[@]}" -ge 2 ] || { sed -n '2,9p' "$0"; exit 2; }
RELAY="${ARGS[0]%/}"; REMOTE="${ARGS[1]#/}"; REMOTE="${REMOTE%/}"; DEST="${ARGS[2]:-./renders}"

# 中转服务器是内网地址，访问它不经过上网代理。
RELAY_HOST="$(printf '%s' "$RELAY" | sed -E 's#^[a-z]+://##; s#[:/].*$##')"
CURL=(curl --noproxy "$RELAY_HOST" -fsS)

urlencode() { # 逐段编码路径，保留斜杠
  local s="$1" out="" c i
  local LC_ALL=C
  for ((i = 0; i < ${#s}; i++)); do
    c="${s:i:1}"
    case "$c" in
      [a-zA-Z0-9._~/-]) out+="$c" ;;
      *) out+="$(printf '%%%02X' "$(( $(printf '%d' "'$c") & 255 ))")" ;;
    esac
  done
  printf '%s' "$out"
}

BASE="$RELAY/_renders/$(urlencode "$REMOTE")"
LIST="$(mktemp)"; trap 'rm -f "$LIST"' EXIT
if ! "${CURL[@]}" -m 60 "$BASE/?format=text" -o "$LIST"; then
  echo "错误: 读取不到 $BASE/ 。请检查地址和目录名，以及是否连着公司内网或 VPN。" >&2
  exit 1
fi

total=0; fetched=0; skipped=0
while IFS=$'\t' read -r size rel; do
  [ -n "$rel" ] || continue
  if [ "$VIDEO_ONLY" = 1 ]; then
    lower="$(printf '%s' "$rel" | tr '[:upper:]' '[:lower:]')"
    case "$lower" in *.mp4|*.mov|*.mkv|*.webm) ;; *) continue ;; esac
  fi
  total=$((total + 1))
  out="$DEST/$rel"
  if [ -f "$out" ] && [ "$(stat -f %z "$out" 2>/dev/null || stat -c %s "$out")" = "$size" ]; then
    skipped=$((skipped + 1)); continue
  fi
  mkdir -p "$(dirname "$out")"
  echo "下载 $rel ($((size / 1024)) KB)"
  "${CURL[@]}" -C - --retry 3 --retry-delay 2 -o "$out" "$BASE/$(urlencode "$rel")"
  fetched=$((fetched + 1))
done < "$LIST"

if [ "$total" = 0 ]; then
  echo "远端目录 $REMOTE 里没有$([ "$VIDEO_ONLY" = 1 ] && echo 视频 || echo 文件)。可以在浏览器打开 $BASE/ 查看。"
  exit 0
fi
echo "完成：共 $total 个文件，新下载 $fetched 个，已存在跳过 $skipped 个。保存在 $DEST"
