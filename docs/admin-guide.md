# 管理员指南

部署分三步，顺序不能变：先中转服务器，再 Mac Studio，最后验收。每一步末尾都有自检，自检不通过就不要往下走。

## 开始前确认

| 条件 | 怎么确认 |
|---|---|
| Mac Studio 能访问中转服务器的端口 | 在 Mac Studio 上执行 `nc -vz -G 5 <服务器地址> 8080`（服务器装好之后） |
| 成员的 MacBook 能访问中转服务器的端口，公司 Wi-Fi 和 VPN 下都要试 | 成员执行 `scripts/doctor.sh member <中转地址>` |
| 信息安全认可这种转发 | 见 README 的“安全须知”，建议事先说明 |
| 中转服务器是 Linux，带 systemd，能开放一个端口 | — |
| Mac Studio 上的 Blender 主次版本和成员一致 | 自检会自动比较 |

中转服务器只转发流量，不落盘，1–2 核、1–2 GB 内存就够。

## 第 1 步：准备安装包

在一台有 Go 的开发机上：

```bash
make dist
```

把整个仓库（包括 `dist/`）拷到中转服务器和 Mac Studio。

公司网络可能下载不了 Flamenco。在能上网的机器上到 <https://flamenco.blender.org/download/> 下载 macOS arm64 的压缩包，一起拷到 Mac Studio。Flamenco 的 macOS 版不自带 FFmpeg，需要另外安装。

Flamenco 的 macOS 版没有经过 Apple 公证。用浏览器下载的压缩包带有系统的隔离标记，程序一启动就会被系统终止。安装脚本在解压后会去掉 Flamenco 目录的隔离标记，这等于让系统跳过对它的安全检查，请只使用从官网下载的压缩包。

## 第 2 步：中转服务器

```bash
sudo deploy/relay/install.sh --allow 10.20.0.0/16 --listen :8080
```

- `--allow` 填成员所在的网段，多个用逗号分隔，VPN 的网段也要加上。
- 脚本结束时会打印一行 `AGENT_TOKEN="..."`，记下来，下一步要用。这是密钥，不要发到群里。
- 重复运行会保留已有密钥，只更新网段和端口。

自检：

```bash
scripts/doctor.sh relay
```

此时会显示“Mac Studio 没有连接上来”，这是正常的。

### 服务器前面还有网关时

- 网关必须支持 WebSocket 升级。agent 的连接和 Flamenco 面板的实时刷新都依赖它。agent 的连接用 WebSocket 的握手方式建立，但握手之后传输的是原始字节流，不是 WebSocket 帧。会检查帧格式的网关会把它断开，这时要让 Mac Studio 直接访问 relay 的端口。
- 关闭请求体缓冲，放开请求大小和超时限制。工程文件可能有几个 GB。Nginx 对应的是 `proxy_request_buffering off`、`client_max_body_size 0`、`proxy_read_timeout`。
- 网关会改写来源地址，需要在 `/etc/render-relay/relay.env` 里设 `RELAY_TRUST_FORWARDED_FOR=1`，并确认网关会覆盖客户端传来的 `X-Forwarded-For`，否则网段限制可以被伪造绕过。

### 用 HTTPS

在 `/etc/render-relay/relay.env` 里加 `RELAY_TLS_CERT` 和 `RELAY_TLS_KEY` 指向证书和私钥，然后 `sudo systemctl restart render-relay`。Mac Studio 的 `RELAY_URL` 和成员使用的地址都改成 `https://`。

## 第 3 步：Mac Studio

全程使用平时登录这台机器的系统账户，不要用 `sudo`。Blender 的 GPU 设置只对当前账户生效。

1. 安装 Blender，主次版本和成员一致，并安装场景会用到的插件。
2. 打开 Blender 的“偏好设置 → 系统 → Cycles 渲染设备”，选 Metal，勾选 GPU。
3. 填写配置：

```bash
cp deploy/macstudio/studio.env.example deploy/macstudio/studio.env
```

   至少要填 `RELAY_URL` 和 `AGENT_TOKEN`。下载不了 Flamenco 时填 `FLAMENCO_ARCHIVE`；Homebrew 装不了 FFmpeg 时填 `FFMPEG_DIR`。

4. 安装：

```bash
deploy/macstudio/install.sh
```

