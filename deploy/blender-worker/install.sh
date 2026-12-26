#!/bin/bash
# 把这台机器装成一台 blender worker：Flamenco Manager、Flamenco Worker、bw-daemon 和防休眠，
# 都注册成“登录后自动启动、崩溃后自动重启”的常驻服务。可以重复执行，已经做过的步骤会跳过。
#
# 最短的用法（口令就是 server 上配置的 BW_TOKEN，向部署 server 的人要）：
#   curl -fsSL <server 地址>/_dl/install.sh -o bw-install.sh
#   BW_SERVER_URL=<server 地址> BW_TOKEN=<口令> BW_WORKER_NAME='render-01' bash bw-install.sh
#
# 不用事先在 server 上登记：装好之后 daemon 带着口令连上 server，这台机器就会出现在看板上，
# 提交任务用的地址是 <server 地址>/w/<名字>。名字默认取这台机器的名字，同一个 server 上不能重名。
#
# 也可以把配置写在文件里：下载 <server 地址>/_dl/daemon.env.example，改名为 daemon.env 填好，
# 和这个脚本放在同一个目录，然后直接运行 bash bw-install.sh。全部配置项见那个文件。
#
# 要用平时登录这台机器的系统账户运行，不要用 sudo：Blender 的 GPU 设置只对当前账户生效。
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33m注意: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[31m错误: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || die "这个脚本只支持 macOS。别的系统请参考 README 里“手动启动”一节。"
[ "$(id -u)" != "0" ] || die "不要用 sudo 运行。请用平时登录这台机器的账户。"

# ---------------------------------------------------------------- 配置
# 优先级：环境变量 > 配置文件。配置文件按 KEY=VALUE 逐行读，不当成脚本执行。
load_env_file() {
  local line key value
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    case "$line" in ''|'#'*) continue ;; esac
    line="${line#export }"
    case "$line" in *=*) ;; *) continue ;; esac
    key="${line%%=*}"; value="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    value="${value#"${value%%[![:space:]]*}"}"; value="${value%"${value##*[![:space:]]}"}"
    case "$value" in
      \"*\") value="${value#\"}"; value="${value%\"}" ;;
      \'*\') value="${value#\'}"; value="${value%\'}" ;;
    esac
    case "$key" in BW_*) ;; *) continue ;; esac
    case "$key" in *[!A-Z0-9_]*) continue ;; esac
    [ -n "${!key+x}" ] || printf -v "$key" '%s' "$value"
  done < "$1"
}

# 依次读：BW_ENV_FILE 指向的文件、当前目录的 daemon.env、脚本旁边的 daemon.env、上次安装留下的那一份。
# 同一项在前面的文件里有了，后面的就不再覆盖。
BW_HOME="${BW_HOME:-$HOME/blender-worker}"
loaded=""
for candidate in "${BW_ENV_FILE:-}" "$PWD/daemon.env" "$HERE/daemon.env" "$BW_HOME/daemon.env"; do
  [ -n "$candidate" ] && [ -f "$candidate" ] || continue
  if [ -n "$loaded" ] && [ "$candidate" -ef "$loaded" ]; then continue; fi
  echo "读取配置：$candidate"
  load_env_file "$candidate"
  loaded="$candidate"
done
if [ -n "${BW_ENV_FILE:-}" ] && [ ! -f "$BW_ENV_FILE" ]; then die "找不到 BW_ENV_FILE 指向的文件：$BW_ENV_FILE"; fi

[ -n "${BW_SERVER_URL:-}" ] || die "缺少 BW_SERVER_URL（server 的地址）。用法见这个脚本开头的说明。"
[ -n "${BW_TOKEN:-}" ] || die "缺少 BW_TOKEN（加入用的口令，和 server 上配置的 BW_TOKEN 是同一个，向部署 server 的人要）。"
[ "${#BW_TOKEN}" -ge 16 ] || die "BW_TOKEN 少于 16 个字符，server 不会接受。"
case "$BW_SERVER_URL" in http://*|https://*) ;; *) die "BW_SERVER_URL 要以 http:// 或 https:// 开头：$BW_SERVER_URL" ;; esac
BW_SERVER_URL="${BW_SERVER_URL%/}"

