#!/bin/bash
# 自检：逐项检查并给出下一步。任何一项失败时退出码非 0。
#
# 用法：
#   doctor.sh member <中转服务器地址>   在成员的 MacBook 上运行
#   doctor.sh studio                    在 Mac Studio 上运行（读取 deploy/macstudio/studio.env）
#   doctor.sh relay                     在中转服务器上运行
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
FAILS=0; WARNS=0

pass() { printf '  \033[32m通过\033[0m  %s\n' "$*"; }
fail() { printf '  \033[31m失败\033[0m  %s\n' "$1"; [ $# -gt 1 ] && printf '        → %s\n' "$2"; FAILS=$((FAILS + 1)); }
warn() { printf '  \033[33m注意\033[0m  %s\n' "$1"; [ $# -gt 1 ] && printf '        → %s\n' "$2"; WARNS=$((WARNS + 1)); }
head1() { printf '\n\033[1m%s\033[0m\n' "$*"; }

host_of() { printf '%s' "$1" | sed -E 's#^[a-z]+://##; s#[:/].*$##'; }
# 访问内网的中转服务器或本机时不经过上网代理。
http_code() { curl --noproxy "$(host_of "$1")" -s -o /dev/null -m 8 -w '%{http_code}' "$1" 2>/dev/null || true; }
http_body() { curl --noproxy "$(host_of "$1")" -s -m 8 "$1" 2>/dev/null || true; }

blender_version() { # 输出 主.次，例如 5.3
  "$1" --version 2>/dev/null | sed -n 's/^Blender \([0-9]*\.[0-9]*\).*/\1/p' | head -1
}

check_relay_reachable() { # url
  local url="${1%/}" code
  code="$(http_code "$url/_relay/healthz")"
  case "$code" in
    200) pass "能访问中转服务器，Mac Studio 已连接" ;;
    503) fail "能访问中转服务器，但 Mac Studio 没有连接上来" "请管理员在 Mac Studio 上运行 doctor.sh studio" ;;
    403) fail "中转服务器拒绝了这台机器所在的网段" "请管理员把你的网段加到中转服务器的 --allow 里" ;;
    000|"") fail "连不上中转服务器 $url" "确认连着公司内网或 VPN；仍不通时请 IT 放行到该服务器端口的访问" ;;
    *) fail "中转服务器返回了意外的状态 $code" "服务器前面可能有网关拦截，请把这个状态码发给管理员" ;;
  esac
  [ "$code" = 200 ]
}

check_chain() { # url：整条链路 成员 → 中转 → agent → Flamenco
  local url="${1%/}" code ver
  code="$(http_code "$url/_agent/healthz")"
  if [ "$code" = 200 ]; then
    ver="$(http_body "$url/api/v3/version" | sed -n 's/.*"version"[^"]*"\([^"]*\)".*/\1/p')"
    pass "整条链路畅通，Flamenco 版本 ${ver:-未知}"
  elif [ "$code" = 503 ]; then
    fail "Mac Studio 已连接，但上面的 Flamenco Manager 没有响应" "请管理员查看 Mac Studio 的 ~/Library/Logs/render/manager.log"
  else
    fail "经由中转服务器访问 Mac Studio 失败（状态 $code）"
  fi
  code="$(http_code "$url/_renders/")"
  [ "$code" = 200 ] && pass "下载页面可用：$url/_renders/" || fail "下载页面不可用（状态 $code）"
}

role_member() {
  local url="${1:-}"
  [ -n "$url" ] || { echo "用法：doctor.sh member <中转服务器地址>" >&2; exit 2; }
  head1 "网络"
  if check_relay_reachable "$url"; then check_chain "$url"; fi

  head1 "Blender"
  local bin="/Applications/Blender.app/Contents/MacOS/Blender" v sv
  if [ -x "$bin" ]; then
    v="$(blender_version "$bin")"
    sv="$(http_body "${url%/}/_agent/healthz" | sed -n 's/.*"blender":"\([0-9]*\.[0-9]*\).*/\1/p')"
    if [ -z "$sv" ]; then
      warn "读不到 Mac Studio 的 Blender 版本" "请和管理员确认它也是 $v.x（主次版本必须一致）"
    elif [ "$sv" = "$v" ]; then
      pass "和 Mac Studio 的 Blender 主次版本一致（$sv）"
    else
      fail "Mac Studio 的 Blender 是 $sv，本机是 $v" "主次版本必须一致，否则可能丢内容或打不开文件"
    fi
  else
    fail "没有在 /Applications 找到 Blender" "安装和团队一致的版本"
  fi
  echo
  echo "成员的 MacBook 不需要安装 FFmpeg 或 Flamenco。"
}