5. 自检：

```bash
scripts/doctor.sh studio
```

安装脚本做了这些事：安装 Flamenco 和 FFmpeg，创建 `/Users/Shared/flamenco/renders`，生成 Flamenco 配置，并注册五个登录后自动启动的服务。

| 服务 | 作用 |
|---|---|
| `com.ignited.render.manager` | Flamenco Manager，只监听本机 |
| `com.ignited.render.worker` | Flamenco Worker |
| `com.ignited.render.agent` | 连接中转服务器 |
| `com.ignited.render.keepawake` | 阻止系统休眠 |
| `com.ignited.render.cleanup` | 每天 04:00 清理过期渲染结果 |

日志在 `~/Library/Logs/render/`。脚本可以重复运行，已有的 Flamenco 配置文件不会被覆盖。

### 断电重启后自动恢复

这些服务在用户登录后才启动，因为 GPU 渲染需要用户的图形会话。要做到无人值守：

- 在“系统设置 → 用户与群组”里为这个账户打开自动登录。
- FileVault 开启时不能自动登录，重启后需要有人到场解锁。是否关闭 FileVault 请按公司的安全要求决定。

设置好之后请实际重启一次，确认 `scripts/doctor.sh studio` 仍然全部通过。

## 第 4 步：验收

1. 找一名成员在 MacBook 上运行自检，公司 Wi-Fi 和 VPN 下各一次：

```bash
scripts/doctor.sh member http://<中转地址>:8080
```

2. 跑冒烟测试。它会生成一个带贴图的 3 帧场景，提交、等待渲染、取回并核对：

```bash
smoke/run.sh http://<中转地址>:8080
```

3. 确认用的是 GPU：`scripts/doctor.sh studio` 的 GPU 一项应当通过。渲染日志里不会写明用的是哪种设备，所以不能靠日志判断。
4. 按原方案文档第六节，用两个真实项目试跑：两台 MacBook 提交后都合盖，两个任务仍然依次完成；调高优先级后急活能插队；取消自己的任务不影响别人。

冒烟测试的提交脚本模拟的是 Blender 插件的上传和提交过程，已用 Flamenco 3.9.3 验证。换用其他版本的 Flamenco 后，如果它在提交这一步报错，而成员用 Blender 插件能正常提交，说明问题在脚本，不在部署。

## 日常维护

| 要做的事 | 命令 |
|---|---|
| 预览会被清理的渲染结果 | `scripts/cleanup-renders.sh --days 30` |
| 立即清理 | `scripts/cleanup-renders.sh --days 30 --delete` |
| 修改保留天数 | 改 `studio.env` 的 `RETENTION_DAYS`，重跑 `install.sh` |
| 更换密钥 | 改服务器 `/etc/render-relay/relay.env` 的 `RELAY_TOKEN` 并重启服务；改 `studio.env` 的 `AGENT_TOKEN` 并重跑 `install.sh` |
| 调整允许的网段 | `sudo deploy/relay/install.sh --allow <新网段>` |
| 查看中转日志 | `journalctl -u render-relay -f` |
| 卸载 Mac Studio 上的服务 | `deploy/macstudio/uninstall.sh`（不删除渲染结果） |

清理只针对渲染结果目录。Flamenco 保存的工程文件由它自己的回收机制清理，默认保留 31 天，在 `flamenco-manager.yaml` 的 `shaman.garbageCollect` 里调整。

## 常见问题

| 现象 | 先检查什么 |
|---|---|
| 成员打开中转地址显示“渲染机当前没有连接到中转服务器” | Mac Studio 是否开机并已登录；`scripts/doctor.sh studio` |
| 成员收到 403 | 成员所在网段不在 `--allow` 里，VPN 网段容易漏 |
| agent 日志里出现 `relay rejected the token` | 两边的密钥不一致 |
| agent 日志里出现 `cannot reach relay` | Mac Studio 到服务器的网络或端口没有放行 |
| 上传大文件中途失败 | 服务器前面的网关限制了请求大小或时长 |
| 面板能打开但不会自动刷新 | 网关没有放行 WebSocket |
| 任务一直排队 | 面板里 Worker 是否在线；`~/Library/Logs/render/worker.log` |
| 没有生成预览视频 | Mac Studio 上是否有 FFmpeg；输出格式是否为图片 |