BW_WORKER_NAME="${BW_WORKER_NAME:-$(scutil --get ComputerName 2>/dev/null || hostname -s)}"
BW_STORAGE_DIR="${BW_STORAGE_DIR:-/Users/Shared/flamenco}"
BW_RENDERS_DIR="${BW_RENDERS_DIR:-$BW_STORAGE_DIR/renders}"
BW_FLAMENCO_PORT="${BW_FLAMENCO_PORT:-8080}"
BW_FLAMENCO_URL="${BW_FLAMENCO_URL:-http://127.0.0.1:$BW_FLAMENCO_PORT}"
BW_FLAMENCO_VERSION="${BW_FLAMENCO_VERSION:-3.9.3}"
BW_BLENDER_BIN="${BW_BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
BW_RETENTION_DAYS="${BW_RETENTION_DAYS:-30}"
BW_LABEL_PREFIX="${BW_LABEL_PREFIX:-com.ignited.blender-worker}"
BW_LOG_DIR="${BW_LOG_DIR:-$HOME/Library/Logs/blender-worker}"
BW_AGENTS_DIR="${BW_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
# 早先的版本把 Flamenco 装在 ~/flamenco。那里已经有配置时接着用，任务记录不会丢。
if [ -z "${BW_FLAMENCO_DIR:-}" ]; then
  if [ -f "$HOME/flamenco/flamenco-manager.yaml" ]; then BW_FLAMENCO_DIR="$HOME/flamenco"; else BW_FLAMENCO_DIR="$BW_HOME/flamenco"; fi
fi
OLD_LABEL_PREFIX="com.ignited.render"   # 早先版本用的服务名

server_host="$(printf '%s' "$BW_SERVER_URL" | sed -E 's#^[a-z]+://##; s#[:/].*$##')"
fetch() { # 从 server 下载一个文件；server 是内网地址，不经过上网代理
  curl --noproxy "$server_host" -fsSL -m 60 "$BW_SERVER_URL/_dl/$1" -o "$2"
}

# ---------------------------------------------------------------- 1. Blender 和 FFmpeg
say "检查 Blender"
[ -x "$BW_BLENDER_BIN" ] || die "找不到 Blender：$BW_BLENDER_BIN。请先安装；装在别处时设置 BW_BLENDER_BIN。"
"$BW_BLENDER_BIN" --version 2>/dev/null | head -1

say "检查 FFmpeg"
# 常驻服务不继承终端的 PATH，所以要把 FFmpeg 所在的目录明确写进服务的 PATH。
SERVICE_PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
[ -z "${BW_FFMPEG_DIR:-}" ] || SERVICE_PATH="$BW_FFMPEG_DIR:$SERVICE_PATH"
if ! PATH="$SERVICE_PATH" command -v ffmpeg >/dev/null; then
  for dir in "$HOME/.local/bin" "$(dirname "$(command -v ffmpeg 2>/dev/null || echo /nonexistent/ffmpeg)")"; do
    if [ -x "$dir/ffmpeg" ]; then SERVICE_PATH="$dir:$SERVICE_PATH"; break; fi
  done
fi
PATH="$SERVICE_PATH" command -v ffmpeg >/dev/null || die "找不到 FFmpeg，任务最后合成预览视频的那一步会失败。
  安装它（例如 brew install ffmpeg），或者下载一份现成的 ffmpeg，再用 BW_FFMPEG_DIR 指向它所在的目录，然后重新运行。"
PATH="$SERVICE_PATH" ffmpeg -version | head -1

