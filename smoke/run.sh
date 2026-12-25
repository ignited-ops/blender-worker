#!/bin/bash
# 冒烟测试：生成一个带贴图的 3 帧小场景，经由中转服务器提交、渲染、合成预览视频，
# 再把结果取回来核对。在任意一台装了 Blender、能访问中转服务器的 Mac 上运行。
#
# 用法：smoke/run.sh <中转服务器地址> [CPU|GPU]
#   第二个参数是测试场景的 Cycles 设备，默认 GPU。
#
# 环境变量：
#   RENDER_ROOT  渲染机上的渲染结果目录，默认 /Users/Shared/flamenco/renders
#   BLENDER_BIN  本机的 Blender，默认 /Applications/Blender.app/Contents/MacOS/Blender
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RELAY="${1:-}"; DEVICE="${2:-GPU}"
[ -n "$RELAY" ] || { sed -n '2,10p' "$0"; exit 2; }
BLENDER_BIN="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
RENDER_ROOT="${RENDER_ROOT:-/Users/Shared/flamenco/renders}"
[ -x "$BLENDER_BIN" ] || { echo "错误: 找不到 Blender：$BLENDER_BIN" >&2; exit 1; }

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
step() { printf '\n\033[1m[%s] %s\033[0m\n' "$1" "$2"; }

step 1/4 "生成测试场景（$DEVICE）"
"$BLENDER_BIN" -b --factory-startup --python "$HERE/make_scene.py" -- "$WORK/scene" "$DEVICE" 2>&1 | grep -E 'SMOKE_SCENE|Error' || true
[ -f "$WORK/scene/smoke.blend" ] || { echo "错误: 场景没有生成" >&2; exit 1; }
"$BLENDER_BIN" -b "$WORK/scene/smoke.blend" --python "$REPO/blender/preflight.py" 2>&1 | sed -n '/^结果/p'

step 2/4 "上传并提交任务，等待渲染"
python3 "$HERE/submit.py" "$RELAY" "$WORK/scene" --render-root "$RENDER_ROOT" | tee "$WORK/submit.log"
RESULT_DIR="$(sed -n 's/^RESULT_DIR //p' "$WORK/submit.log")"
[ -n "$RESULT_DIR" ] || { echo "错误: 任务没有完成" >&2; exit 1; }

step 3/4 "取回结果"
"$REPO/scripts/fetch-renders.sh" "$RELAY" "$RESULT_DIR" "$WORK/out"

step 4/4 "核对"
frames="$(find "$WORK/out" -name '*.png' | wc -l | tr -d ' ')"
videos="$(find "$WORK/out" \( -name '*.mp4' -o -name '*.mov' -o -name '*.mkv' -o -name '*.webm' \) | wc -l | tr -d ' ')"
ok=1
if [ "$frames" -ge 3 ]; then echo "  通过  取回了 $frames 帧图片"; else echo "  失败  只取回了 $frames 帧图片，应为 3 帧"; ok=0; fi
if [ "$videos" -ge 1 ]; then echo "  通过  预览视频已生成"; else echo "  失败  没有预览视频：检查渲染机上是否安装了 FFmpeg"; ok=0; fi
# 贴图丢失时 Cycles 会渲染成品红色。检查第一帧里有没有贴图的橙色和蓝色。
first="$(find "$WORK/out" -name '*.png' | sort | head -1)"
if [ -n "$first" ]; then
  if "$BLENDER_BIN" -b --factory-startup --python-expr "
import bpy, sys
img = bpy.data.images.load(r'$first')
px = list(img.pixels)
pink = sum(1 for i in range(0, len(px), 4) if px[i] > 0.8 and px[i+1] < 0.2 and px[i+2] > 0.8)
lit = sum(1 for i in range(0, len(px), 4) if max(px[i:i+3]) > 0.1)
print('PIXELS', pink, lit)
sys.exit(0 if pink == 0 and lit > 50 else 3)
" 2>/dev/null | grep -q PIXELS && [ "${PIPESTATUS[0]}" = 0 ]; then
    echo "  通过  画面正常，贴图没有丢失"
  else
    echo "  失败  画面全黑或出现品红色，贴图可能没有传到渲染机"; ok=0
  fi
fi
echo
echo "结果在渲染机上的位置：$RENDER_ROOT/$RESULT_DIR"
echo "浏览器查看：${RELAY%/}/_renders/$RESULT_DIR/"
if [ "$ok" = 1 ]; then
  printf '\033[32m冒烟测试通过。\033[0m\n'
  echo "要确认渲染机用的是 GPU：在渲染机上运行 scripts/doctor.sh studio，看 GPU 一项。"
else
  printf '\033[31m冒烟测试没有通过。\033[0m\n'; exit 1
fi
