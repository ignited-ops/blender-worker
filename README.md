# blender-worker

[![CI](https://github.com/ignited-ops/blender-worker/actions/workflows/ci.yml/badge.svg)](https://github.com/ignited-ops/blender-worker/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

团队成员（或者替他们干活的 AI agent）在自己的机器上提交 Blender 渲染任务，交给共用的渲染机去渲染。文件传完就可以关机，渲染完再取回结果。

渲染队列用的是 Blender 官方的 [Flamenco](https://flamenco.blender.org/)。这个仓库解决一种常见的网络限制：提交任务的机器访问不了渲染机，服务器也访问不了它，只有渲染机能主动往外连。

## 三个角色

| 名称 | 是什么 | 上面运行什么 |
|---|---|---|
| **blender worker** | 负责渲染的机器，可以有多台 | Blender、Flamenco（Manager 和 Worker）、本仓库的 daemon |
| **agent worker** | 提交渲染任务的一方：成员自己的机器，或者替成员干活的 AI agent | 给 agent 用的 Skill（一个只用 Python 标准库的脚本）；或者 Blender 里的 Flamenco 插件 |
| **server** | 双方都访问得到的一个服务 | 本仓库的 Python 服务。只转发，不保存文件，不需要数据库 |

```
agent worker ──HTTP──▶ server ◀══ blender worker 主动建立并保持的连接 ══ blender worker
Skill 或 Blender 插件     只转发                                          daemon → 本机的 Flamenco → Blender
                          不保存文件                                      工程文件和渲染结果都在这里
```

blender worker 上的 daemon 启动后主动连到 server，并一直保持连接。agent worker 的请求到了 server，就顺着这些连接送到 blender worker 上的 Flamenco。

这一版只做两件事：

1. **看板**。daemon 带着加入口令连上 server，这台 blender worker 就自动出现在看板上，不用事先登记。看板上能看到每一台是否在线、正在渲染和排队的任务以及进度。
2. **给 agent 的 Skill**。agent 装上之后，用一条命令把 Blender 工程交给 blender worker 渲染、查进度、取回结果。有多台 blender worker 时，它会带着推荐问用户用哪一台。

## 启动这套服务要做什么

| 步骤 | 在哪里做 | 做什么 |
|---|---|---|
| [第 1 步](#第-1-步启动-server) | server | 填两项配置（允许访问的网段、加入口令），启动服务 |
| [第 2 步](#第-2-步在-blender-worker-上启动-daemon) | 每台 blender worker | 运行一次安装脚本。它装好 Flamenco，启动 daemon，并把它们注册成开机后自动运行 |
| [第 3 步](#第-3-步agent-worker-提交任务) | 每个 agent worker | 运行一行命令装上 Skill；或者把地址填进 Blender 插件 |

顺序不能换：daemon 要连 server，所以 server 先起来。每一步末尾都有自检命令，自检没通过就先别往下走。

三步做完之后，这些地址就能用了（`<server 地址>` 是第 1 步里 server 的地址，例如 `http://render.example.internal`）：

| 要做什么 | 地址 |
|---|---|
| 看每台 blender worker 和任务进度 | `http://<server 地址>/_relay/` |
| 往某一台 blender worker 提交任务（Blender 插件里填的 Manager URL） | `http://<server 地址>/w/<名字>` |
| 打开某一台的 Flamenco 界面 | `http://<server 地址>/_native/<名字>/` |
| 浏览和下载某一台上的渲染结果 | `http://<server 地址>/w/<名字>/_renders/` |

`<名字>` 是那台 blender worker 的名字，在第 2 步里起，看板上也列着。

想先在一台机器上试一遍，看[本机联调](#本机联调)。

## 第 1 步：启动 server

需要 Python 3.11 或以上（在 3.12 和 3.13 上测试过），以及 [uv](https://docs.astral.sh/uv/)。没有 uv 时用 `pip install .` 装依赖也可以。

server 只转发流量，不存文件，也不用数据库，1–2 核、1–2 GB 内存就够。

### 最简单的启动方式

```bash
git clone https://github.com/ignited-ops/blender-worker.git
cd blender-worker
cp .env.example .env
```

编辑 `.env`，只有两项必须改：

| 配置 | 填什么 |
|---|---|
| `BW_ALLOW` | 允许访问的网段，逗号分隔，例如 `10.20.0.0/16, 10.30.0.0/16`。VPN 的网段也要加上。**不填时所有请求都会被拒绝** |
| `BW_TOKEN` | 加入口令，至少 16 个字符，用 `openssl rand -hex 24` 生成。每台 blender worker 的 daemon 都用它连进来 |

然后启动：

```bash
./run_app.sh
```

默认监听 `0.0.0.0:8080`。换端口用 `PORT=18080 ./run_app.sh`。

### 用 Docker 部署

仓库根目录有一个 `Dockerfile`。镜像里只有 server 和它对外提供下载的文件（daemon、安装脚本、自检脚本、Skill），依赖按 `uv.lock` 里锁定的版本安装。

```bash
docker build -t blender-worker-server .
docker run -d --name blender-worker-server --restart unless-stopped \
  --network host --env-file .env blender-worker-server
```

容器里的配置全部来自环境变量，上面用 `--env-file .env` 把同一份 `.env` 交给 Docker，至少要有 `BW_ALLOW` 和 `BW_TOKEN`。Docker 会原样读取每一行等号后面的内容，不会去掉引号，所以这份 `.env` 里的值不要加引号。换端口加 `-e PORT=18080`。

有三点要注意：

- **只开一个容器。** blender worker 的名单放在 server 进程的内存里，每个进程各有一份。开多个进程或多个实例时转发仍然能用（daemon 会给每一个都建好连接），但刚扩容或其中一个刚重启时，各自看到的名单可能短暂不一致，看板和选机结果会跟着跳。一个进程足够承担转发。
- **server 看到的来源地址要是真实的。** 谁能访问，全靠 `BW_ALLOW` 按来源地址判断。上面用的是 `--network host`（Linux 上可用），server 看到的就是访问者的地址。改用端口映射（`-p 8080:8080`）时，在 Docker Desktop、rootless 模式等环境里，来源地址可能变成 Docker 自己的地址，网段限制就不起作用了。拒绝访问的提示里会写出 server 看到的地址，可以用它来确认；不对的话，在前面放一层反向代理，并设置 `BW_TRUST_FORWARDED_FOR`。
- **前面的网关要支持 WebSocket**，并且不能限制请求体大小和时长。详见[网关和 HTTPS](#网关和-https)。

存活探测用 `GET /healthz`：它只回答 `OK`，不受 `BW_ALLOW` 限制，适合给负载均衡和容器平台用。镜像里已经配好了 `HEALTHCHECK`。

CI 每次都会构建这个镜像、启动容器并检查 `/healthz`。上面这条带 `--network host` 和 `--env-file` 的启动命令，以及让 blender worker 连上容器里的 server，还没有实际试过，见[验证情况](#验证情况)。

### server 重启会怎样

server 不保存任何数据。重启之后名单是空的，各台 daemon 会在几秒内自己重新连上来，名单随之恢复，不需要人工操作。启动后的头一分钟里，如果请求到的那台还没连回来，server 会先等几秒再回答，所以正在进行的上传最多失败重试一次。

任务、工程文件和渲染结果都在 blender worker 上，不受 server 重启影响。

### 确认 server 起来了

在 server 上运行：

```bash
scripts/doctor.sh server http://127.0.0.1:8080
```

这时会提示“还没有 blender worker 连上来”，是正常的，做完第 2 步就好了。

在允许的网段里用浏览器打开 `http://<server 地址>/_relay/`，能看到看板。页面下半部分给出了第 2 步和第 3 步要用的命令，地址已经填好。

### 网关和 HTTPS

server 前面有网关或反向代理时：

- 网关必须支持 WebSocket。daemon 的连接和 Flamenco 界面的实时刷新都靠它。
- 不要缓冲请求体，放开请求大小和时长的限制。工程文件可能有几个 GB。Nginx 对应的是 `proxy_request_buffering off`、`client_max_body_size 0` 和足够长的 `proxy_read_timeout`。
- 网关会改写来源地址，所以要设 `BW_TRUST_FORWARDED_FOR`，值是 server 前面可信代理的层数（一层网关就填 `1`）。同时确认网关会覆盖客户端自己带来的 `X-Forwarded-For`，否则网段限制可以被伪造绕过。
- 设 `BW_PUBLIC_URL` 为大家实际访问的地址，例如 `https://render.example.internal`。页面上给出的地址、安装命令和 Skill 里记的地址用的都是它。

server 自己不处理证书，HTTPS 由网关提供。证书由内部 CA 签发时，blender worker 上要多做一步，见[用 HTTPS 时](#用-https-时)。

## 第 2 步：在 blender worker 上启动 daemon

### 准备

| 需要 | 说明 |
|---|---|
| macOS | 安装脚本只支持 macOS。其他系统见[手动启动 daemon](#手动启动-daemon) |
| Blender | 主次版本（例如 5.3）要和提交任务的人保存工程用的一致 |
| FFmpeg | Flamenco 用它把图片序列合成预览视频。`brew install ffmpeg`，或者下载一份现成的，用 `BW_FFMPEG_DIR` 指向它所在的目录 |
| Flamenco 安装包 | 脚本会从官网下载。所在的网络下载不了时，在能上网的机器上到 <https://flamenco.blender.org/download/> 下载 macOS 版压缩包，拷过来，用 `BW_FLAMENCO_ARCHIVE` 指向它 |
| Python 3.9 或以上 | 系统自带的就行（要装过 Xcode 命令行工具）。没有时脚本会用 Blender 自带的 Python |
| 访问得到 server | `curl -I http://<server 地址>/healthz` 返回 200 |
| 加入口令 | 就是 server 上配置的 `BW_TOKEN`，向部署 server 的人要 |

用平时登录这台机器的系统账户操作，不要用 `sudo`：Blender 的 GPU 设置只对当前账户生效。

### 安装

```bash
curl -fsSL http://<server 地址>/_dl/install.sh -o bw-install.sh
BW_SERVER_URL=http://<server 地址> BW_TOKEN=<加入口令> BW_WORKER_NAME=render-01 bash bw-install.sh
```

Flamenco 要用手动下载的安装包时，再加上 `BW_FLAMENCO_ARCHIVE=~/Downloads/flamenco-3.9.3-macos-arm64.tar.gz`。

不想把口令写在命令行里，可以下载 `http://<server 地址>/_dl/daemon.env.example`，改名为 `daemon.env` 填好，和 `bw-install.sh` 放在同一个目录，然后直接运行 `bash bw-install.sh`。全部配置项的说明都在那个文件里。

脚本可以重复运行。已经装好的部分会跳过，已有的 Flamenco 配置不会被覆盖；不带任何参数重新运行时沿用上一次的配置。安装目录里会留一份安装脚本，以后要改配置时，改完 `~/blender-worker/daemon.env` 运行 `bash ~/blender-worker/install.sh` 就行。

### 名字和地址

不用在 server 上登记。daemon 带着加入口令连上去，这台机器就出现在看板上；断开后显示为离线，离线满 24 小时从看板上去掉。

`BW_WORKER_NAME` 是这台的名字，不填时取这台机器的名字。它决定提交任务用的地址 `http://<server 地址>/w/<名字>`：

- 名字里的英文字母（转成小写）、数字和连字符原样用在地址里，其他字符换成连字符。`Render 01` 的地址是 `/w/render-01`。
- 名字里有中文时，地址会带一小段校验码（例如 `/w/03-1f2c`），不好记。建议直接起成 `render-01` 这样。
- 同一个 server 上不能重名。一台在线时，另一台机器用同样的名字连不上，它的 daemon 日志里会写明原因，看板上也会出现一条提示。给它换个名字重新运行安装脚本即可。

### 安装脚本做了什么

1. 检查 Blender 和 FFmpeg，选一个可用的 Python。
2. 把 Flamenco 装到 `~/blender-worker/flamenco`，生成它的配置：Manager 只监听本机 `127.0.0.1:8080`，开启文件上传（Shaman）。
3. 创建 `/Users/Shared/flamenco`。工程文件在它下面的 `jobs`，渲染结果在 `renders`。
4. 把 daemon 装到 `~/blender-worker`，配置写在 `~/blender-worker/daemon.env`，只有自己能读。
5. 注册下面四个常驻服务并启动。它们在登录后自动启动，崩溃后自动重启。
6. 运行一遍自检，把结果打印出来。

| 服务 | 作用 |
|---|---|
| `com.ignited.blender-worker.manager` | Flamenco Manager，管理任务队列 |
| `com.ignited.blender-worker.worker` | Flamenco Worker，调用 Blender 渲染 |
| `com.ignited.blender-worker.daemon` | 连接 server，转发请求，提供渲染结果下载，定期清理过期结果；本机的 Flamenco Worker 被标成 error 时自动请求唤醒 |
| `com.ignited.blender-worker.keepawake` | 阻止系统休眠 |

日志在 `~/Library/Logs/blender-worker/`，每个服务一个文件。日志不会自动轮转，隔一段时间需要手动清理。

**关于 Flamenco 的隔离标记。** Flamenco 的 macOS 版没有经过 Apple 公证。用浏览器下载的压缩包带着系统的“隔离”标记，程序一启动就会被系统终止。安装脚本遇到这种情况会当面问你是否去掉标记，回答 `y` 才继续；设 `BW_TRUST_FLAMENCO=1` 可以跳过询问。去掉标记等于让系统不再检查这个程序，所以只对从官网下载的安装包这样做。设了 `BW_FLAMENCO_SHA256` 时，脚本会先核对压缩包，不一致就不安装。

### 装完后要手动做的两件事

1. 打开 Blender → 偏好设置 → 系统 → Cycles 渲染设备，选 Metal 并勾选 GPU。
2. 系统设置 → 用户与群组，把“自动登录”设为当前账户。这些服务在登录之后才启动（GPU 渲染需要图形会话），设了自动登录，断电重启后才能自己恢复。开着 FileVault 时不能自动登录，重启后要有人到场解锁；是否关闭 FileVault 按你所在组织的安全要求决定。

设好后实际重启一次，确认自检仍然全部通过。

### 确认 blender worker 正常

```bash
bash ~/blender-worker/doctor.sh blender-worker
```

它会检查四个常驻服务、Blender、GPU、FFmpeg、Flamenco、磁盘空间和到 server 的连接，每一项没通过时都会说明下一步怎么办。

只想查这台机器和连接、不看常驻服务，用 daemon 自带的检查：

```bash
python3 ~/blender-worker/bw_daemon.py check --env-file ~/blender-worker/daemon.env
```

然后打开看板 `http://<server 地址>/_relay/`，确认这一台出现在表里并显示为在线。

### 手动启动 daemon

不用安装脚本时（已经有一套在运行的 Flamenco，或者不是 macOS），自己启动 daemon 就行。daemon 只有一个文件，只依赖 Python 标准库：

```bash
curl -fsSL http://<server 地址>/_dl/bw_daemon.py -o bw_daemon.py
BW_SERVER_URL=http://<server 地址> BW_TOKEN=<加入口令> BW_WORKER_NAME=render-01 python3 bw_daemon.py run
```

配置也可以写在文件里，用 `python3 bw_daemon.py run --env-file daemon.env` 启动。

这种方式下，本机的 Flamenco 要自己保证三点：

- Manager 只监听本机（配置里 `listen: 127.0.0.1:8080`）。Flamenco 没有登录机制，不要让它直接暴露在网络上。
- 开启 Shaman（`shaman: enabled: true`）。agent worker 和 blender worker 没有共享目录，工程文件靠它上传。
- 端口不是 8080 时设 `BW_FLAMENCO_URL`；渲染结果不在 `/Users/Shared/flamenco/renders` 时设 `BW_RENDERS_DIR`。

daemon 断线后会自动重连，server 重启也不需要动它。要让它开机自启，需要自己用系统的服务管理工具注册。

### 用 HTTPS 时

server 的地址是 `https://`，并且证书由内部 CA 签发时，daemon 需要这个 CA 的证书才能校验。把 CA 证书导出成 PEM 文件放在 blender worker 上，安装时加上：

```bash
BW_CA_FILE=/Users/Shared/company-ca.pem
```

证书校验没通过时，daemon 的日志和自检会直接提示用 `BW_CA_FILE`。`BW_TLS_INSECURE=1` 会关闭校验，只在排查问题时临时使用。

## 第 3 步：agent worker 提交任务

有两种方式，可以同时用：

| 方式 | 适合谁 | agent worker 上需要什么 |
|---|---|---|
| [Skill](#让-ai-agent-提交skill) | AI agent，或者习惯命令行的人 | Python 3.9 或以上。装了 Blender 时会先用它检查工程 |
| [Blender 插件](#用-blender-插件提交) | 习惯在 Blender 界面里操作的人 | Blender |

两种方式都不需要在 agent worker 上安装 FFmpeg 或 Flamenco。

先自检一次（办公网络和 VPN 下各跑一次）：

```bash
curl -fsSL http://<server 地址>/_dl/doctor.sh -o doctor.sh
bash doctor.sh agent-worker http://<server 地址>
```

它检查能不能访问 server、每台 blender worker 是否在线、整条链路是否通，以及本机 Blender 的主次版本和哪几台一致。

### 让 AI agent 提交（Skill）

在 agent 所在的机器上运行一行命令：

```bash
curl -fsSL http://<server 地址>/_dl/install-skill.sh | bash
```

它把 Skill 装到 `~/.claude/skills/blender-render`（Claude Code 读取 Skill 的目录），server 的地址已经写在里面，不用再配置。agent 的 Skill 目录在别处时用 `BW_SKILLS_DIR` 指定：

```bash
curl -fsSL http://<server 地址>/_dl/install-skill.sh | BW_SKILLS_DIR=~/my-agent/skills bash
```

再运行一次就是升级。Skill 里没有口令，只有一份说明（`SKILL.md`）和两个只用 Python 标准库的脚本。

装好之后直接对 agent 说话就行。Skill 的说明要求 agent：只要是渲染 Blender 工程，就提交给渲染机，不在本机用 Blender 命令行（`blender -b`）渲染；只有你明确要求在本机渲染，或者渲染服务用不了并且你同意时才例外。

| 对 agent 说 | 它会做什么 |
|---|---|
| “把 `~/projects/开场动画/shot01.blend` 渲染一下” | 检查工程，选一台 blender worker，上传工程所在的目录，提交任务，告诉你任务编号和看板地址 |
| “渲染到哪了” | 报告那个任务的状态和百分比；失败时附上失败日志的最后几行 |
| “把渲染结果拿回来，放到桌面的 renders 目录” | 把图片序列和预览视频下载到本机，已经下载过的会跳过 |
| “现在有哪些渲染机可以用” | 列出每台 blender worker 的状态、Blender 版本、排队情况和推荐的那一台 |

**有多台 blender worker 时怎么选。** 规则写在 Skill 里，agent 照着做：

- 只有一台能接任务时直接用它，不问。
- 有多台时，脚本列出每一台的状态并给出推荐，agent 把这份清单和推荐理由告诉用户，问用哪一台。用户说“都可以”“你定”时用推荐的那一台。用户在这次对话里已经指定过的，不再重复问。
- 推荐的依据依次是：Blender 的主次版本和工程文件一致的优先；其次是排队和在渲染的任务最少的；再相同时按名字取第一台。
- blender worker 上的 Blender 比保存工程的版本旧时，不会提交到那一台。

选机发生在上传之前。问完再重新运行时，刚做过的工程检查不会重做。

**提交前检查。** 本机装了 Blender 时，脚本先用它打开工程检查一遍：有没有丢失的贴图、有没有放在工程目录之外的文件、模拟有没有烘焙、输出格式是不是图片等。有错误时不会提交，agent 会把问题告诉你。帧范围、输出格式和帧率也是这时从工程里读出来的。本机没有 Blender 时跳过检查，这时要告诉 agent 渲染哪些帧。

**上传的是什么。** `.blend` 所在的整个目录。贴图、缓存等外部文件要放在这个目录里，并且用相对路径引用。工程直接放在桌面、下载目录这类地方，或者目录特别大时，脚本会先停下来让 agent 和你确认。同一个工程再次提交时只上传改过的文件。

#### 直接运行脚本

人也可以直接用 Skill 里的脚本，或者只下载脚本本身：

```bash
curl -fsSL http://<server 地址>/_dl/render.py -o render.py
curl -fsSL http://<server 地址>/_dl/preflight.py -o preflight.py      # 提交前检查用，和 render.py 放在同一个目录
export BW_SERVER=http://<server 地址>

python3 render.py workers                               # 有哪些 blender worker，推荐哪一台
python3 render.py check 文件.blend                      # 只检查，不上传
python3 render.py submit 文件.blend --frames 1-240      # 提交；有多台时会停下来让你选
python3 render.py submit 文件.blend --worker render-01  # 指定一台；--worker auto 表示用推荐的
python3 render.py status                                # 所有任务的进度
python3 render.py status render-01/<任务编号>           # 一个任务的进度
python3 render.py fetch render-01/<任务编号> ~/Desktop/renders
```

每个命令都可以加 `--json`，这时标准输出只有一段 JSON。退出码：`0` 成功，`1` 失败，`2` 用法不对，`3` 有多台 blender worker 需要先选一台。全部选项见 `python3 render.py <命令> --help`。

用 Skill 安装的那一份时不用设 `BW_SERVER`，脚本在 `~/.claude/skills/blender-render/scripts/render.py`。

### 用 Blender 插件提交

一次性配置：

1. 在看板 `http://<server 地址>/_relay/` 上选一台 blender worker，记下它的提交地址 `http://<server 地址>/w/<名字>`。下文把它写作 `<地址>`。
2. 浏览器打开 `<地址>/flamenco-addon.zip`，下载 Flamenco 的 Blender 插件。
3. 在 Blender 里打开“编辑 → 偏好设置 → 插件”，选择从磁盘安装，选中刚下载的文件并启用。
4. 在插件设置的 Manager URL 里填 `<地址>`，点旁边的刷新按钮，显示 `… version 3.9.3 found` 就是连上了。

只有一台 blender worker 时，`<地址>` 也可以直接写 `http://<server 地址>`；有多台时必须带上 `/w/<名字>`。

提交前检查：

1. 保存 `.blend` 文件。
2. 执行“文件 → 外部数据 → Report Missing Files”，确认没有丢失的贴图或素材。
3. 执行“文件 → 外部数据 → Make Paths Relative”，再保存一次。
4. 布料、流体、粒子等模拟先烘焙，缓存和工程放在一起。
5. 使用 Cycles 时，把渲染设备设为“GPU 计算”。
6. 输出格式用 PNG、OpenEXR 等图片格式，不要直接输出视频。预览视频由 blender worker 自动合成。

这几项可以用上一节的 `python3 render.py check 文件.blend` 一次查完。

提交：

1. 在“输出”属性里找到 Flamenco 面板，任务类型选 Simple Blender Render。
2. 填写设置：

| 设置 | 怎么填 |
|---|---|
| Frames | 要渲染的帧范围，例如 `1-240`。第一次提交先用 `1-3` 试渲 |
| Chunk Size | 每组渲染多少帧，建议先用 10 |
| Render Output Root | `/Users/Shared/flamenco/renders/你的名字`。这是 blender worker 上的路径，不要填自己机器上的目录。那台的渲染结果目录不是默认位置时，打开看板上它的“自检”链接，`renders_dir` 就是 |
| Priority | 一般保持默认。急活再调高，并提前和其他人说一声 |

3. 点 Submit to Flamenco，等文件上传完成。
4. 上传完成后就可以关机。

第一次提交一个工程要上传全部素材，会比较慢。之后再提交同一个工程，只上传改过的文件。

## 看板

### server 自带的看板

浏览器打开 `http://<server 地址>/_relay/`，每 10 秒自动刷新。不需要登录，在 `BW_ALLOW` 放行的网段里都能看。

| 列 | 内容 |
|---|---|
| blender worker | 名字、Blender 版本、渲染设备 |
| 状态 | 离线、空闲、排队中、渲染中，或者出了什么问题（例如本机的 Flamenco 没有起来） |
| 任务和进度 | 正在渲染和排队的任务：任务名、提交人、进度条和百分比。点任务名打开它在 Flamenco 界面里的详情 |
| 提交地址 | 这一台的 `http://<server 地址>/w/<名字>` |
| 入口 | 这一台的 Flamenco 界面、渲染结果目录、自检 |

看板只用来看。暂停、取消、调优先级、看日志和渲染画面，在那一台的 Flamenco 界面里做（“入口”列里的链接，或者 `http://<server 地址>/_native/<名字>/`）。

### 可选：单独部署的看板前端

`web/` 里是一个用 TypeScript 和 [Next.js](https://nextjs.org/) 写的看板页面，内容和上面那一页相同，样式更完整。它是附加的：不部署它，或者它出了问题，都不影响提交、渲染和 server 自带的看板。

它由浏览器直接读取 server 的看板数据。前端和 server 不在同一个地址时，要在 server 上设 `BW_BOARD_ORIGINS` 为前端的访问地址，否则浏览器读不到数据。

```bash
cd web
npm ci
npm run build
PORT=3000 BW_API_BASE=http://<server 地址> npm run start
```

构建、配置和运行的细节见 [web/README.md](web/README.md)。前端用 `https://` 访问时，server 也必须是 `https://`，否则浏览器会拦截请求。

### 看板数据接口

要自己做展示或者接到别的系统里时，可以直接读这两个只读接口（受 `BW_ALLOW` 限制）：

| 接口 | 返回什么 |
|---|---|
| `GET /api/board/v1/board` | 所有 blender worker 的状态、任务和进度，以及现在推荐提交到哪一台。加 `?blender=5.3` 时按这个 Blender 版本推荐 |
| `GET /api/board/v1/workers/<名字>/jobs/<任务编号>` | 一个任务的状态、进度和结果地址 |

Skill 里的脚本用的也是它们。

## 取回结果

渲染结果保存在 blender worker 上，不会自动传回来。

- **让 agent 取**：对它说“把渲染结果拿回来”。对应的命令是 `python3 render.py fetch <名字>/<任务编号> <本机目录>`，加 `--video-only` 只取预览视频。中断后重新运行会跳过已经下载的文件。
- **用浏览器**：打开 `http://<server 地址>/w/<名字>/_renders/`，进入自己的目录，点文件下载，或者点“打包下载这个目录”。看板上每一台的“渲染结果”链接就是这个地址。

用 Skill 提交的任务，结果在 `<提交人>/<任务名>/<提交时间>/` 下面。

取回后检查首帧、中间帧和末帧，确认贴图、材质和物体位置都正确。

自动合成的视频只用于预览。交付有画质或格式要求时，取回图片序列重新编码。

blender worker 的空间是共用的，渲染结果默认保留 30 天后自动清理。重要的结果及时取回，另行归档。

## 配置一览

### server

写在 `.env` 里，或者填到环境变量里。

| 配置 | 默认值 | 说明 |
|---|---|---|
| `BW_ALLOW` | 空，拒绝所有请求 | 允许访问的网段，逗号或空格分隔 |
| `BW_TOKEN` | 空，任何 blender worker 都连不上 | 加入口令，至少 16 个字符 |
| `BW_PUBLIC_URL` | 按请求推断 | 大家访问 server 用的地址 |
| `BW_TRUST_FORWARDED_FOR` | `0` | server 前面可信代理的层数 |
| `BW_BOARD_ORIGINS` | 空 | 单独部署的看板前端的地址，逗号分隔 |
| `BW_OFFLINE_KEEP_HOURS` | `24` | 一台 blender worker 离线多久之后从看板上去掉 |
| `BW_SETTLE_SECONDS` | `60` | server 启动后的这段时间里，请求会稍等还没有重新连上来的 blender worker |
| `BW_TUNNEL_WAIT_SECONDS` | `5` | 暂时没有可用连接时，请求最多等多久 |
| `BW_UPSTREAM_READ_TIMEOUT_SECONDS` | `300` | 等 blender worker 返回数据的最长时间 |
| `BW_ENVIRONMENT` | `local` | 运行环境的名字，只用于展示和日志 |

### blender worker 上的 daemon

写在 `daemon.env` 里，或者用同名环境变量、命令行参数给出。优先级：命令行参数 > 环境变量 > 配置文件。

| 配置 | 默认值 | 说明 |
|---|---|---|
| `BW_SERVER_URL` | 必填 | server 的地址 |
| `BW_TOKEN` | 必填 | 加入口令，和 server 上的 `BW_TOKEN` 相同。也可以用 `BW_TOKEN_FILE` 指向存口令的文件 |
| `BW_WORKER_NAME` | 这台机器的名字 | 这台的名字，决定它的地址 `/w/<名字>`，同一个 server 上不能重名 |
| `BW_FLAMENCO_URL` | `http://127.0.0.1:8080` | 本机 Flamenco Manager 的地址 |
| `BW_RENDERS_DIR` | `/Users/Shared/flamenco/renders` | 渲染结果目录 |
| `BW_BLENDER_BIN` | 自动查找 | Blender 可执行文件 |
| `BW_CONNS` | `4` | 在 server 的每个实例上保持几条待命连接。同时上传、下载的人多时调大 |
| `BW_RETENTION_DAYS` | `0`，安装脚本填 `30` | 渲染结果保留天数，`0` 表示不自动清理 |
| `BW_ID_FILE` | 配置文件旁边的 `daemon-id` | 这台机器的编号存在哪里。server 靠它分辨“同一台重连”和“另一台重名”。把整个安装目录拷到另一台机器上用时，要删掉这个文件 |
| `BW_CA_FILE` | 空 | 校验 server 证书用的 CA 证书（PEM） |
| `BW_TLS_INSECURE` | 空 | 设为 `1` 时不校验 server 的证书 |

只有安装脚本用的配置（Flamenco 的版本和安装包、FFmpeg 的位置、安装目录、端口等）见 `deploy/blender-worker/daemon.env.example`。

### agent worker 上的脚本

| 配置 | 默认值 | 说明 |
|---|---|---|
| `BW_SERVER` | Skill 目录里 `server.json` 记的地址 | server 的地址。命令行的 `--server` 优先 |
| `BLENDER_BIN` | 自动查找 | 本机的 Blender，用来做提交前检查。设为 `none` 表示不检查 |
| `BW_MEMBER` | 本机的用户名 | 提交人，决定渲染结果放在哪个子目录。命令行的 `--member` 优先 |
| `BW_SKILLS_DIR` | `~/.claude/skills` | 只有安装 Skill 的那一行命令用：Skill 装到哪个目录下 |

### 看板前端

| 配置 | 默认值 | 说明 |
|---|---|---|
| `BW_API_BASE` | 空，和前端同一个地址 | server 的地址，浏览器直接访问它 |
| `BW_BASE_PATH` | 空 | 页面的访问前缀，例如 `/board`。构建和运行时要一致 |
| `PORT` | `3000` | 监听端口 |

## server 上的地址

| 地址 | 是什么 | 受 `BW_ALLOW` 限制 |
|---|---|---|
| `/w/<名字>/…` | 转给指定的 blender worker：Flamenco 的接口和界面 | 是 |
| 其他地址 | 只有一台 blender worker 时转给它；有多台时返回 409，并列出可用的 `/w/<名字>`。浏览器里经 `/_native/<名字>/` 选过某一台的，以所选为准 | 是 |
| `/w/<名字>/_renders/…` | 渲染结果目录，只读，可以浏览、下载、打包 | 是 |
| `/w/<名字>/_worker/healthz` | 那台 blender worker 的状态：daemon、Flamenco、Blender 的版本和渲染结果目录 | 是 |
| `/_native/<名字>/` | 在浏览器里打开某一台的 Flamenco 界面 | 是 |
| `/_relay/` | 看板 | 是 |
| `/_relay/healthz` | 状态的 JSON。有 blender worker 在线返回 200，否则 503 | 是，server 本机除外 |
| `/api/board/v1/…` | 看板数据，只读 | 是 |
| `/_dl/<文件>` | 下载 daemon、Skill 和各个脚本，都不含口令 | 否 |
| `/healthz` | 存活探测，只回答 `OK`。给负载均衡和容器平台用 | 否 |
| `/_tunnel` | daemon 连进来的入口，凭加入口令 | 否 |

可以从 `/_dl/` 下载的文件：`bw_daemon.py`、`install.sh`、`uninstall.sh`、`daemon.env.example`、`doctor.sh`、`install-skill.sh`、`blender-render.zip`、`render.py`、`preflight.py`。

## 日常维护

| 要做的事 | 怎么做 |
|---|---|
| 看每台 blender worker 是否在线、在做什么 | 看板 `/_relay/` |
| 检查一台 blender worker | 在它上面运行 `bash ~/blender-worker/doctor.sh blender-worker` |
| 检查 server | `scripts/doctor.sh server http://127.0.0.1:8080` |
| 看 blender worker 的日志 | `~/Library/Logs/blender-worker/{manager,worker,daemon}.log` |
| 重启 daemon | `launchctl kickstart -k gui/$(id -u)/com.ignited.blender-worker.daemon` |
| 改 blender worker 的配置或名字 | 改 `~/blender-worker/daemon.env`，然后运行 `bash ~/blender-worker/install.sh`。改名后地址跟着变，旧名字在看板上显示为离线，24 小时后消失 |
| 增加一台 blender worker | 在新机器上做一遍第 2 步，起一个没用过的名字 |
| 撤下一台 blender worker | 在它上面运行 `bash ~/blender-worker/uninstall.sh`。看板上它变成离线，24 小时后消失；重启 server 会立刻消失 |
| 预览会被清理的渲染结果 | `python3 ~/blender-worker/bw_daemon.py cleanup --env-file ~/blender-worker/daemon.env --days 30` |
| 立即清理 | 上一条命令加 `--delete` |
| 修改保留天数 | 改 `daemon.env` 里的 `BW_RETENTION_DAYS`，再运行 `bash ~/blender-worker/install.sh` |
| 更换加入口令 | 改 server 上的 `BW_TOKEN` 并重启 server；再把每台 blender worker 的 `daemon.env` 里的 `BW_TOKEN` 改成新的，运行 `bash ~/blender-worker/install.sh`。没改的那些会连不上 |
| 调整允许的网段 | 改 `BW_ALLOW`，重启 server |
| 升级 daemon | 运行 `bash ~/blender-worker/install.sh`，它会从 server 下载最新的 daemon 和脚本 |
| 升级 agent 的 Skill | 再运行一次安装 Skill 的那一行命令 |
| 卸载 blender worker 上的服务 | `bash ~/blender-worker/uninstall.sh`。只移除常驻服务，程序、配置和渲染结果都留着 |

清理只针对渲染结果目录。Flamenco 保存的工程文件由它自己回收，默认保留 31 天，在 `flamenco-manager.yaml` 的 `shaman.garbageCollect` 里调整。

## 排查问题

先跑对应角色的自检，它会直接说出问题和下一步。下面是常见现象：

| 现象 | 先检查什么 |
|---|---|
| 看板上某一台显示离线 | 那台机器是否开机并已登录；在它上面运行 `doctor.sh blender-worker` |
| 新装的 blender worker 没有出现在看板上 | 看它的 `daemon.log`：口令不对、重名、连不上 server 都会写明 |
| 看板上提示“有一台机器想加入但被拒绝了” | 那台机器用了一个已经在线的名字。给它换个 `BW_WORKER_NAME` |
| 访问 server 返回 403，提示地址不在允许访问的网段内 | 所在网段不在 `BW_ALLOW` 里。VPN 的网段最容易漏；server 前面有网关时检查 `BW_TRUST_FORWARDED_FOR` |
| 提交时返回 409，提示要写明用哪一台 | 有多台 blender worker 时，地址要带上 `/w/<名字>` |
| daemon 日志里出现“server 不认这个口令” | `daemon.env` 里的 `BW_TOKEN` 和 server 上的不一致 |
| daemon 日志里出现“server 现在不接受 blender worker 加入” | server 上没有配置 `BW_TOKEN`，或者它少于 16 个字符 |
| daemon 日志里出现“证书校验没有通过” | 用 `BW_CA_FILE` 指向内部 CA 的证书 |
| daemon 日志里出现“连不上 server” | blender worker 到 server 的网络或端口没有放行 |
| agent 说“有多台 blender worker，需要先选一台” | 正常：告诉它用哪一台，或者说“你定” |
| agent 说渲染机上的 Blender 比工程文件的版本旧 | 换一台版本一致的；或者升级那台的 Blender |
| agent 说连不上渲染服务 | 这台机器是否连着内网或 VPN；`~/.claude/skills/blender-render/server.json` 里的地址是否还对 |
| 上传大文件中途失败 | server 前面的网关限制了请求大小或时长 |
| Flamenco 界面能打开但不会自动刷新 | 网关没有放行 WebSocket |
| 任务一直排队 | 前面是否有别的任务；Flamenco Worker 是否在线，看 `~/Library/Logs/blender-worker/worker.log` |
| 看板上某一台显示“异常”，提示 Flamenco Worker 被标成了 error；任务停在半路 | Flamenco Manager 一分钟没见到 Worker 就会把它标成 error，之后不再给它派任务，Worker 自己不会恢复。daemon 每 30 秒检查一次，发现后自动请求唤醒，一般一两分钟内恢复，任务接着渲染，`daemon.log` 里有一条记录。一直不恢复时看 `worker.log` |
| 贴图丢失或变成紫色 | 重新做一遍提交前检查，再提交 |
| 渲染特别慢 | 场景是否设为“GPU 计算”；blender worker 的自检里“Cycles 用 GPU 渲染”一项是否通过 |
| 没有生成预览视频 | blender worker 上是否有 FFmpeg；输出格式是否为图片 |
| 用插件提交后找不到渲染结果 | Render Output Root 是否填了那台 blender worker 的渲染结果目录下的路径 |
| 单独部署的看板前端读不到数据 | 把前端的地址加到 server 的 `BW_BOARD_ORIGINS`；server 自带的看板 `/_relay/` 不受影响 |

渲染日志里不会写明用的是 CPU 还是 GPU，所以要看自检的结果，不能靠日志判断。

## 本机联调

在一台 Mac 上同时扮演 server 和 blender worker，全部只监听 `127.0.0.1`。所有文件都放在仓库的 `.local/` 里，不碰系统目录，也不注册常驻服务。

```bash
uv sync                                  # 安装 server 的依赖
dev/local-up.sh 2                        # 启动 server 和两台模拟的 blender worker（local-a、local-b）
scripts/doctor.sh server http://127.0.0.1:18080
scripts/doctor.sh agent-worker http://127.0.0.1:18080
python3 skill/blender-render/scripts/render.py workers --server http://127.0.0.1:18080
smoke/run.sh http://127.0.0.1:18080/w/local-a            # 真实渲染一个 3 帧的小场景并核对结果
dev/local-down.sh                        # 停止
```

然后打开 <http://127.0.0.1:18080/_relay/> 看看板。

要真实渲染，需要先把 Flamenco 解压到 `.local/flamenco/`（里面要有 `flamenco-manager` 和 `flamenco-worker`），并且本机装有 Blender 和 FFmpeg。没有 Flamenco 时只启动 server 和 daemon，可以验证转发、自动登记和渲染结果下载。

同时看单独的看板前端：

```bash
cd web
npm ci
PORT=13000 BW_API_BASE=http://127.0.0.1:18080 npm run dev
```

然后打开 <http://localhost:13000>。

## 测试

| 命令 | 测什么 |
|---|---|
| `uv run pytest` | server、daemon、Skill 的脚本、安装脚本、自检脚本和启动脚本的自动化测试。daemon 和 server 之间走真实的网络连接，Flamenco 用替身。本机装了 Blender 时，提交前检查会用真的 Blender 跑 |
| `cd web && npm run ci:verify` | 看板前端的类型检查、代码规范、格式和单元测试 |
| `smoke/run.sh <地址>` | 用真实的 Flamenco 和 Blender 走一遍：检查、上传、提交、渲染、合成预览视频、取回、核对画面。提交用的就是 Skill 里的脚本 |
| `smoke/run.sh <地址> --addon` | 同上，但改用 Flamenco 官方的 Blender 插件来上传和提交。插件装在临时目录里，不动本机的 Blender 设置 |

冒烟测试适合在真实部署完成后各跑一遍：它们会经过真实的网关，能发现网关对 WebSocket、请求大小和时长的限制。

## 验证情况

下面这些已经验证过。没有特别说明的，都是在一台装有 Blender 5.3.1 和 Flamenco 3.9.3 的 Mac 上做的：

| 内容 | 怎么验证的 |
|---|---|
| 转发、自动登记、离线和重连、重名、口令、网段限制、多台 blender worker | 自动化测试，Python 3.12 和 3.13 上都通过 |
| 看板数据和 server 自带的看板页面 | 自动化测试；另外对着两台模拟的 blender worker 和真实的 Flamenco 看过，任务进度随渲染更新 |
| 单独部署的看板前端 | 类型检查、代码规范、排版和单元测试，Node.js 22 和 24 上都通过；另外做了正式构建并启动，在浏览器里对着运行中的 server 看过：任务进度、320 到 1440 像素宽度下的排版、server 停掉和重启时的提示与自动恢复。这些检查和构建在 GitHub Actions 的 Linux 机器上也通过了 |
| Flamenco Worker 被标成 error 后自动恢复 | 自动化测试；另外在真实的 Flamenco 上演练过：让两台同时出现这种情况，daemon 带自动唤醒的那一台十秒左右就接着渲染，不带的那一台一直停着，换上新的 daemon 后也恢复了 |
| Skill 的脚本：检查、选机、上传、提交、查进度、取回 | 自动化测试，系统自带的 Python 3.9 上也跑过；提交前检查用真的 Blender 跑过 |
| Skill 的下载和一行安装 | 自动化测试；另外对着运行中的 server 实际安装并使用过 |
| 提交、渲染、合成预览视频、取回：Skill 的脚本和官方 Blender 插件两种方式 | 冒烟测试，真实的 Flamenco 和 Blender |
| 有两台 blender worker 时不指定就停下来让人选，指定或自动选之后提交成功 | 自动化测试；真实环境里也试过 |
| daemon 在系统自带的 Python 3.9 上运行 | 本机联调时实际运行 |
| 按本文第 1 步启动 server | 把 `.env.example` 复制成 `.env` 后运行 `run_app.sh`，有自动化测试 |
| server 开多个进程 | 自动化测试，用 uvicorn 自带的多进程方式启动，1 个和 2 个进程 |
| daemon 经 HTTPS 连接，证书由自签的 CA 签发 | 自动化测试 |
| 自检脚本的 server 和 agent-worker 两个角色 | 自动化测试；真实环境里也跑过 |
| 安装脚本生成的文件，装出来的 daemon 不用登记就能连上 server | 自动化测试（在临时目录里运行安装脚本，不注册常驻服务） |
| 用 Docker 构建镜像并启动 server | 在 GitHub Actions 的 Linux 机器上：构建镜像，启动容器，`/healthz` 正常 |
| 从公开的包源安装 | 两份锁文件里的每一个包，都和 PyPI、npm 公开源上的校验值逐个对过。在 GitHub Actions 上从公开源实际安装过：看板前端的全部依赖，以及 server 运行需要的依赖（构建镜像时） |

下面这些**还没有验证**，上线时需要确认：

| 内容 | 说明 |
|---|---|
| 用 Docker 部署后的实际使用 | 镜像的构建和启动在 CI 里验证过，但没有按本文的方式（`--network host` 加 `.env`）启动过，也没有让 blender worker 连上容器里的 server |
| 在 Linux 上运行 server | server 在 Linux 的容器里能启动并响应 `/healthz`（CI），但自动化测试只在 macOS 上跑，转发、看板这些功能没有在 Linux 上测过 |
| 后端的自动化测试在 GitHub 的机器上 | 这些测试放在 macOS 机器上跑。第一次运行时 GitHub 没有分配到 macOS 机器，测试没有开始，安装测试和代码检查工具这一步也就没有执行。之后的结果看本文开头的 CI 徽章 |
| 网关或反向代理 | 是否支持 WebSocket，对请求大小和时长的限制。部署后跑一遍冒烟测试就能知道 |
| 安装脚本注册常驻服务 | 生成的服务配置检查过格式，但这一版脚本没有在真机上实际注册过常驻服务，也没有做过重启恢复的测试。自检脚本的 blender-worker 角色因此也没有实际跑过 |
| 在 Blender 界面里点击插件 | 插件的连接和提交是用脚本调用的，走的是同一段插件代码，但没有在界面上点过 |
| 真实的 agent 按 Skill 的说明操作 | 脚本的每条路径都测过，但 agent 读了说明之后会不会照做取决于 agent 本身。只用一种 agent 试过两次：渲染服务正常时，它用 Skill 提交了任务，有两台 blender worker 时先问了用户用哪一台；渲染服务连不上时，它停下来问用户，没有改成在本机渲染。没有成规模地试过，也没有在别的 agent 上试过 |
| 跨机器提交 | 测试里 agent worker、server 和 blender worker 都在同一台机器上 |
| macOS 以外的 blender worker | 安装脚本只支持 macOS；daemon 本身不限系统，但没有在别的系统上试过 |
| 几个 GB 的工程文件、长时间运行 | 测试用的都是小场景 |

## 这一版没有做的

为了先把最小的一套跑起来，下面这些留到以后：

| 没有做 | 现在怎么办 |
|---|---|
| 账号和权限 | 靠 `BW_ALLOW` 限制网段。能访问 server 的人都能看到并操作所有任务 |
| 管理员、在网页上增删 blender worker | 不需要：daemon 连上来就自动登记，撤下来就自动消失 |
| 数据库 | 不需要：名单在 server 的内存里，任务记录在各台 blender worker 的 Flamenco 里 |
| 在看板上暂停、取消、调优先级 | 到那一台的 Flamenco 界面里做 |
| 跨多台 blender worker 的任务历史和统计 | 看板只显示正在渲染、排队和最近结束的任务；更早的在各台的 Flamenco 界面里 |
| 一个任务拆到多台 blender worker 上渲染 | 一个任务只在一台上渲染；多台之间靠提交时选机来分担 |

## 安全须知

- Flamenco 没有登录机制，并且会执行 `.blend` 文件里自带的脚本。能访问 server 的人，等于能在 blender worker 上运行任意代码。所以 `BW_ALLOW` 必须限制在可信的内网网段，不要把 server 暴露到公网。
- 成员之间能看到并操作彼此的任务。只取消自己的任务，不要提交来源不明的文件。
- 加入口令决定谁能把一台机器接进来当 blender worker。拿到口令的机器可以收到大家提交的工程文件，所以口令只给管渲染机的人。它只出现在 server 的配置和 blender worker 的 `daemon.env` 里，不要提交到仓库，也不要发到群里。`.env` 和 `daemon.env` 已经在 `.gitignore` 里。
- 所有 blender worker 共用一个加入口令。要撤销某一台的资格，只能换口令，然后给其余的机器都换上新的。
- agent worker 不需要口令。Skill 和各个脚本里都没有口令。
- daemon 只对外提供两样东西：本机的 Flamenco，和只读的渲染结果目录。blender worker 上的其他端口和文件都不能经由 server 访问。它也不会把 Flamenco 里“注册 Worker”那一类接口转发出去，别人不能经由 server 冒充 Flamenco Worker。

## 目录结构

| 目录 | 内容 |
|---|---|
| `app/` | server（Python）：转发、自动登记、看板数据和自带的看板页面 |
| `daemon/bw_daemon.py` | blender worker 上的 daemon，单个文件，只依赖标准库 |
| `deploy/blender-worker/` | blender worker 的安装脚本、卸载脚本和配置样例 |
| `skill/blender-render/` | 给 agent 的 Skill：说明（`SKILL.md`）、提交脚本（`scripts/render.py`）和提交前检查（`scripts/preflight.py`） |
| `scripts/doctor.sh` | 三个角色的自检 |
| `web/` | 单独部署的看板前端（TypeScript、Next.js），可选 |
| `smoke/` | 冒烟测试 |
| `dev/` | 本机联调脚本 |
| `tests/` | 自动化测试 |
| `Dockerfile` | server 的容器镜像 |
| `.github/workflows/ci.yml` | 自动检查：测试、代码规范、前端构建和镜像构建 |

## 参与贡献

欢迎提 issue 和 pull request。怎么搭开发环境、提交前要跑哪些检查，见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可证

[MIT](LICENSE)。

Flamenco 和 Blender 是各自独立的项目，有它们自己的许可证；本仓库不包含它们的代码，安装脚本只是从 Flamenco 官网下载发行包。
