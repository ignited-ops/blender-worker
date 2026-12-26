#!/usr/bin/env bash
# 在本机或普通服务器上直接启动 server（不经过公司 PaaS 时用）。
#   ./run_app.sh                  监听 0.0.0.0:8080
#   PORT=18080 ./run_app.sh       换端口
#   HOST=127.0.0.1 ./run_app.sh   只监听本机
#   RELOAD=1 ./run_app.sh         开发时改了代码自动重启
#
# 配置写在同目录的 .env 里（从 .env.example 复制），由 server 自己读取。
# 这个脚本不把 .env 当成 shell 脚本执行，所以里面的值可以带空格、逗号和引号。
set -euo pipefail
cd "$(dirname "$0")"

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8080}"
ARGS=(app.app:app --host "$HOST" --port "$PORT" --no-proxy-headers)
if [ "${RELOAD:-}" = "1" ]; then
  ARGS+=(--reload)
fi

# 依次尝试：UVICORN 指定的程序、uv（会按 uv.lock 准备好依赖再启动）、当前环境里已经装好的 uvicorn。
if [ -n "${UVICORN:-}" ]; then
  exec "$UVICORN" "${ARGS[@]}"
elif command -v uv >/dev/null 2>&1; then
  exec uv run --no-dev uvicorn "${ARGS[@]}"
elif command -v uvicorn >/dev/null 2>&1; then
  exec uvicorn "${ARGS[@]}"
else
  echo "错误: 找不到 uv，也找不到 uvicorn。先安装依赖：pip install -r requirements.txt" >&2
  exit 1
fi