role_studio() {
  local env="${STUDIO_ENV:-$REPO/deploy/macstudio/studio.env}"
  [ -f "$env" ] || { echo "找不到 $env，请先完成 deploy/macstudio/install.sh" >&2; exit 2; }
  # shellcheck disable=SC1090
  . "$env"
  local port="${MANAGER_PORT:-8080}" storage="${STORAGE_DIR:-/Users/Shared/flamenco}"
  local bin="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
  local prefix="${LABEL_PREFIX_OVERRIDE:-com.ignited.render}"
  # 以 Worker 服务实际使用的 PATH 为准，它不继承终端的 PATH。
  local svcpath
  svcpath="$(/usr/libexec/PlistBuddy -c 'Print :EnvironmentVariables:PATH' "$HOME/Library/LaunchAgents/$prefix.worker.plist" 2>/dev/null)"
  [ -n "$svcpath" ] || svcpath="${FFMPEG_DIR:+$FFMPEG_DIR:}/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

  head1 "软件"
  if [ -x "$bin" ]; then pass "Blender $(blender_version "$bin")（成员的主次版本要与此一致）"; else fail "找不到 Blender：$bin"; fi
  if PATH="$svcpath" command -v ffmpeg >/dev/null; then pass "FFmpeg 已安装"; else fail "Worker 服务的 PATH 里找不到 FFmpeg，预览视频无法生成" "安装 FFmpeg 后重跑 deploy/macstudio/install.sh"; fi

  head1 "常驻服务"
  local name
  for name in manager worker agent keepawake; do
    if launchctl print "gui/$(id -u)/$prefix.$name" 2>/dev/null | grep -q 'state = running'; then
      pass "$prefix.$name 正在运行"
    else
      fail "$prefix.$name 没有运行" "查看 ~/Library/Logs/render/$name.log，或重跑 deploy/macstudio/install.sh"
    fi
  done
  if launchctl print "gui/$(id -u)/$prefix.cleanup" >/dev/null 2>&1; then pass "定时清理已注册（每天 04:00）"; else warn "定时清理没有注册"; fi

  head1 "Flamenco"
  if [ "$(http_code "http://127.0.0.1:$port/api/v3/version")" = 200 ]; then
    pass "Manager 在 127.0.0.1:$port 响应正常"
    local workers
    workers="$(http_body "http://127.0.0.1:$port/api/v3/worker-mgt/workers")"
    if printf '%s' "$workers" | grep -Eq '"status"[^"]*"(awake|starting)"'; then pass "Worker 在线"; else fail "没有在线的 Worker" "查看 ~/Library/Logs/render/worker.log"; fi
  else
    fail "Manager 没有响应" "查看 ~/Library/Logs/render/manager.log"
  fi

  head1 "到中转服务器的连接"
  if check_relay_reachable "${RELAY_URL:-}"; then check_chain "$RELAY_URL"; fi
  if grep -q 'rejected the token' "$HOME/Library/Logs/render/agent.log" 2>/dev/null && [ "$FAILS" -gt 0 ]; then
    warn "agent 日志里有密钥被拒绝的记录" "核对 studio.env 的 AGENT_TOKEN 与中转服务器 /etc/render-relay/relay.env 是否一致"
  fi

  head1 "存储与电源"
  if [ -d "$storage/renders" ] && [ -w "$storage/renders" ]; then pass "渲染目录可写：$storage/renders"; else fail "渲染目录不存在或不可写：$storage/renders"; fi
  local free_gb
  free_gb="$(df -g "$storage" 2>/dev/null | awk 'NR==2 {print $4}')"
  if [ -n "$free_gb" ]; then
    if [ "$free_gb" -lt 50 ]; then fail "磁盘只剩 ${free_gb} GB" "清理渲染结果，或调小 RETENTION_DAYS"
    elif [ "$free_gb" -lt 200 ]; then warn "磁盘剩余 ${free_gb} GB，多个项目同时保留时可能不够"
    else pass "磁盘剩余 ${free_gb} GB"; fi
  fi
  if fdesetup status 2>/dev/null | grep -q 'FileVault is On'; then
    warn "FileVault 已开启：断电重启后需要有人到场解锁，服务不会自动恢复"
  else
    pass "FileVault 未开启，重启后可以自动登录"
  fi
  if defaults read /Library/Preferences/com.apple.loginwindow autoLoginUser >/dev/null 2>&1; then
    pass "已设置自动登录"
  else
    warn "没有设置自动登录：重启后要有人登录，服务才会启动" "系统设置 → 用户与群组 → 自动登录"
  fi

  head1 "GPU"
  # 读取当前账户的 Blender 偏好设置。Worker 用同一个账户运行，所以看到的是同一份设置。
  local dev
  dev="$("$bin" -b --python-expr "
import bpy
p = bpy.context.preferences.addons['cycles'].preferences
p.get_devices()
used = [d.name for d in p.devices if d.use and d.type != 'CPU']
print('CYCLES_DEVICE', p.compute_device_type, '|', ', '.join(used))
" 2>/dev/null | sed -n 's/^CYCLES_DEVICE //p')"
  case "$dev" in
    "METAL | "?*) pass "Cycles 使用 Metal GPU：${dev#METAL | }" ;;
    "") warn "读不到 Blender 的 Cycles 设备设置" "打开 Blender → 偏好设置 → 系统 → Cycles 渲染设备，确认选了 Metal 并勾选了 GPU" ;;
    *) fail "Cycles 没有启用 GPU（当前：${dev%% |*}）" "打开 Blender → 偏好设置 → 系统 → Cycles 渲染设备，选 Metal 并勾选 GPU。必须用运行服务的这个账户设置" ;;
  esac
}

