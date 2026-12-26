#!/bin/bash
# 制作镜像前：让平台自带的 gunicorn 配置用异步的 worker。
# 本服务要用到 WebSocket（blender worker 的 daemon 靠它连进来），同步的 worker 不支持。
set -e
set -x

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

CONF=/etc/gunicorn.conf.py
log "Starting pre-image setup..."

ensure() {
    # ensure <匹配已有配置的表达式> <要追加的一行>
    if grep -q "$1" "$CONF" 2>/dev/null; then
        log "already present: $2"
    else
        log "adding: $2"
        echo "$2" >>"$CONF" || { log "ERROR: failed to update $CONF"; exit 1; }
    fi
}

ensure 'worker_class.*UvicornWorker' 'worker_class = "uvicorn.workers.UvicornWorker"'
# 这里的 timeout 是进程心跳的超时，不是单个请求的时长；上传大文件不受它限制。
ensure '^timeout *= *' 'timeout = 300'
# 来源地址只由应用按 BW_TRUST_FORWARDED_FOR 判断。
ensure '^forwarded_allow_ips *= *' 'forwarded_allow_ips = ""'

log "Pre-image setup completed successfully!"
