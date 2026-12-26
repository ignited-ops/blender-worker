#!/bin/bash
# 本机联调：在一台机器上同时扮演 server 和 blender worker，全部只监听 127.0.0.1。
# 所有文件都放在仓库的 .local/ 目录里，不碰系统目录，也不注册常驻服务。
#
# 用法：dev/local-up.sh [台数]     启动；台数是本机模拟几台 blender worker，默认 1，最多 4
#       dev/local-down.sh          停止
#
# Flamenco 需要事先解压到 .local/flamenco/（里面要有 flamenco-manager 和 flamenco-worker）。
# 没有 Flamenco 时只启动 server 和 daemon，可以验证转发和渲染结果下载。
#
# 每台模拟的 blender worker 有自己的 Flamenco、渲染结果目录和 daemon，名字是 local-a、local-b……
# 它们用同一个加入口令（.local/token，第一次启动时随机生成）连上 server，不需要事先登记。
#
# 环境变量：
#   SERVER_PORT    server 的端口，默认 18080
#   WEB_PORT       看板前端在本机用的端口（只用来放行跨域），默认 13000
#   DAEMON_PYTHON  跑 daemon 用的 Python，默认系统自带的 /usr/bin/python3
#   BLENDER_BIN    Blender 可执行文件
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
L="$REPO/.local"
COUNT="${1:-${WORKERS:-1}}"
SERVER_PORT="${SERVER_PORT:-18080}"
WEB_PORT="${WEB_PORT:-13000}"
BLENDER_BIN="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
DAEMON_PYTHON="${DAEMON_PYTHON:-/usr/bin/python3}"
case "$COUNT" in 1|2|3|4) ;; *) echo "台数只能是 1 到 4" >&2; exit 2 ;; esac
[ -x "$DAEMON_PYTHON" ] || DAEMON_PYTHON="$(command -v python3)"
[ -x "$REPO/.venv/bin/uvicorn" ] || { echo "错误: 还没有安装 server 的依赖。先在仓库根目录执行：uv sync" >&2; exit 1; }
mkdir -p "$L/logs" "$L/run"

"$REPO/dev/local-down.sh" >/dev/null 2>&1 || true

secret() { # 文件不存在时生成一个随机口令
  [ -f "$1" ] || ( umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$1" )
  cat "$1"
}

spawn() { # 名字 工作目录 命令...
  local name="$1" dir="$2"; shift 2
  python3 "$REPO/dev/spawn.py" "$L/run/$name.pid" "$L/logs/$name.log" "$dir" "$@"
  for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$L/run/$name.pid" ] && break; sleep 0.1; done
  echo "  已启动 $name (pid $(cat "$L/run/$name.pid"))"
}

# FFmpeg 不一定在默认的 PATH 里
for d in /opt/homebrew/bin /usr/local/bin "$HOME/.local/bin"; do
  [ -x "$d/ffmpeg" ] && PATH="$d:$PATH"
done
export PATH

HAVE_FLAMENCO=0
[ -x "$L/flamenco/flamenco-manager" ] && [ -x "$L/flamenco/flamenco-worker" ] && HAVE_FLAMENCO=1
[ "$HAVE_FLAMENCO" = 1 ] || echo "没有找到 .local/flamenco，跳过 Flamenco（只验证转发和渲染结果下载）"

echo "启动本机联调环境（$COUNT 台 blender worker）："
SLUGS=(local-a local-b local-c local-d)
TOKEN="$(secret "$L/token")"
for i in $(seq 0 $((COUNT - 1))); do
  slug="${SLUGS[$i]}"; port=$((SERVER_PORT + 1 + i))
  dir="$L/workers/$slug"
  mkdir -p "$dir/storage/renders" "$dir/home"

  if [ "$HAVE_FLAMENCO" = 1 ]; then
    cat > "$dir/flamenco-manager.yaml" <<YAML
_meta:
  version: 3
manager_name: $slug
database: flamenco-manager.sqlite
listen: 127.0.0.1:${port}
autodiscoverable: false
local_manager_storage_path: ${dir}/flamenco-manager-storage
shared_storage_path: ${dir}/storage
shaman:
  enabled: true
variables:
  blender:
    values:
      - platform: darwin
        value: ${BLENDER_BIN}
      - platform: linux
        value: blender
  blenderArgs:
    values:
      - platform: all
        value: -b -y
YAML
    cat > "$dir/flamenco-worker.yaml" <<YAML
manager_url: http://127.0.0.1:${port}/
task_types: [blender, ffmpeg, file-management, misc]
YAML
    spawn "$slug-manager" "$dir" "$L/flamenco/flamenco-manager"
  fi

  ( umask 077; cat > "$dir/daemon.env" <<ENV
BW_SERVER_URL=http://127.0.0.1:${SERVER_PORT}
BW_TOKEN=${TOKEN}
BW_WORKER_NAME=${slug}
BW_FLAMENCO_URL=http://127.0.0.1:${port}
BW_RENDERS_DIR=${dir}/storage/renders
BW_BLENDER_BIN=${BLENDER_BIN}
ENV
  )
done

BW_ALLOW="127.0.0.0/8" \
BW_TOKEN="$TOKEN" \
BW_BOARD_ORIGINS="http://localhost:${WEB_PORT},http://127.0.0.1:${WEB_PORT}" \
BW_ENVIRONMENT="local" \
  spawn server "$REPO" "$REPO/.venv/bin/uvicorn" app.app:app --host 127.0.0.1 --port "$SERVER_PORT" --no-proxy-headers

[ "$HAVE_FLAMENCO" = 1 ] && sleep 3   # 等 Flamenco Manager 起来，再启动它的 Worker
for i in $(seq 0 $((COUNT - 1))); do
  slug="${SLUGS[$i]}"; dir="$L/workers/$slug"
  if [ "$HAVE_FLAMENCO" = 1 ]; then
    FLAMENCO_HOME="$dir/home" FLAMENCO_WORKER_NAME="$slug" spawn "$slug-worker" "$dir" "$L/flamenco/flamenco-worker"
  fi
  spawn "$slug-daemon" "$dir" "$DAEMON_PYTHON" "$REPO/daemon/bw_daemon.py" run --env-file "$dir/daemon.env"
done

cat <<DONE

server：        http://127.0.0.1:$SERVER_PORT
看板：          http://127.0.0.1:$SERVER_PORT/_relay/      （daemon 连上后各台会自动出现在上面）
blender worker：$(for i in $(seq 0 $((COUNT - 1))); do printf 'http://127.0.0.1:%s/w/%s  ' "$SERVER_PORT" "${SLUGS[$i]}"; done)
加入口令：      在 $L/token 里
日志：          $L/logs/

自检：      scripts/doctor.sh server http://127.0.0.1:$SERVER_PORT
            scripts/doctor.sh agent-worker http://127.0.0.1:$SERVER_PORT
冒烟测试：  smoke/run.sh http://127.0.0.1:$SERVER_PORT/w/local-a
提交脚本：  python3 skill/blender-render/scripts/render.py workers --server http://127.0.0.1:$SERVER_PORT
看板前端：  cd web && PORT=$WEB_PORT BW_API_BASE=http://127.0.0.1:$SERVER_PORT npm run dev   （可选）
DONE
