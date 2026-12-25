#!/bin/bash
# 在 Mac Studio 上安装并启动：Flamenco Manager、Flamenco Worker、render agent、
# 定时清理和防休眠。可以重复执行，已完成的步骤会跳过。
#
# 必须用平时登录 Mac Studio 的那个系统账户运行，不要用 sudo：
# Blender 的 Metal GPU 设置只对当前账户生效。
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
LABEL_PREFIX="com.ignited.render"

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33m警告: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[31m错误: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || die "这个脚本只能在 macOS（Mac Studio）上运行。"
[ "$(id -u)" != "0" ] || die "不要用 sudo 运行。请用平时登录这台机器的账户。"

ENV_FILE="${STUDIO_ENV:-$HERE/studio.env}"
[ -f "$ENV_FILE" ] || die "找不到 $ENV_FILE。请先复制 studio.env.example 为 studio.env 并填写。"
# shellcheck disable=SC1090
. "$ENV_FILE"

: "${RELAY_URL:?studio.env 里缺少 RELAY_URL}"
: "${AGENT_TOKEN:?studio.env 里缺少 AGENT_TOKEN}"
FLAMENCO_VERSION="${FLAMENCO_VERSION:-3.9.3}"
FLAMENCO_ARCHIVE="${FLAMENCO_ARCHIVE:-}"
BLENDER_BIN="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
STORAGE_DIR="${STORAGE_DIR:-/Users/Shared/flamenco}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/flamenco}"
MANAGER_PORT="${MANAGER_PORT:-8080}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
# 只用于本机联调：给服务名加后缀，避免和正式安装冲突。
LABEL_PREFIX="${LABEL_PREFIX_OVERRIDE:-$LABEL_PREFIX}"

CONF_DIR="$HOME/.config/render-agent"
LOG_DIR="$HOME/Library/Logs/render"
AGENTS_DIR="$HOME/Library/LaunchAgents"
SERVICE_PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# 手动下载的 FFmpeg 可以放在任意目录，通过 FFMPEG_DIR 加入服务的 PATH。
[ -z "${FFMPEG_DIR:-}" ] || SERVICE_PATH="$FFMPEG_DIR:$SERVICE_PATH"
# 常驻服务不会继承终端的 PATH。FFmpeg 装在别处（例如 ~/.local/bin）时，
# 把它所在的目录加进服务的 PATH，否则 Worker 找不到它。
if ! PATH="$SERVICE_PATH" command -v ffmpeg >/dev/null && command -v ffmpeg >/dev/null; then
  SERVICE_PATH="$(dirname "$(command -v ffmpeg)"):$SERVICE_PATH"
fi

# ---------------------------------------------------------------- 1. 依赖
say "检查 Blender"
[ -x "$BLENDER_BIN" ] || die "找不到 Blender：$BLENDER_BIN。请先安装，或在 studio.env 里修改 BLENDER_BIN。"
"$BLENDER_BIN" --version 2>/dev/null | head -1

say "检查 FFmpeg"
if ! PATH="$SERVICE_PATH" command -v ffmpeg >/dev/null; then
  if command -v brew >/dev/null; then
    brew install ffmpeg || die "brew install ffmpeg 失败。公司网络拦截时，请手动下载 FFmpeg，在 studio.env 里用 FFMPEG_DIR 指向它所在的目录后重跑。"
  else
    die "没有 FFmpeg，也没有 Homebrew。请手动下载 FFmpeg，在 studio.env 里用 FFMPEG_DIR 指向它所在的目录后重跑。"
  fi
fi
PATH="$SERVICE_PATH" ffmpeg -version | head -1

# ---------------------------------------------------------------- 2. Flamenco
say "安装 Flamenco $FLAMENCO_VERSION 到 $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
if [ ! -x "$INSTALL_DIR/flamenco-manager" ] || [ ! -x "$INSTALL_DIR/flamenco-worker" ]; then
  archive="$FLAMENCO_ARCHIVE"
  if [ -z "$archive" ]; then
    archive="$(mktemp -d)/flamenco.tar.gz"
    url="https://flamenco.blender.org/downloads/flamenco-${FLAMENCO_VERSION}-macos-arm64.tar.gz"
    echo "下载 $url"
    curl -fL --retry 2 -o "$archive" "$url" || die "下载失败。请在能上网的机器上下载这个文件，拷到 Mac Studio，然后在 studio.env 里填 FLAMENCO_ARCHIVE。"
  fi
  [ -f "$archive" ] || die "找不到 Flamenco 压缩包：$archive"
  tar -xzf "$archive" -C "$INSTALL_DIR" --strip-components 1
  xattr -dr com.apple.quarantine "$INSTALL_DIR" 2>/dev/null || true
  [ -x "$INSTALL_DIR/flamenco-manager" ] || die "压缩包里没有 flamenco-manager，请确认下载的是 macOS arm64 版本。"
else
  echo "已安装，跳过。"
fi

# ---------------------------------------------------------------- 3. 目录
say "创建共享存储目录 $STORAGE_DIR"
mkdir -p "$STORAGE_DIR/renders" "$CONF_DIR" "$LOG_DIR" "$AGENTS_DIR"

# ---------------------------------------------------------------- 4. 配置
say "写入 Flamenco 配置"
if [ ! -f "$INSTALL_DIR/flamenco-manager.yaml" ]; then
  cat > "$INSTALL_DIR/flamenco-manager.yaml" <<YAML
# 由 deploy/macstudio/install.sh 生成。存在这个文件时 Manager 不会再弹出设置向导。
_meta:
  version: 3
manager_name: Mac Studio 渲染
database: flamenco-manager.sqlite
# 只监听本机。成员经由中转服务器和 render agent 访问。
listen: 127.0.0.1:${MANAGER_PORT}
autodiscoverable: false
local_manager_storage_path: ./flamenco-manager-storage
shared_storage_path: ${STORAGE_DIR}
shaman:
  enabled: true
  garbageCollect:
    period: 24h0m0s
    maxAge: 744h0m0s
task_timeout: 10m0s
worker_timeout: 1m0s
blocklist_threshold: 3
task_fail_after_softfail_count: 3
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
else
  echo "flamenco-manager.yaml 已存在，保留不动。"
fi
if [ ! -f "$INSTALL_DIR/flamenco-worker.yaml" ]; then
  cat > "$INSTALL_DIR/flamenco-worker.yaml" <<YAML
# 由 deploy/macstudio/install.sh 生成。
manager_url: http://127.0.0.1:${MANAGER_PORT}/
task_types: [blender, ffmpeg, file-management, misc]
restart_exit_code: 47
YAML
else
  echo "flamenco-worker.yaml 已存在，保留不动。"
fi

# ---------------------------------------------------------------- 5. agent
say "安装 render agent"
if [ -f "$REPO/dist/agent-darwin-arm64" ]; then
  install -m 755 "$REPO/dist/agent-darwin-arm64" "$INSTALL_DIR/render-agent"
elif command -v go >/dev/null; then
  (cd "$REPO" && CGO_ENABLED=0 go build -trimpath -o "$INSTALL_DIR/render-agent" ./cmd/agent)
else
  die "找不到 dist/agent-darwin-arm64，这台机器也没有 Go。请在开发机上运行 make dist，把 dist/ 目录一起拷过来。"
fi
xattr -d com.apple.quarantine "$INSTALL_DIR/render-agent" 2>/dev/null || true
install -m 755 "$REPO/scripts/cleanup-renders.sh" "$INSTALL_DIR/cleanup-renders.sh"
( umask 077; printf '%s\n' "$AGENT_TOKEN" > "$CONF_DIR/agent-token" )

# ---------------------------------------------------------------- 6. launchd
# 用户级 LaunchAgent：登录后启动，崩溃后自动重启。
# 不用系统级 LaunchDaemon，因为 Metal GPU 渲染需要用户的图形会话。
write_plist() { # label, keepalive(true/false), 其余为 ProgramArguments
  local label="$1" keepalive="$2"; shift 2
  local plist="$AGENTS_DIR/$label.plist" args=""
  for a in "$@"; do
    a="${a//&/&amp;}"; a="${a//</&lt;}"
    args+="    <string>$a</string>"$'\n'
  done
  cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array>
$args  </array>
  <key>WorkingDirectory</key><string>$INSTALL_DIR</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$SERVICE_PATH</string>
  </dict>
  <key>RunAtLoad</key><${RUN_AT_LOAD:-true}/>
  <key>KeepAlive</key><$keepalive/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$LOG_DIR/${label##*.}.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/${label##*.}.log</string>
${PLIST_EXTRA:-}
</dict>
</plist>
PLIST
}

reload() { # label
  local label="$1" plist="$AGENTS_DIR/$1.plist"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
}

say "注册常驻服务"
write_plist "$LABEL_PREFIX.manager" true "$INSTALL_DIR/flamenco-manager"
write_plist "$LABEL_PREFIX.worker"  true "$INSTALL_DIR/flamenco-worker"
write_plist "$LABEL_PREFIX.agent"   true "$INSTALL_DIR/render-agent" \
  --relay "$RELAY_URL" --token-file "$CONF_DIR/agent-token" \
  --flamenco "http://127.0.0.1:${MANAGER_PORT}" --renders "$STORAGE_DIR/renders" \
  --blender "$BLENDER_BIN"
# 阻止系统休眠（显示器仍可熄灭）。
write_plist "$LABEL_PREFIX.keepawake" true /usr/bin/caffeinate -s -i
# 每天 04:00 清理过期渲染结果。只按计划运行，不在加载时运行。
RUN_AT_LOAD=false \
PLIST_EXTRA='  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>4</integer><key>Minute</key><integer>0</integer></dict>' \
write_plist "$LABEL_PREFIX.cleanup" false "$INSTALL_DIR/cleanup-renders.sh" \
  --dir "$STORAGE_DIR/renders" --days "$RETENTION_DAYS" --delete

for name in manager worker agent keepawake cleanup; do
  plutil -lint "$AGENTS_DIR/$LABEL_PREFIX.$name.plist" >/dev/null || die "生成的 $LABEL_PREFIX.$name.plist 格式不正确。"
  reload "$LABEL_PREFIX.$name"
done

# ---------------------------------------------------------------- 7. 结果
say "等待服务启动"
ok=0
for _ in $(seq 1 30); do
  if curl -fsS -m 2 "http://127.0.0.1:${MANAGER_PORT}/api/v3/version" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" = 1 ]; then
  echo "Flamenco Manager 已启动。"
else
  warn "Flamenco Manager 30 秒内没有响应，请查看 $LOG_DIR/manager.log"
fi

cat <<DONE

安装完成。接下来：
  1. 运行自检：       $REPO/scripts/doctor.sh studio
  2. 打开 Blender → 偏好设置 → 系统 → Cycles 渲染设备，选 Metal 并勾选 GPU（只需一次）。
  3. 系统设置 → 用户与群组 → 打开“自动登录”为当前账户，这样断电重启后服务能自己恢复。
     开启了 FileVault 时自动登录不可用，重启后需要有人到场解锁。
  4. 让成员在浏览器打开 $RELAY_URL ，能看到 Flamenco 面板即表示链路打通。

日志目录：$LOG_DIR
卸载服务：$HERE/uninstall.sh（不会删除渲染结果）
DONE