role_relay() {
  head1 "服务"
  if systemctl is-active --quiet render-relay 2>/dev/null; then pass "render-relay 正在运行"; else fail "render-relay 没有运行" "journalctl -u render-relay -n 50"; fi
  local listen port
  listen="$(sed -n 's/^RELAY_LISTEN=//p' /etc/render-relay/relay.env 2>/dev/null)"
  port="${listen##*:}"; port="${port:-8080}"
  head1 "Mac Studio 连接"
  local body
  body="$(http_body "http://127.0.0.1:$port/_relay/healthz")"
  case "$body" in
    *'"agent_connected":true'*) pass "Mac Studio 已连接" ;;
    *'"agent_connected":false'*) fail "Mac Studio 没有连接上来" "在 Mac Studio 上运行 doctor.sh studio；确认它能访问本机的 $port 端口" ;;
    *) warn "本机回环地址不在允许网段内，无法从这里查询连接状态" "在成员机器上运行 doctor.sh member 代替" ;;
  esac
  head1 "配置"
  local allow
  allow="$(sed -n 's/^RELAY_ALLOW=//p' /etc/render-relay/relay.env 2>/dev/null)"
  echo "  允许的成员网段：${allow:-（读不到，需要 sudo）}"
  case "$allow" in *0.0.0.0/0*|*::/0*) fail "允许网段包含全部地址" "改成团队所在网段：sudo deploy/relay/install.sh --allow <网段>" ;; esac
}

case "${1:-}" in
  member) shift; role_member "$@" ;;
  studio) role_studio ;;
  relay)  role_relay ;;
  *) sed -n '2,7p' "$0"; exit 2 ;;
esac

echo
if [ "$FAILS" -gt 0 ]; then
  printf '\033[31m有 %d 项失败\033[0m，%d 项需要注意。\n' "$FAILS" "$WARNS"; exit 1
fi
printf '\033[32m全部通过\033[0m，%d 项需要注意。\n' "$WARNS"
