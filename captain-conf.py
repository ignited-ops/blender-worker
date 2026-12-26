# Gunicorn 配置文件（公司 PaaS 的约定）

# 基础配置
daemon = False
chdir = "."
bind = "0.0.0.0:8080"

# 工作进程配置
# 只开一个进程：这是纯转发的异步服务，一个进程足够；blender worker 的连接都挂在进程里，
# 多进程时每个进程要各自等 daemon 连上来（daemon 会自动做到，但刚启动或进程重启的头几秒可能有请求落空）。
workers = 1
timeout = 300
graceful_timeout = 30
worker_class = "uvicorn.workers.UvicornWorker"
keepalive = 75

# 来源地址只由应用按 BW_TRUST_FORWARDED_FOR 判断，不让应用服务器自己解读 X-Forwarded-For。
forwarded_allow_ips = ""

# 日志配置
disable_redirect_access_to_syslog = True
access_log_format = '%(t)s %(h)s %(u)s %(l)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" %(p)s %(L)s %(D)s'
loglevel = "info"