# ---------------------------------------------------------------- 2. 跑 daemon 用的 Python
say "选择运行 daemon 的 Python"
python_ok() { [ -x "$1" ] && "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; }
PYTHON=""
if [ -n "${BW_PYTHON:-}" ]; then
  python_ok "$BW_PYTHON" || die "BW_PYTHON 指向的不是 3.9 及以上的 Python：$BW_PYTHON"
  PYTHON="$BW_PYTHON"
else
  candidates=()
  # 没装命令行工具时 /usr/bin/python3 只是个占位程序，一运行就弹安装窗口，所以先确认装过
  if xcode-select -p >/dev/null 2>&1; then candidates+=("/usr/bin/python3"); fi
  candidates+=("/opt/homebrew/bin/python3" "/usr/local/bin/python3")
  for item in "${candidates[@]}"; do
    if python_ok "$item"; then PYTHON="$item"; break; fi
  done
  if [ -z "$PYTHON" ]; then
    # 都没有时用 Blender 自带的 Python：这台机器一定有 Blender
    for item in "${BW_BLENDER_BIN%/MacOS/*}"/Resources/*/python/bin/python3*; do
      if python_ok "$item"; then PYTHON="$item"; break; fi
    done
    [ -z "$PYTHON" ] || warn "系统里没有可用的 python3，改用 Blender 自带的。Blender 升级后请重新运行这个脚本。"
  fi
fi
[ -n "$PYTHON" ] || die "找不到 3.9 及以上的 Python。安装命令行工具（xcode-select --install），或用 BW_PYTHON 指定一个。"
echo "$PYTHON（$("$PYTHON" -c 'import sys; print("Python %d.%d.%d" % sys.version_info[:3])')）"

# ---------------------------------------------------------------- 3. Flamenco
say "安装 Flamenco 到 $BW_FLAMENCO_DIR"
mkdir -p "$BW_FLAMENCO_DIR"
if [ ! -x "$BW_FLAMENCO_DIR/flamenco-manager" ] || [ ! -x "$BW_FLAMENCO_DIR/flamenco-worker" ]; then
  archive="${BW_FLAMENCO_ARCHIVE:-}"
  case "$(uname -m)" in arm64) arch="arm64" ;; *) arch="amd64" ;; esac
  name="flamenco-${BW_FLAMENCO_VERSION}-macos-${arch}.tar.gz"
  if [ -z "$archive" ]; then
    archive="$(mktemp -d)/$name"
    url="https://flamenco.blender.org/downloads/$name"
    echo "下载 $url"
    curl -fL --retry 2 -o "$archive" "$url" || die "下载失败（所在的网络可能拦住了外网）。
  请在能上网的机器上从 https://flamenco.blender.org/download/ 下载 $name，拷到这台机器，
  然后带上 BW_FLAMENCO_ARCHIVE=<压缩包路径> 重新运行。"
  fi
  [ -f "$archive" ] || die "找不到 Flamenco 压缩包：$archive"
  sum="$(shasum -a 256 "$archive" | awk '{print $1}')"
  echo "压缩包的 SHA-256：$sum"
  if [ -n "${BW_FLAMENCO_SHA256:-}" ] && [ "$sum" != "$BW_FLAMENCO_SHA256" ]; then
    die "压缩包的 SHA-256 和 BW_FLAMENCO_SHA256 不一致，没有安装。"
  fi
  tar -xzf "$archive" -C "$BW_FLAMENCO_DIR" --strip-components 1
  [ -x "$BW_FLAMENCO_DIR/flamenco-manager" ] || die "压缩包里没有 flamenco-manager，请确认下载的是 macOS 版本。"
else
  echo "已经装过，跳过。"
fi
# Flamenco 的 macOS 版本没有经过 Apple 公证。用浏览器下载的压缩包解出来的程序带着“隔离”标记，
# 系统不让运行。去掉这个标记等于你确认这份程序可信，所以这里要你点头。
if xattr -p com.apple.quarantine "$BW_FLAMENCO_DIR/flamenco-manager" >/dev/null 2>&1 \
   || xattr -p com.apple.quarantine "$BW_FLAMENCO_DIR/flamenco-worker" >/dev/null 2>&1; then
  agreed="${BW_TRUST_FLAMENCO:-}"
  if [ -z "$agreed" ] && [ -t 0 ]; then
    printf 'Flamenco 没有经过 Apple 公证，系统默认不让它运行。\n确认这份 Flamenco 来自官网、可以信任，并去掉它的隔离标记吗？[y/N] '
    read -r answer
    case "$answer" in y|Y|yes|YES) agreed=1 ;; esac
  fi
  [ "$agreed" = "1" ] || die "没有去掉隔离标记，Flamenco 运行不了。
  确认压缩包来自 https://flamenco.blender.org/ 之后，带上 BW_TRUST_FLAMENCO=1 重新运行；
  或者自己执行：xattr -dr com.apple.quarantine \"$BW_FLAMENCO_DIR\""
  xattr -dr com.apple.quarantine "$BW_FLAMENCO_DIR"
  echo "已去掉隔离标记。"
fi

# ---------------------------------------------------------------- 4. 目录和 Flamenco 的配置
say "准备目录"
mkdir -p "$BW_HOME" "$BW_RENDERS_DIR" "$BW_LOG_DIR" "$BW_AGENTS_DIR"
echo "工程文件和渲染结果：$BW_STORAGE_DIR"

yaml_str() { # 写成 YAML 的双引号字符串：名字或路径里带冒号、井号、引号时也不会被误读
  local s="$1"
  s="${s//\\/\\\\}"; s="${s//\"/\\\"}"
  printf '"%s"' "$s"
}
if [ ! -f "$BW_FLAMENCO_DIR/flamenco-manager.yaml" ]; then
  cat > "$BW_FLAMENCO_DIR/flamenco-manager.yaml" <<YAML
# 由 blender worker 的 install.sh 生成。有了这个文件，Manager 就不会再弹出设置向导。
_meta:
  version: 3
manager_name: $(yaml_str "$BW_WORKER_NAME")
database: flamenco-manager.sqlite
# 只监听本机：别的机器只能经由 server 和 bw-daemon 访问。
listen: 127.0.0.1:${BW_FLAMENCO_PORT}
autodiscoverable: false
local_manager_storage_path: ./flamenco-manager-storage
shared_storage_path: $(yaml_str "$BW_STORAGE_DIR")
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
        value: $(yaml_str "$BW_BLENDER_BIN")
  blenderArgs:
    values:
      - platform: all
        value: -b -y
YAML
else
  echo "flamenco-manager.yaml 已经存在，保留不动。"
fi
if [ ! -f "$BW_FLAMENCO_DIR/flamenco-worker.yaml" ]; then
  cat > "$BW_FLAMENCO_DIR/flamenco-worker.yaml" <<YAML
# 由 blender worker 的 install.sh 生成。
manager_url: http://127.0.0.1:${BW_FLAMENCO_PORT}/
task_types: [blender, ffmpeg, file-management, misc]
restart_exit_code: 47
YAML
else
  echo "flamenco-worker.yaml 已经存在，保留不动。"
fi

# ---------------------------------------------------------------- 5. daemon
say "安装 bw-daemon 到 $BW_HOME"
copy_or_fetch() { # 文件名 在仓库里的位置
  local name="$1" in_repo="$HERE/../../$2"
  # 从仓库里运行时用仓库里的那一份；单独下载的脚本则向 server 要最新的
  if [ -f "$in_repo" ]; then
    [ "$in_repo" -ef "$BW_HOME/$name" ] || cp "$in_repo" "$BW_HOME/$name"
    return 0
  fi
  if fetch "$name" "$BW_HOME/$name.new" 2>/dev/null; then
    mv "$BW_HOME/$name.new" "$BW_HOME/$name"
    return 0
  fi
  rm -f "$BW_HOME/$name.new"
  if [ -f "$HERE/$name" ] && ! [ "$HERE/$name" -ef "$BW_HOME/$name" ]; then
    cp "$HERE/$name" "$BW_HOME/$name"
    echo "  从 server 下载不到 $name，用了脚本旁边的那一份"
    return 0
  fi
  [ -f "$BW_HOME/$name" ]   # 上次安装留下的也可以
}
copy_or_fetch bw_daemon.py daemon/bw_daemon.py || die "拿不到 bw_daemon.py：$BW_SERVER_URL/_dl/bw_daemon.py 下载失败。确认这台机器访问得到 server。"
"$PYTHON" "$BW_HOME/bw_daemon.py" version >/dev/null || die "bw_daemon.py 运行不了，可能下载不完整。"
echo "bw-daemon $("$PYTHON" "$BW_HOME/bw_daemon.py" version)"
# 自检和卸载脚本顺手留一份，拿不到也不影响使用
copy_or_fetch doctor.sh scripts/doctor.sh || true
copy_or_fetch uninstall.sh deploy/blender-worker/uninstall.sh || true
# 安装脚本自己也留一份：以后改了 daemon.env，运行 bash $BW_HOME/install.sh 就能生效
copy_or_fetch install.sh deploy/blender-worker/install.sh || true

( umask 077
  {
    echo "# 这台 blender worker 的配置，由 install.sh 生成。里面有口令，不要发给别人。"
    echo "# 改完之后运行 bash $BW_HOME/install.sh 让它生效。"
    echo "BW_SERVER_URL=$BW_SERVER_URL"
    echo "BW_TOKEN=$BW_TOKEN"
    echo "BW_WORKER_NAME=$BW_WORKER_NAME"
    echo "BW_FLAMENCO_URL=$BW_FLAMENCO_URL"
    echo "BW_RENDERS_DIR=$BW_RENDERS_DIR"
    echo "BW_BLENDER_BIN=$BW_BLENDER_BIN"
    echo "BW_RETENTION_DAYS=$BW_RETENTION_DAYS"
    [ -z "${BW_CONNS:-}" ] || echo "BW_CONNS=$BW_CONNS"
    [ -z "${BW_ID_FILE:-}" ] || echo "BW_ID_FILE=$BW_ID_FILE"
    [ -z "${BW_CA_FILE:-}" ] || echo "BW_CA_FILE=$BW_CA_FILE"
    [ -z "${BW_TLS_INSECURE:-}" ] || echo "BW_TLS_INSECURE=$BW_TLS_INSECURE"
    # 以下几项只有 install.sh 用，记下来是为了以后不带参数重跑时保持一致
    echo "BW_STORAGE_DIR=$BW_STORAGE_DIR"
    echo "BW_FLAMENCO_DIR=$BW_FLAMENCO_DIR"
    echo "BW_FLAMENCO_PORT=$BW_FLAMENCO_PORT"
    [ -z "${BW_FFMPEG_DIR:-}" ] || echo "BW_FFMPEG_DIR=$BW_FFMPEG_DIR"
    [ -z "${BW_PYTHON:-}" ] || echo "BW_PYTHON=$BW_PYTHON"
    [ "$BW_LABEL_PREFIX" = "com.ignited.blender-worker" ] || echo "BW_LABEL_PREFIX=$BW_LABEL_PREFIX"
  } > "$BW_HOME/daemon.env.new"
  mv "$BW_HOME/daemon.env.new" "$BW_HOME/daemon.env"
)
chmod 600 "$BW_HOME/daemon.env"

# ---------------------------------------------------------------- 6. 常驻服务
# 用户级 LaunchAgent：登录后启动，崩溃后自动重启。
# 不用系统级 LaunchDaemon，因为 GPU 渲染需要用户的图形会话。
xml() { local s="$1"; s="${s//&/&amp;}"; s="${s//</&lt;}"; s="${s//>/&gt;}"; printf '%s' "$s"; }
write_plist() { # 服务名（不带前缀） 工作目录 命令...
  local name="$1" dir="$2"; shift 2
  local label="$BW_LABEL_PREFIX.$name" args="" a
  for a in "$@"; do args+="    <string>$(xml "$a")</string>"$'\n'; done
  cat > "$BW_AGENTS_DIR/$label.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$(xml "$label")</string>
  <key>ProgramArguments</key>
  <array>
$args  </array>
  <key>WorkingDirectory</key><string>$(xml "$dir")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$(xml "$SERVICE_PATH")</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$(xml "$BW_LOG_DIR/$name.log")</string>
  <key>StandardErrorPath</key><string>$(xml "$BW_LOG_DIR/$name.log")</string>
</dict>
</plist>
PLIST
  plutil -lint "$BW_AGENTS_DIR/$label.plist" >/dev/null || die "生成的 $label.plist 格式不对。"
}

say "写入常驻服务的配置"
SERVICES=(manager worker daemon keepawake)
write_plist manager   "$BW_FLAMENCO_DIR" "$BW_FLAMENCO_DIR/flamenco-manager"
write_plist worker    "$BW_FLAMENCO_DIR" "$BW_FLAMENCO_DIR/flamenco-worker"
write_plist daemon    "$BW_HOME"         "$PYTHON" "$BW_HOME/bw_daemon.py" run --env-file "$BW_HOME/daemon.env"
write_plist keepawake "$BW_HOME"         /usr/bin/caffeinate -s -i   # 不让系统休眠；显示器照常可以熄灭
for name in "${SERVICES[@]}"; do echo "  $BW_AGENTS_DIR/$BW_LABEL_PREFIX.$name.plist"; done

if [ "${BW_NO_START:-}" = "1" ]; then
  cat <<DONE

文件都已写好。因为设置了 BW_NO_START=1，没有注册和启动常驻服务。
要启动时不带 BW_NO_START 再运行一次：bash $BW_HOME/install.sh
DONE
  exit 0
fi

uid="$(id -u)"
for name in manager worker agent keepawake cleanup; do # 早先版本的服务：功能已经由上面几个接替
  old="$OLD_LABEL_PREFIX.$name"
  if launchctl print "gui/$uid/$old" >/dev/null 2>&1 || [ -f "$HOME/Library/LaunchAgents/$old.plist" ]; then
    launchctl bootout "gui/$uid/$old" 2>/dev/null || true
    rm -f "$HOME/Library/LaunchAgents/$old.plist"
    echo "  已移除早先版本的服务 $old"
  fi
done

say "启动常驻服务"
for name in "${SERVICES[@]}"; do
  label="$BW_LABEL_PREFIX.$name"
  if launchctl print "gui/$uid/$label" >/dev/null 2>&1; then
    launchctl bootout "gui/$uid/$label" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do # 等旧的那个完全退出，否则紧接着注册会失败
      launchctl print "gui/$uid/$label" >/dev/null 2>&1 || break
      sleep 0.5
    done
  fi
  launchctl bootstrap "gui/$uid" "$BW_AGENTS_DIR/$label.plist" \
    || { sleep 2; launchctl bootstrap "gui/$uid" "$BW_AGENTS_DIR/$label.plist"; } \
    || die "注册 $label 失败。可以看看 launchctl print gui/$uid/$label 的输出。"
  echo "  已启动 $label"
done

# ---------------------------------------------------------------- 7. 结果
say "等 Flamenco 起来，然后自检"
for _ in $(seq 1 30); do
  if curl --noproxy '*' -fsS -m 2 "$BW_FLAMENCO_URL/api/v3/worker-mgt/workers" 2>/dev/null | grep -Eq '"status" *: *"(awake|starting)"'; then break; fi
  sleep 1
done
checked=0
"$PYTHON" "$BW_HOME/bw_daemon.py" check --env-file "$BW_HOME/daemon.env" && checked=1

cat <<DONE

$([ "$checked" = 1 ] && echo "安装完成，这台 blender worker 已经可以接任务。它的地址见上面“server”那一行，
所有 blender worker 的状态和任务进度在看板上：$BW_SERVER_URL/_relay/" || echo "服务已经装好，但上面有没通过的检查项，照着提示处理后重新运行这个脚本。")

还要手动做一次的事：
  1. 打开 Blender → 偏好设置 → 系统 → Cycles 渲染设备，选 Metal 并勾选 GPU。
  2. 系统设置 → 用户与群组 → 把“自动登录”设为当前账户，这样断电重启后服务能自己恢复。
     开着 FileVault 时没法自动登录，重启后要有人到场解锁。

以后常用的：
  再次自检    bash $BW_HOME/doctor.sh blender-worker
  改配置      改 $BW_HOME/daemon.env，然后运行 bash $BW_HOME/install.sh
  看日志      $BW_LOG_DIR/{manager,worker,daemon}.log
  重启 daemon launchctl kickstart -k gui/$uid/$BW_LABEL_PREFIX.daemon
  卸载        bash $BW_HOME/uninstall.sh（不删渲染结果）
DONE
[ "$checked" = 1 ] || exit 1
