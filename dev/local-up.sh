#!/bin/bash
# 本机联调：在一台 Mac 上同时扮演中转服务器和 Mac Studio，全部只监听 127.0.0.1。
# 所有文件都放在仓库的 .local/ 目录里，不碰系统目录，也不注册常驻服务。
#
# 用法：dev/local-up.sh          启动
#       dev/local-down.sh        停止
#
# Flamenco 需要事先解压到 .local/flamenco/（里面要有 flamenco-manager 和 flamenco-worker）。
# 没有 Flamenco 时只启动 relay 和 agent，可以验证转发和下载页面。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
L="$REPO/.local"
RELAY_PORT="${RELAY_PORT:-18080}"
MANAGER_PORT="${MANAGER_PORT:-18081}"
BLENDER_BIN="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
mkdir -p "$L/logs" "$L/run" "$L/storage/renders"

"$REPO/dev/local-down.sh" >/dev/null 2>&1 || true
(cd "$REPO" && go build -o "$L/bin/relay" ./cmd/relay && go build -o "$L/bin/agent" ./cmd/agent)

[ -f "$L/token" ] || ( umask 077; head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$L/token" )

spawn() { # name, command...
  local name="$1"; shift
  nohup "$@" >> "$L/logs/$name.log" 2>&1 &
  echo $! > "$L/run/$name.pid"
  echo "  已启动 $name (pid $!)"
}

echo "启动本机联调环境："
if [ -x "$L/flamenco/flamenco-manager" ] && [ -x "$L/flamenco/flamenco-worker" ]; then
  if [ ! -f "$L/flamenco/flamenco-manager.yaml" ]; then
    cat > "$L/flamenco/flamenco-manager.yaml" <<YAML
_meta:
  version: 3
manager_name: 本机联调
database: flamenco-manager.sqlite
listen: 127.0.0.1:${MANAGER_PORT}
autodiscoverable: false
local_manager_storage_path: ./flamenco-manager-storage
shared_storage_path: ${L}/storage
shaman:
  enabled: true
variables:
  blender:
    values:
      - platform: darwin
        value: ${BLENDER_BIN}
  blenderArgs:
    values:
      - platform: all
        value: -b -y
YAML
  fi
  [ -f "$L/flamenco/flamenco-worker.yaml" ] || cat > "$L/flamenco/flamenco-worker.yaml" <<YAML
manager_url: http://127.0.0.1:${MANAGER_PORT}/
task_types: [blender, ffmpeg, file-management, misc]
YAML
  (cd "$L/flamenco" && spawn manager ./flamenco-manager)
  sleep 3
  (cd "$L/flamenco" && spawn worker ./flamenco-worker)
else
  echo "  没有找到 .local/flamenco，跳过 Flamenco（只验证转发和下载页面）"
fi

RELAY_TOKEN="$(cat "$L/token")" spawn relay "$L/bin/relay" --listen "127.0.0.1:$RELAY_PORT" --allow 127.0.0.1
spawn agent "$L/bin/agent" --relay "http://127.0.0.1:$RELAY_PORT" --token-file "$L/token" \
  --flamenco "http://127.0.0.1:$MANAGER_PORT" --renders "$L/storage/renders" --blender "$BLENDER_BIN"

cat <<DONE

中转地址：  http://127.0.0.1:$RELAY_PORT
渲染目录：  $L/storage/renders
日志：      $L/logs/

自检：      scripts/doctor.sh member http://127.0.0.1:$RELAY_PORT
冒烟测试：  RENDER_ROOT="$L/storage/renders" smoke/run.sh http://127.0.0.1:$RELAY_PORT
DONE
