# blender-worker

让团队成员在自己的 MacBook 上把 Blender 渲染任务交给一台 Mac Studio，文件上传完就可以合盖，渲染完再取回成片。

渲染队列用 Blender 官方的 [Flamenco](https://flamenco.blender.org/)。这个仓库解决的是公司网络的问题：MacBook 访问不了 Mac Studio，中转服务器也访问不了 Mac Studio，只有 Mac Studio 能主动访问中转服务器。

## 工作方式

```
MacBook ──HTTP──▶ 中转服务器 (relay) ◀══ Mac Studio 主动建立的连接 ══ Mac Studio
 Blender 插件                                                        agent
 浏览器                                                               ├─ Flamenco Manager + Worker
                                                                      ├─ Blender、FFmpeg
                                                                      └─ 渲染结果目录
```

- **Mac Studio** 上运行 Flamenco 的 Manager 和 Worker，以及本仓库的 `agent`。agent 启动后主动连接中转服务器并保持连接。
- **中转服务器** 上运行本仓库的 `relay`。它把成员的请求顺着 agent 建好的连接转发给 Mac Studio，自己不保存任何文件。
- **成员** 把 Blender 插件的地址填成中转服务器，用法和直连 Flamenco 一样。成片从 `<中转地址>/_renders/` 下载。

agent 只对外暴露两样东西：本机的 Flamenco Manager，和只读的渲染结果目录。Mac Studio 上的其他端口和文件都不能经由中转访问。

## 从哪里开始

| 你是 | 看这里 |
|---|---|
| 管理员，要部署服务器和 Mac Studio | [docs/admin-guide.md](docs/admin-guide.md) |
| 成员，要提交渲染和取回成片 | [docs/member-guide.md](docs/member-guide.md) |
| 想在一台 Mac 上先试一遍 | 下面的“本机联调” |

## 目录

| 路径 | 内容 |
|---|---|
| `cmd/relay`、`cmd/agent` | 转发程序，Go 编写，只用标准库 |
| `deploy/relay` | 中转服务器的安装脚本和 systemd 服务 |
| `deploy/macstudio` | Mac Studio 的安装脚本，注册 launchd 常驻服务 |
| `scripts/doctor.sh` | 自检，分成员、Mac Studio、中转服务器三种角色 |
| `scripts/fetch-renders.sh` | 成员取回成片，支持断点续传 |
| `scripts/cleanup-renders.sh` | 清理过期渲染结果 |
| `blender/preflight.py` | 提交前检查，在 Blender 里运行 |
| `smoke/` | 3 帧冒烟测试：提交、渲染、合成、取回 |
| `dev/` | 本机联调脚本 |

## 构建和测试

需要 Go 1.22 或更新版本，没有第三方依赖。

```bash
make test
```

```bash
make dist
```

`make dist` 生成 `dist/relay-linux-amd64`、`dist/relay-linux-arm64` 和 `dist/agent-darwin-arm64`。部署时把整个仓库连同 `dist/` 拷到目标机器，目标机器不需要安装 Go。

## 本机联调

在一台 Mac 上同时扮演中转服务器和 Mac Studio，全部只监听 `127.0.0.1`，文件都放在仓库的 `.local/` 里。

1. 下载 Flamenco 的 macOS arm64 压缩包，解压到 `.local/flamenco/`，使 `.local/flamenco/flamenco-manager` 存在。然后执行 `xattr -dr com.apple.quarantine .local/flamenco` 去掉隔离标记，否则程序会被系统终止。
2. 安装 FFmpeg（`brew install ffmpeg`）。
3. 启动、自检、跑冒烟测试：

```bash
dev/local-up.sh
```

```bash
scripts/doctor.sh member http://127.0.0.1:18080
```

```bash
RENDER_ROOT="$PWD/.local/storage/renders" smoke/run.sh http://127.0.0.1:18080
```

```bash
dev/local-down.sh
```

没有 Flamenco 时 `dev/local-up.sh` 只启动 relay 和 agent，可以验证转发和下载页面。

## 验证状态

| 内容 | 状态 |
|---|---|
| relay 和 agent 的转发：200 MB 上传、并发、流式响应、WebSocket 升级、断线重连、密钥和网段校验 | 已由 `make test` 验证 |
| 下载页面、zip 打包、断点续传、取回脚本、清理脚本 | 已在本机验证 |
| Mac Studio 安装脚本：以 launchd 常驻服务运行真实 Flamenco，自检全部通过，冒烟测试通过，Manager 被强制终止后自动重启 | 已在本机验证 |
| 提交前检查、冒烟场景生成 | 已用 Blender 5.3.1 验证 |
| 真实 Flamenco 3.9.3 经由 relay 和 agent：插件式上传（Shaman）、提交、排队、Cycles Metal GPU 渲染 3 帧、取回 | 已在本机验证 |
| 安装脚本生成的 Flamenco 配置文件 | 已用 Flamenco 3.9.3 验证，无警告 |
| FFmpeg 合成预览视频，并通过下载页面取回 | 已在本机验证（FFmpeg 9.0） |
| 安装脚本里的 Flamenco 下载地址 | **未验证**，公司网络访问不了官网；下载失败时用 `FLAMENCO_ARCHIVE` 指定本地压缩包 |
| 中转服务器的安装脚本和 systemd 服务 |
| `deploy/macstudio` | Mac Studio 的安装脚本，注册 launchd 常驻服务 |
| `scripts/doctor.sh` | 自检，分成员、Mac Studio、中转服务器三种角色 |
| `scripts/fetch-renders.sh` | 成员取回成片，支持断点续传 |
| `scripts/cleanup-renders.sh` | 清理过期渲染结果 |
| `blender/preflight.py` | 提交前检查，在 Blender 里运行 |
| `smoke/` | 3 帧冒烟测试：提交、渲染、合成、取回 |
| `dev/` | 本机联调脚本 |

## 构建和测试

需要 Go 1.22 或更新版本，没有第三方依赖。

```bash
make test
```

```bash
make dist
```

`make dist` 生成 `dist/relay-linux-amd64`、`dist/relay-linux-arm64` 和 `dist/agent-darwin-arm64`。部署时把整个仓库连同 `dist/` 拷到目标机器，目标机器不需要安装 Go。

## 本机联调

在一台 Mac 上同时扮演中转服务器和 Mac Studio，全部只监听 `127.0.0.1`，文件都放在仓库的 `.local/` 里。

1. 下载 Flamenco 的 macOS arm64 压缩包，解压到 `.local/flamenco/`，使 `.local/flamenco/flamenco-manager` 存在。然后执行 `xattr -dr com.apple.quarantine .local/flamenco` 去掉隔离标记，否则程序会被系统终止。
2. 安装 FFmpeg（`brew install ffmpeg`）。
3. 启动、自检、跑冒烟测试：

```bash
dev/local-up.sh
```

```bash
scripts/doctor.sh member http://127.0.0.1:18080
```

```bash
RENDER_ROOT="$PWD/.local/storage/renders" smoke/run.sh http://127.0.0.1:18080
```

```bash
dev/local-down.sh
```

没有 Flamenco 时 `dev/local-up.sh` 只启动 relay 和 agent，可以验证转发和下载页面。

## 验证状态

| 内容 | 状态 |
|---|---|
| relay 和 agent 的转发：200 MB 上传、并发、流式响应、WebSocket 升级、断线重连、密钥和网段校验 | 已由 `make test` 验证 |
| 下载页面、zip 打包、断点续传、取回脚本、清理脚本 | 已在本机验证 |
| Mac Studio 安装脚本和 launchd 服务注册、自检脚本 | 已在本机验证（服务注册用的是替身 Flamenco 程序） |
| 提交前检查、冒烟场景生成 | 已用 Blender 5.3.1 验证 |
| 生成的 Flamenco 配置文件、`smoke/submit.py` 对 Flamenco 接口的调用 | **未用真实 Flamenco 验证**，按官方文档和接口约定编写 |
| 中转服务器的安装脚本（Linux、systemd） | **未在真实服务器上运行过** |
| 真实公司网络下的连通、网关对大文件和长连接的限制 | **未验证**，部署后用 `scripts/doctor.sh` 和 `smoke/run.sh` 实测 |

## 安全须知

Flamenco 没有登录机制，并且会执行 `.blend` 文件里自带的脚本。能访问中转服务器端口的人，等于能在 Mac Studio 上运行任意代码。

- relay 必须用 `--allow` 指定成员所在网段，不指定就拒绝启动。只填团队的网段。
- 成员之间能看到并操作彼此的任务，只适合互相信任的成员使用。
- 不要提交来源不明的 `.blend` 文件。
- agent 连接 relay 需要密钥。密钥保存在两台机器的配置文件里，不要提交到仓库或发到群里。
