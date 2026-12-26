# 参与贡献

欢迎提 issue 和 pull request。这份文档说明怎么搭开发环境、提交前要跑哪些检查，以及这个仓库的几条约定。

## 提 issue

报告问题时请写上：

- 出问题的是哪一部分：server、blender worker 上的 daemon、agent worker 上的脚本，还是看板；
- 操作系统，以及 Python、Blender、Flamenco 的版本；
- 做了什么，看到了什么，原本期望看到什么。

`scripts/doctor.sh` 的输出通常能直接说明问题，可以贴上来。贴之前请确认里面没有加入口令（`BW_TOKEN`）和不想公开的内部地址。

想加功能时，请先开 issue 说明要解决什么问题，再动手。这个项目有意保持得很小，哪些东西没有做、为什么没有做，见 README 的[这一版没有做的](README.md#这一版没有做的)。

## 开发环境

| 需要 | 用来做什么 |
|---|---|
| Python 3.12 或 3.13，以及 [uv](https://docs.astral.sh/uv/) | server 和自动化测试 |
| Node.js 22 或以上 | 只在改 `web/` 时需要 |
| macOS，以及 Flamenco 和 Blender | 只在做本机联调和冒烟测试时需要 |

```bash
git clone https://github.com/ignited-ops/blender-worker.git
cd blender-worker
uv sync
```

`uv sync` 按 `uv.lock` 装好依赖，包括测试和代码检查用的工具。改 `web/` 时再执行：

```bash
cd web
npm ci
```

在本机把 server、Flamenco 和 daemon 一起跑起来的办法，见 README 的[本机联调](README.md#本机联调)。

## 提交前要跑的检查

```bash
uv run ruff check .
uv run black --check .
uv run isort --check-only .
uv run pytest
```

改了 `web/` 时：

```bash
cd web
npm run ci:verify
npm run build
```

CI（`.github/workflows/ci.yml`）跑的就是这些，另外会构建一次 server 的镜像。排版问题可以自动改好：Python 用 `uv run black . && uv run isort .`，前端用 `npm run format`。

改动涉及转发、daemon 的连接、上传或提交时，请再用真实的 Flamenco 和 Blender 跑一遍冒烟测试，见 README 的[测试](README.md#测试)。自动化测试里的 Flamenco 是替身，发现不了和真实 Flamenco 配合时的问题。

## 约定

**用词。** 渲染的那一侧叫 blender worker，提交任务的那一侧叫 agent worker，中间负责转发的叫 server。文档、界面和脚本的输出用中文；提交说明（commit message）用英文，写清楚改了什么、为什么改。

**测试。** 改动行为时要带上测试。server 和 daemon 之间的测试走真实的网络连接，请不要把这一段换成 mock。要等某件事发生时，用 `tests/conftest.py` 里的 `wait_until`，不要写固定时长的等待。

**daemon 和 Skill 的脚本只用 Python 标准库，并且要能在 Python 3.9 上运行。** 它们运行在 blender worker 和 agent worker 上，用的是系统自带的 Python，所以 `daemon/bw_daemon.py` 和 `skill/blender-render/scripts/` 里不能加第三方依赖，也不能用 3.10 以后才有的语法。

**server 不保存数据。** blender worker 的名单在 server 的内存里，任务在各台 blender worker 的 Flamenco 里。需要数据库或登录的功能，请先开 issue 讨论。

**依赖。** 加或者升级 Python 依赖后执行 `uv lock`，把 `uv.lock` 一起提交；前端同样要提交 `package-lock.json`。两份锁文件里的下载地址必须指向公开的包源（`pypi.org`、`files.pythonhosted.org`、`registry.npmjs.org`）。如果你平时用的是私有镜像，提交前请检查锁文件里有没有镜像的地址。

**文档跟着改。** 改了配置项、地址或者行为，请同时更新 README 里对应的部分（配置一览、server 上的地址、验证情况）。验证情况那一节只写实际验证过的内容，没有验证过的要写进“还没有验证”的表里。

## pull request

- 一个 pull request 只做一件事，改动越小越容易评审。
- 说明里写清楚：要解决什么问题，怎么验证的（跑了哪些检查，有没有做本机联调或冒烟测试）。
- 不要提交口令、内部地址和本机的配置文件（`.env`、`deploy/blender-worker/daemon.env`）。

## 许可证

你提交的贡献会按本仓库的 [MIT 许可证](LICENSE)发布。
