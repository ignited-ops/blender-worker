#!/bin/bash
# 在中转服务器（Linux）上安装并启动 render-relay。可以重复执行。
#
# 用法：sudo ./install.sh --allow 10.20.0.0/16[,10.30.0.0/16] [--listen :8080]
#   --allow   允许访问的成员网段，必填。Flamenco 没有登录，
#             能访问这个端口的人都能在渲染机上运行任意代码，请只填团队所在网段。
#   --listen  监听地址，默认 :8080
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ALLOW=""; LISTEN=":8080"
while [ $# -gt 0 ]; do
  case "$1" in
    --allow)  ALLOW="$2"; shift 2 ;;
    --listen) LISTEN="$2"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

die() { echo "错误: $*" >&2; exit 1; }
[ "$(uname -s)" = "Linux" ] || die "这个脚本只能在 Linux 中转服务器上运行。"
[ "$(id -u)" = "0" ] || die "请用 sudo 运行。"
command -v systemctl >/dev/null || die "这台机器没有 systemd。请参考 docs/admin-guide.md 手动运行 relay。"

case "$(uname -m)" in
  x86_64)        BIN="$REPO/dist/relay-linux-amd64" ;;
  aarch64|arm64) BIN="$REPO/dist/relay-linux-arm64" ;;
  *) die "不支持的 CPU 架构：$(uname -m)" ;;
esac
[ -f "$BIN" ] || die "找不到 $BIN。请在开发机上运行 make dist，把 dist/ 目录一起拷过来。"

ENV_FILE=/etc/render-relay/relay.env
mkdir -p /etc/render-relay
id render-relay >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin render-relay
install -m 755 "$BIN" /usr/local/bin/render-relay

# 已有配置时保留密钥，只在传了参数时更新网段和端口。
TOKEN=""
if [ -f "$ENV_FILE" ]; then
  TOKEN="$(sed -n 's/^RELAY_TOKEN=//p' "$ENV_FILE")"
  [ -n "$ALLOW" ] || ALLOW="$(sed -n 's/^RELAY_ALLOW=//p' "$ENV_FILE")"
fi
[ -n "$ALLOW" ] || die "首次安装必须用 --allow 指定成员网段，例如 --allow 10.20.0.0/16"
[ -n "$TOKEN" ] || TOKEN="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"

( umask 077
  cat > "$ENV_FILE" <<CONF
RELAY_LISTEN=$LISTEN
RELAY_ALLOW=$ALLOW
RELAY_TOKEN=$TOKEN
# 服务器前面还有公司网关时设为 1，并确认网关会覆盖 X-Forwarded-For。
RELAY_TRUST_FORWARDED_FOR=
CONF
)
chown root:render-relay "$ENV_FILE"; chmod 640 "$ENV_FILE"

install -m 644 "$HERE/render-relay.service" /etc/systemd/system/render-relay.service
systemctl daemon-reload
systemctl enable render-relay >/dev/null
systemctl restart render-relay
sleep 1
systemctl is-active --quiet render-relay || { journalctl -u render-relay -n 20 --no-pager; die "render-relay 启动失败，见上面的日志。"; }

cat <<DONE

render-relay 已启动，监听 $LISTEN，允许网段：$ALLOW

把下面这行填到 Mac Studio 的 deploy/macstudio/studio.env 里（这是密钥，不要发到群里）：

  AGENT_TOKEN="$TOKEN"

查看日志：journalctl -u render-relay -f
自检：    $REPO/scripts/doctor.sh relay
DONE
