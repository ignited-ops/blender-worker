#!/bin/bash
# 自检：逐项检查，并告诉你下一步怎么办。有任何一项失败时退出码非 0。
#
# 用法：
#   doctor.sh agent-worker <地址>     在提交渲染任务的机器（agent worker）上运行。
#                                     <地址> 是 server 的地址；只想查某一台 blender worker 时带上 /w/<名字>
#   doctor.sh blender-worker [目录]   在 blender worker 上运行。[目录] 是安装目录，默认 ~/blender-worker
#   doctor.sh server [地址]           检查 server，默认 http://127.0.0.1:8080
set -uo pipefail

FAILS=0; WARNS=0
if [ -t 1 ]; then C_OK=$'\033[32m'; C_BAD=$'\033[31m'; C_WARN=$'\033[33m'; C_B=$'\033[1m'; C_0=$'\033[0m'
else C_OK=""; C_BAD=""; C_WARN=""; C_B=""; C_0=""; fi

pass()  { printf '  %s通过%s  %s\n' "$C_OK" "$C_0" "$1"; }
fail()  { printf '  %s失败%s  %s\n' "$C_BAD" "$C_0" "$1"; [ $# -lt 2 ] || printf '        → %s\n' "$2"; FAILS=$((FAILS + 1)); }
warn()  { printf '  %s注意%s  %s\n' "$C_WARN" "$C_0" "$1"; [ $# -lt 2 ] || printf '        → %s\n' "$2"; WARNS=$((WARNS + 1)); }
head1() { printf '\n%s%s%s\n' "$C_B" "$*" "$C_0"; }
usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

host_of() { printf '%s' "$1" | sed -E 's#^[a-z]+://##; s#[:/].*$##'; }
# server 和本机的服务都是内网地址，访问它们不经过上网代理。
http_code() { curl --noproxy "$(host_of "$1")" -s -o /dev/null -m 8 -w '%{http_code}' "$1" 2>/dev/null || true; }
http_body() { curl --noproxy "$(host_of "$1")" -s -m 8 "$1" 2>/dev/null || true; }

# 本项目的接口返回的 JSON 结构是固定的，用 sed 取几个字段就够了，不依赖别的工具。
json_str()  { printf '%s' "$1" | sed -nE 's/.*"'"$2"'" *: *"([^"]*)".*/\1/p' | head -1; }
json_bool() { printf '%s' "$1" | sed -nE 's/.*"'"$2"'" *: *(true|false).*/\1/p' | head -1; }
worker_objects() { printf '%s' "$1" | grep -o '{"slug":[^}]*}' || true; }
problems_of() { # 配置问题清单，一行一条
  printf '%s' "$1" | sed -nE 's/.*"problems" *: *\[([^]]*)\].*/\1/p' | sed 's/^"//; s/"$//; s/", *"/\
/g' | sed '/^$/d'
}

blender_minor() { "$1" --version 2>/dev/null | sed -n 's/^Blender \([0-9]*\.[0-9]*\).*/\1/p' | head -1; }

show_problems() { # healthz 的内容
  local line
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    fail "server 的配置有问题：$line" "改正 server 的环境变量后重启它"
  done <<EOF_PROBLEMS
$(problems_of "$1")
EOF_PROBLEMS
}

# ---------------------------------------------------------------- agent worker
check_chain() { # 一台 blender worker 的整条链路：server 地址 名字 显示名 是否在线
  local server="$1" slug="$2" name="$3" online="$4" url="$1/w/$2"
  if [ "$online" != true ]; then
    fail "$slug（$name）没有连上 server" "请管那台机器的人在上面运行 bash ~/blender-worker/doctor.sh blender-worker"; return
  fi
  local health ver code
  code="$(http_code "$url/_worker/healthz")"
  if [ "$code" = 403 ]; then
    fail "server 不放行这台机器所在的网段，访问不了 $slug" "请部署 server 的人把你的网段加进 BW_ALLOW"; return
  fi
  health="$(http_body "$url/_worker/healthz")"
  if [ "$(json_str "$health" daemon)" != ok ]; then
    fail "经由 server 访问 $slug 失败" "稍等几秒再试；一直不行就请管那台机器的人看 daemon 的日志"; return
  elif [ "$(json_str "$health" flamenco)" = up ]; then
    ver="$(json_str "$health" flamenco_version)"
    pass "$slug（$name）在线，整条链路是通的，Flamenco 版本 ${ver:-未知}"
  else
    fail "$slug 连着，但它上面的 Flamenco 没有响应" "请管那台机器的人在上面运行 bash ~/blender-worker/doctor.sh blender-worker"; return
  fi
  code="$(http_code "$url/_renders/")"
  if [ "$code" = 200 ]; then pass "$slug 的渲染结果页面打得开：$url/_renders/"; else fail "$slug 的渲染结果页面打不开（状态 $code）"; fi

  local theirs
  theirs="$(json_str "$health" blender | sed -n 's/^\([0-9]*\.[0-9]*\).*/\1/p')"
  if [ -z "$MY_BLENDER" ]; then
    [ -z "$theirs" ] || echo "        $slug 用的是 Blender $theirs"
  elif [ -z "$theirs" ]; then
    warn "读不到 $slug 的 Blender 版本" "确认它也是 $MY_BLENDER.x：主次版本要一致"
  elif [ "$theirs" = "$MY_BLENDER" ]; then
    pass "$slug 的 Blender 主次版本和本机一致（$MY_BLENDER）"; MATCHED=$((MATCHED + 1))
  else
    warn "$slug 的 Blender 是 $theirs，本机是 $MY_BLENDER" "主次版本不一致时可能丢内容或打不开文件，这台不适合渲染本机的工程"
  fi
}

role_agent_worker() {
  local url="${1:-}"
  [ -n "$url" ] || usage
  url="${url%/}"
  local server="$url" slug=""
  case "$url" in */w/*) server="${url%%/w/*}"; slug="${url#*/w/}"; slug="${slug%%/*}" ;; esac

  head1 "到 server 的网络"
  local code body
  code="$(http_code "$server/_relay/healthz")"
  body="$(http_body "$server/_relay/healthz")"
  case "$code" in
    200|503) pass "访问得到 server：$server" ;;
    403) fail "server 不放行这台机器所在的网段（$(printf '%s' "$body" | head -1)）" "请部署 server 的人把你的网段加进 BW_ALLOW"; return ;;
    000|"") fail "连不上 server：$server" "确认连着公司内网或 VPN，地址和端口没有写错"; return ;;
    *) fail "server 返回了意外的状态 $code" "server 前面的网关可能拦了请求，把这个状态码发给部署 server 的人"; return ;;
  esac
  show_problems "$body"

  head1 "本机的 Blender"
  local bin="${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}"
  MY_BLENDER=""; MATCHED=0
  if [ -x "$bin" ]; then
    MY_BLENDER="$(blender_minor "$bin")"
    pass "Blender $MY_BLENDER：$bin"
  else
    warn "没有找到本机的 Blender：$bin" "只提交现成的工程文件可以不装；装在别处时用 BLENDER_BIN 指出来"
  fi

  head1 "blender worker"
  local objects object o_slug o_name o_online total=0 found=0 names=""
  objects="$(worker_objects "$body")"
  if [ -z "$objects" ]; then
    fail "还没有 blender worker 连上 server" "在渲染用的机器上运行安装脚本，它的 daemon 连上后就能用：$server/_relay/"
    return
  fi
  while IFS= read -r object; do
    o_slug="$(json_str "$object" slug)"; o_name="$(json_str "$object" name)"; o_online="$(json_bool "$object" online)"
    total=$((total + 1)); names="$names $o_slug"
    if [ -n "$slug" ] && [ "$o_slug" != "$slug" ]; then continue; fi
    found=$((found + 1))
    check_chain "$server" "$o_slug" "$o_name" "$o_online"
  done <<EOF_WORKERS
$objects
EOF_WORKERS
  if [ "$found" = 0 ]; then
    fail "server 上没有叫 $slug 的 blender worker" "现在有：$names"
    return
  fi
  if [ -n "$MY_BLENDER" ] && [ "$MATCHED" = 0 ]; then
    fail "没有一台在线的 blender worker 和本机的 Blender $MY_BLENDER 主次版本一致" "换用版本一致的 Blender，或请管渲染机的人装上同一个版本"
  fi

  echo
  echo "任务进度和各台的状态：$server/_relay/"
  echo "让 AI agent 提交渲染：curl -fsSL $server/_dl/install-skill.sh | bash"
  echo "用 Blender 里的 Flamenco 插件提交：Manager URL 填 $server/w/<名字>（上面列出的名字之一）"
  echo "这台机器不需要安装 FFmpeg 或 Flamenco。"
}

# ---------------------------------------------------------------- blender worker
role_blender_worker() {
  local home="${1:-${BW_HOME:-$HOME/blender-worker}}"
  local env="$home/daemon.env"
  [ -f "$env" ] || { echo "找不到 $env。先运行 install.sh；装在别的目录时把那个目录作为参数传进来。" >&2; exit 2; }
  conf() { sed -n "s/^$1=//p" "$env" | head -1; }
  local prefix="${BW_LABEL_PREFIX:-$(conf BW_LABEL_PREFIX)}"; prefix="${prefix:-com.ignited.blender-worker}"
  local agents="${BW_AGENTS_DIR:-$HOME/Library/LaunchAgents}" uid name
  uid="$(id -u)"

  head1 "常驻服务"
  for name in manager worker daemon keepawake; do
    if launchctl print "gui/$uid/$prefix.$name" 2>/dev/null | grep -q 'state = running'; then
      pass "$prefix.$name 在运行"
    else
      fail "$prefix.$name 没有在运行" "看日志 ~/Library/Logs/blender-worker/$name.log，或重新运行 install.sh"
    fi
  done

  head1 "这台机器，以及它到 server 的连接"
  local py="" item out line
  py="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$agents/$prefix.daemon.plist" 2>/dev/null || true)"
  if [ ! -x "$py" ]; then
    py=""
    for item in "$(conf BW_PYTHON)" /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
      if [ -n "$item" ] && [ -x "$item" ]; then py="$item"; break; fi
    done
  fi
  if [ -z "$py" ] || [ ! -f "$home/bw_daemon.py" ]; then
    fail "找不到运行 daemon 的 Python，或者 $home/bw_daemon.py 不在了" "重新运行 install.sh"
  else
    out="$("$py" "$home/bw_daemon.py" check --items-only --env-file "$env" 2>&1)"
    while IFS= read -r line; do
      case "$line" in
        "  通过  "*) pass "${line#  通过  }" ;;
        "  注意  "*) warn "${line#  注意  }" ;;
        "  失败  "*) fail "${line#  失败  }" ;;
        *) printf '%s\n' "$line" ;;
      esac
    done <<EOF_CHECK
$out
EOF_CHECK
  fi

  head1 "Flamenco Worker 找不找得到 FFmpeg"
  # 以 Worker 这个服务实际用的 PATH 为准，它不继承终端的 PATH。
  local svcpath
  svcpath="$(/usr/libexec/PlistBuddy -c 'Print :EnvironmentVariables:PATH' "$agents/$prefix.worker.plist" 2>/dev/null || true)"
  if [ -z "$svcpath" ]; then
    warn "读不到 Flamenco Worker 的服务配置" "重新运行 install.sh"
  elif PATH="$svcpath" command -v ffmpeg >/dev/null; then
    pass "找得到：$(PATH="$svcpath" command -v ffmpeg)"
  else
    fail "Flamenco Worker 的 PATH 里没有 FFmpeg，预览视频合成不了" "安装 FFmpeg（或设置 BW_FFMPEG_DIR）后重新运行 install.sh"
  fi

  head1 "断电重启后能不能自己恢复"
  if fdesetup status 2>/dev/null | grep -q 'FileVault is On'; then
    warn "FileVault 开着：重启后要有人到场解锁，服务才会起来"
  else
    pass "FileVault 没有开，重启后可以自动登录"
  fi
  if defaults read /Library/Preferences/com.apple.loginwindow autoLoginUser >/dev/null 2>&1; then
    pass "已经设置了自动登录"
  else
    warn "没有设置自动登录：重启后要有人登录，服务才会起来" "系统设置 → 用户与群组 → 自动登录"
  fi
}

# ---------------------------------------------------------------- server
role_server() {
  local url="${1:-http://127.0.0.1:8080}"
  url="${url%/}"

  head1 "服务"
  local code body
  code="$(http_code "$url/vi/health")"
  if [ "$code" = 200 ]; then
    pass "server 在运行：$url"
  else
    fail "server 没有响应：$url（状态 ${code:-无}）" "确认服务已经启动、地址和端口没有写错；在 PaaS 上看实例的启动日志"
    return
  fi

  head1 "blender worker"
  code="$(http_code "$url/_relay/healthz")"
  body="$(http_body "$url/_relay/healthz")"
  case "$code" in
    200|503)
      show_problems "$body"
      local objects object online=0 total=0 o_slug o_name
      objects="$(worker_objects "$body")"
      while IFS= read -r object; do
        [ -n "$object" ] || continue
        total=$((total + 1))
        o_slug="$(json_str "$object" slug)"; o_name="$(json_str "$object" name)"
        if [ "$(json_bool "$object" online)" = true ]; then
          pass "$o_slug（$o_name）在线"; online=$((online + 1))
        else
          warn "$o_slug（$o_name）离线" "在那台机器上运行 bash ~/blender-worker/doctor.sh blender-worker"
        fi
      done <<EOF_WORKERS
$objects
EOF_WORKERS
      if [ "$total" = 0 ]; then
        fail "还没有 blender worker 连上来" "在渲染用的机器上运行安装脚本，口令填 server 的 BW_TOKEN。server 刚重启时等十几秒，各台会自己连回来"
      elif [ "$online" = 0 ]; then
        fail "没有一台 blender worker 在线，现在提交不了任务" "在 blender worker 上运行 bash ~/blender-worker/doctor.sh blender-worker"
      fi
      ;;
    403) warn "这台机器不在 BW_ALLOW 放行的网段里，查不了 blender worker 的状态" "到 server 本机上运行，或把这台机器的网段加进 BW_ALLOW" ;;
    *) fail "读不到 blender worker 的状态（状态 $code）" ;;
  esac

  head1 "看板"
  code="$(http_code "$url/api/board/v1/board")"
  body="$(http_body "$url/api/board/v1/board")"
  case "$code" in
    200) pass "看板数据读得到，server 版本 $(json_str "$body" version)。网页：$url/_relay/" ;;
    403) warn "这台机器不在 BW_ALLOW 放行的网段里，看不了看板" "在放行网段里的机器上打开 $url/_relay/" ;;
    *) fail "看板数据读不到（状态 $code）" "看 server 的日志里是什么原因；转发和提交不受影响" ;;
  esac
}

case "${1:-}" in
  agent-worker)   shift; role_agent_worker "$@" ;;
  blender-worker) shift; role_blender_worker "$@" ;;
  server)         shift; role_server "$@" ;;
  *) usage ;;
esac

echo
if [ "$FAILS" -gt 0 ]; then
  printf '%s有 %d 项失败%s，%d 项需要注意。\n' "$C_BAD" "$FAILS" "$C_0" "$WARNS"; exit 1
fi
if [ "$WARNS" -gt 0 ]; then printf '%s全部通过%s，%d 项需要注意。\n' "$C_OK" "$C_0" "$WARNS"
else printf '%s全部通过。%s\n' "$C_OK" "$C_0"; fi
