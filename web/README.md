# blender worker 看板

一个只读的网页：每台 blender worker 是否在线、它手上的任务和进度，都在一页上。页面每 5 秒自动刷新，不需要登录，页面上没有任何会改动数据的操作。整套服务怎么启动见[仓库根目录的 README](../README.md)。

**它是可选的。** server 自带的看板 `http://<server 地址>/_relay/` 显示的是同样的信息。不部署这个前端，或者它出了问题，都不影响提交、渲染和 server 自带的看板。这个前端按公司前端项目（NFES）的约定搭建，适合放进公司的前端平台。

## 页面上有什么

只有一个页面，地址是 `/`。

| 部分 | 内容 |
|---|---|
| 汇总 | 有几台 blender worker、几台在线，一共几个任务在渲染、几个在排队；数据是多久前更新的；“刷新”按钮 |
| 提示 | server 报告的配置问题；想加入但被拒绝的机器（名字、来自哪里、原因、时间） |
| 每台 blender worker 一张卡片 | 名字和状态（离线、异常、渲染中、排队中、空闲，异常时写明原因）；Blender 版本、渲染设备、芯片和内存、磁盘剩余空间、连上 server 的时间；提交地址，可以一键复制；去那一台的 Flamenco 界面和渲染结果目录的链接 |
| 当前任务 | 在渲染、排队和暂停的任务：任务名（点开是它在 Flamenco 界面里的页面）、状态、进度条、百分比和步数、提交人、帧。一台上超过 6 个时，其余的收起来，点开才显示 |
| 最近结束 | 最近结束的几个任务：已完成、失败还是已取消，什么时候结束的，结果目录的链接 |
| 如何接入 | 加入一台 blender worker、给 agent worker 安装 Skill 的两条命令，地址已经按 server 的地址填好 |

- 还没有 blender worker 连上来时，页面说明机器连上来后会自动出现，并直接给出上面那两条命令。
- 离线的 blender worker 不列任务，只写“离线”和最后在线的时间。它的提交地址还在；去那一台的两个链接不显示，因为那两个页面在那台机器上，离线时打不开。
- 第一次加载失败时显示原因和“重试”按钮。之后某一次刷新失败时，继续显示上一次的数据，并提示它可能已经过时；页面会自动重试。
- 页面切到后台时暂停刷新，切回来立刻刷新一次。

看板只用来看。暂停、取消、调优先级、看日志，在那一台的 Flamenco 界面里做。

## 它怎么访问 server

页面在浏览器里直接读 server（Python 服务）的一个只读接口，不经过这个前端自己的服务端：

```
GET <BW_API_BASE>/api/board/v1/board
```

请求不带 cookie，也不带任何口令。所以：

- 前端和 server 不在同一个地址时，server 要把前端的访问地址加进它的 `BW_BOARD_ORIGINS`（写到端口为止，例如 `http://board.example.internal`，多个用逗号分隔），否则浏览器读不到数据。
- 前端用 `https://` 访问时，server 也必须是 `https://`，否则浏览器会拦截请求。
- 看页面的人所在的网段要在 server 的 `BW_ALLOW` 里。

读不到数据时，页面上会写明原因：

| 页面上的提示 | 要检查什么 |
|---|---|
| “连不上 server……” | 浏览器不会告诉页面一个跨域请求为什么失败，所以下面三种情况是同一句提示，都要检查：`BW_API_BASE` 填得对不对；server 有没有在运行；server 的 `BW_BOARD_ORIGINS` 里有没有这个页面的地址 |
| “……返回的不是看板数据”或“……返回了 HTTP 404” | `BW_API_BASE` 没有填或者填错了，请求发到了别的服务上 |
| “你的地址……不在允许访问的网段内” | 把看页面的人所在的网段加进 server 的 `BW_ALLOW` |
| “看板数据没有取到……” | server 自己出了问题，看它的日志。提交和渲染不受影响 |

访问 server 的代码都在 `src/api/` 里，页面和组件不直接调用 `fetch`：

| 文件 | 内容 |
|---|---|
| `src/api/client.ts` | 唯一的请求出口：拼地址、超时（20 秒）、把各种失败整理成一句能给人看的话 |
| `src/api/index.ts` | 看板接口对应的函数 `fetchBoard` |
| `src/api/types.ts` | 接口返回的数据结构 |
| `src/api/config.ts` | 读出部署时配置的 server 地址 |

## 配置

都是环境变量。

