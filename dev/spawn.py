#!/usr/bin/env python3
"""把一个命令放到后台运行，并把它单独放进一个进程组，这样之后能连同它派生的进程一起停掉。

用法：spawn.py <进程号文件> <日志文件> <工作目录> 命令 [参数...]
"""

import os
import sys

pid_file, log_file, workdir = sys.argv[1:4]
command = sys.argv[4:]

if os.fork() > 0:
    sys.exit(0)  # 父进程立刻返回，调用它的脚本不用等

os.setsid()  # 新的会话和进程组，组号就是当前进程号
with open(pid_file, "w") as fh:
    fh.write(str(os.getpid()))
os.chdir(workdir)
log = os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
null = os.open(os.devnull, os.O_RDONLY)
os.dup2(null, 0)
os.dup2(log, 1)
os.dup2(log, 2)
os.execvp(command[0], command)
