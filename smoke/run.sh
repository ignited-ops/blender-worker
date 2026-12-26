#!/bin/bash
# 冒烟测试：生成一个带贴图的 3 帧小场景，经由 server 交给一台 blender worker 渲染、合成预览视频，
# 再把结果取回来核对。在任意一台装了 Blender、访问得到 server 的机器上运行。
#
# 用法：smoke/run.sh <地址> [CPU|GPU] [--addon]
#   <地址> 是 server 的地址。有多台 blender worker 时带上 /w/<名字> 指定测哪一台；不带时测现在最空闲的那台。
#   第二个参数是测试场景的 Cycles 设备，默认 GPU。
#   --addon  改用 Flamenco 官方的 Blender 插件来上传和提交（不打开界面），确认插件也能经由 server 工作。
#            插件从 server 下载，装在一个临时的 Blender 配置目录里，不会动你自己的 Blender 设置。
#            不加这个选项时用给 agent 的那个脚本（skill/blender-render/scripts/render.py）提交。
#
# 环境变量：
#   BLENDER_BIN  本机的 Blender，默认 /Applications/Blender.app/Contents/MacOS/Blender
#   PYTHON       运行提交脚本用的 Python，默认 python3
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
ADDON=0; ARGS=()
for a in "$@"; do
  case "$a" in
    --addon) ADDON=1 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) ARGS+=("$a") ;;
  esac
done
SERVER="${ARGS[0]:-}"; DEVICE="${ARGS[1]:-GPU}"
[ -n "$SERVER" ] || { sed -n '2,14p' "$0"; exit 2; }
SERVER="${SERVER%/}"
export BLENDER_BIN="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
PYTHON="${PYTHON:-python3}"
RENDER="$REPO/skill/blender-render/scripts/render.py"
[ -x "$BLENDER_BIN" ] || { echo "错误: 找不到 Blender：$BLENDER_BIN" >&2; exit 1; }

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
step() { printf '\n\033[1m[%s] %s\033[0m\n' "$1" "$2"; }
field() { # 从一段 JSON 里取一个字段：field <文件> <字段>，支持 a.b 这样的写法
  "$PYTHON" -c '
import json, sys
value = json.load(open(sys.argv[1], encoding="utf-8"))
for key in sys.argv[2].split("."):
    value = value.get(key) if isinstance(value, dict) else None
print("" if value is None else value)' "$1" "$2"
}

