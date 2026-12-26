# server 的镜像：只有 server 和它对外提供下载的文件，依赖按 uv.lock 里锁定的版本安装。
#
#   docker build -t blender-worker-server .
#   docker run -d --network host --env-file .env blender-worker-server
#
# 配置全部来自环境变量（BW_ALLOW、BW_TOKEN 等，见 .env.example）；端口用 PORT 改，默认 8080。
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.0 /uv /bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /srv/blender-worker

# 先装依赖：只改代码时这一层可以复用
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# server 除了自己的代码，还要提供 daemon、安装脚本、自检脚本和 Skill 的下载
COPY app ./app
COPY daemon ./daemon
COPY deploy ./deploy
COPY scripts ./scripts
COPY skill ./skill

RUN useradd --system --user-group --no-create-home bw
USER bw

ENV PATH="/srv/blender-worker/.venv/bin:$PATH" \
    PORT=8080
EXPOSE 8080

# /healthz 只说明进程在运行，不受 BW_ALLOW 限制
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '8080'), timeout=3)"

# 只开一个进程：blender worker 的名单在进程的内存里，见 README
CMD ["sh", "-c", "exec uvicorn app.app:app --host 0.0.0.0 --port \"$PORT\" --no-proxy-headers"]