| 配置 | 默认值 | 说明 |
|---|---|---|
| `BW_API_BASE` | 空，表示和这个页面同一个地址 | server 的地址，例如 `http://render.example.internal`。每次渲染页面时读取，改完重启即可，不用重新构建 |
| `BW_WEB_VD` | 空 | 页面的访问前缀，例如 `/webapp/blender-worker`。构建和运行时要一致 |
| `PORT` | `8080` | 监听端口 |
| `APP_ID` | `100000000`（占位） | 这个前端在公司平台上的 AppID |
| `CAPTAIN_RES_VD` | `blenderworkerconsole`（占位） | 静态资源标识 |
| `CAPTAIN_SITE` | `ares.i18n` | 静态资源发布站点 |

`BW_BOARD_ORIGINS` 和 `BW_ALLOW` 不是这个前端的配置，要设在 server 上，见[仓库根目录的 README](../README.md)。

server 地址只来自 `BW_API_BASE`，页面上没有可以改它的地方，浏览器里也不保存任何设置。

## 本机运行

使用 Node.js 24.22（`.nvmrc` 和 `.node-version` 里写的是 24.22.1，在 24.22.0 上测试过）。依赖来自公司内部的 npm 源，见 `.npmrc`。

```bash
nvm use
npm ci --ignore-scripts
npm rebuild @ctrip/node-vampire-cache
PORT=13000 BW_API_BASE=http://127.0.0.1:18080 npm run dev
```

然后打开 <http://localhost:13000>。本机的 server 用仓库根目录的 `dev/local-up.sh` 启动，它已经把 `http://localhost:13000` 和 `http://127.0.0.1:13000` 放进了 `BW_BOARD_ORIGINS`。

NFES 用到共享内存，不能在禁止 `shm_open` 的沙箱里运行。

## 构建和生产运行

```bash
npm run build
PORT=8080 BW_API_BASE=http://<server 地址> npm run start
```

## 部署到公司前端平台

这是一个标准的 NFES 应用，结构沿用公司脚手架和 `showcase-projects` 的做法。平台上需要这样配置：

| 设置 | 值 |
|---|---|
| 应用目录 | 本仓库的 `web/` |
| Node | 24.22 |
| 安装 | `npm ci --ignore-scripts`，然后 `npm rebuild @ctrip/node-vampire-cache` |
| 发布构建 | `npm run onlinebuild` |
| 启动 | `npm start` 或 `node index.js` |
| 端口 | 8080 |
| 健康检查 | `http://<host>:8080/vi/health` |
| 环境变量 | `BW_API_BASE`；需要访问前缀时加 `BW_WEB_VD` |

发布前要做的事：

- **换掉占位的标识。** `APP_ID`、`CAPTAIN_RES_VD` 现在是占位值，要换成为这个前端申请到的 AppID 和资源标识。构建和运行时都要给出同样的值，或者直接改 `app.config.js` 和 `nfes.config.js` 里的默认值。
- **确认应用目录。** 平台要从 `web/` 这个子目录构建，而不是仓库根目录。
- **在 server 上放行。** 把这个前端发布后的访问地址加进 server 的 `BW_BOARD_ORIGINS`。

`package.json` 里另有 `npm run pub`（`nfes pub`，NFES 自带的发布命令），没有用过。

这套配置还没有在公司前端平台上实际发布过。

## 检查

```bash
npm run typecheck     # 类型检查
npm run lint:check    # 代码规范，使用公司统一的 ESLint 规则集
npm test              # 单元测试
npm run ci:verify     # 以上三项
```

测试在 `__tests__/` 里。页面的测试（`__tests__/pages/`）渲染的是真的 `pages/index.tsx`，用一个假的 server（`__tests__/helpers/fakeServer.ts`）回答请求，检查页面显示了什么、向 server 发了什么。

和公司规则集有一处不同：`.eslintrc.js` 里关掉了 `@ctrip/ctrip/ascii-only`。这条规则不允许在代码里直接写中文，是为多语言站点准备的；这个前端只给内部使用，界面文案直接写在代码里，没有接多语言平台。以后要支持多语言时，把文案挪过去再打开这条规则。

## 目录

| 目录 | 内容 |
|---|---|
| `pages/` | `index.tsx` 是唯一的页面；`_document.js` 负责把 `BW_API_BASE` 写进页面 |
| `components/board/` | 看板页面：汇总、提示、每台 blender worker 的卡片和任务、如何接入 |
| `components/ui/` | 通用的按钮、状态标记、进度条、提示、可复制的文字 |
| `src/api/` | 访问 server 的代码 |
| `src/hooks/` | 定时刷新 |
| `src/lib/` | 文案和格式化、汇总和接入命令、复制、主题、部署时的配置 |
| `__tests__/` | 测试 |
| `app.config.js`、`nfes.config.js`、`tars_config/` | NFES 和平台的配置 |