step 1/5 "选一台 blender worker"
BASE="${SERVER%%/w/*}"
"$PYTHON" "$RENDER" workers --server "$BASE" --json > "$WORK/workers.json" || exit 1
case "$SERVER" in
  */w/*) SLUG="${SERVER#*/w/}"; SLUG="${SLUG%%/*}" ;;
  *) SLUG="$(field "$WORK/workers.json" recommended.name)" ;;
esac
[ -n "$SLUG" ] || { echo "错误: 现在没有可以接任务的 blender worker。看一下 $BASE/_relay/" >&2; exit 1; }
WORKER_URL="$BASE/w/$SLUG"
echo "  用 $SLUG：$WORKER_URL"

step 2/5 "生成测试场景（$DEVICE）"
"$BLENDER_BIN" -b --factory-startup --python "$HERE/make_scene.py" -- "$WORK/scene" "$DEVICE" 2>&1 | grep -E 'SMOKE_SCENE|Error' || true
[ -f "$WORK/scene/smoke.blend" ] || { echo "错误: 场景没有生成" >&2; exit 1; }

NAME="smoke-$(date +%Y%m%d-%H%M%S)"
if [ "$ADDON" = 1 ]; then
  step 3/5 "用 Flamenco 官方插件上传并提交任务，等待渲染"
  # server 是内网地址，访问它不经过上网代理。
  SERVER_HOST="$(printf '%s' "$BASE" | sed -E 's#^[a-z]+://##; s#[:/].*$##')"
  PROFILE="$WORK/blender-profile"; mkdir -p "$PROFILE/scripts/addons"
  curl --noproxy "$SERVER_HOST" -fsS -m 120 -o "$WORK/flamenco-addon.zip" "$WORKER_URL/flamenco-addon.zip" \
    || { echo "错误: 从 $WORKER_URL/flamenco-addon.zip 下载插件失败" >&2; exit 1; }
  "$PYTHON" -m zipfile -e "$WORK/flamenco-addon.zip" "$PROFILE/scripts/addons"
  [ -f "$PROFILE/scripts/addons/flamenco/__init__.py" ] || { echo "错误: 下载到的不是 Flamenco 插件" >&2; exit 1; }
  ROOT="$(curl --noproxy "$SERVER_HOST" -fsS -m 20 "$WORKER_URL/_worker/healthz" | sed -nE 's/.*"renders_dir" *: *"([^"]*)".*/\1/p')"
  [ -n "$ROOT" ] || { echo "错误: 查不到 $SLUG 的渲染结果目录" >&2; exit 1; }
  # BLENDER_USER_RESOURCES 让 Blender 把插件和它的缓存都放在临时目录里，不碰本机用户的 Blender 配置。
  BLENDER_USER_RESOURCES="$PROFILE" "$BLENDER_BIN" -b --factory-startup "$WORK/scene/smoke.blend" \
    --python "$HERE/addon_submit.py" -- "$WORKER_URL" "$ROOT" smoke-test "$NAME" 2>&1 \
    | grep -vE '^(Blender |Read blend|[0-9:.]+ +blend|Info: |$)' | tee "$WORK/submit.log" || true
  JOB_ID="$(sed -n 's/^JOB_ID //p' "$WORK/submit.log")"
  [ -n "$JOB_ID" ] || { echo "错误: 任务没有完成" >&2; exit 1; }
  JOB="$SLUG/$JOB_ID"
else
  step 3/5 "检查、上传并提交任务，等待渲染"
  # 不给帧范围：由提交前检查从工程里读出来（1-3）
  "$PYTHON" "$RENDER" submit "$WORK/scene/smoke.blend" --server "$BASE" --worker "$SLUG" \
    --member smoke-test --name "$NAME" --wait --timeout 1800 --json > "$WORK/submit.json" \
    || { echo "错误: 任务没有完成" >&2; exit 1; }
  JOB="$(field "$WORK/submit.json" job)"
  [ "$(field "$WORK/submit.json" frames)" = "1-3" ] || { echo "错误: 帧范围没有从工程里读对" >&2; exit 1; }
fi

step 4/5 "取回结果"
"$PYTHON" "$RENDER" status "$JOB" --server "$BASE" --json > "$WORK/status.json"
"$PYTHON" "$RENDER" fetch "$JOB" "$WORK/out" --server "$BASE"

step 5/5 "核对"
frames="$(find "$WORK/out" -name '*.png' | wc -l | tr -d ' ')"
videos="$(find "$WORK/out" \( -name '*.mp4' -o -name '*.mov' -o -name '*.mkv' -o -name '*.webm' \) | wc -l | tr -d ' ')"
ok=1
if [ "$frames" -ge 3 ]; then echo "  通过  取回了 $frames 帧图片"; else echo "  失败  只取回了 $frames 帧图片，应为 3 帧"; ok=0; fi
if [ "$videos" -ge 1 ]; then echo "  通过  预览视频已生成"; else echo "  失败  没有预览视频：检查 blender worker 上是否安装了 FFmpeg"; ok=0; fi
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
    echo "  失败  画面全黑或出现品红色，贴图可能没有传到 blender worker"; ok=0
  fi
fi
echo
echo "在浏览器里看结果：$(field "$WORK/status.json" results_url)"
echo "看板：$BASE/_relay/"
if [ "$ok" = 1 ]; then
  printf '\033[32m冒烟测试通过。\033[0m\n'
  echo "要确认 $SLUG 用的是 GPU：在它上面运行 bash ~/blender-worker/doctor.sh blender-worker，看“Cycles 用 GPU 渲染”一项。"
else
  printf '\033[31m冒烟测试没有通过。\033[0m\n'; exit 1
fi
