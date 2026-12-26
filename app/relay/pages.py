"""server 自己的几个地址：状态页、看板数据、健康检查、选择 blender worker、下载脚本。

没有部署看板前端时，/_relay/ 这个状态页就是看板：能看到每台 blender worker 是否在线、正在渲染什么、进度多少。
"""

from __future__ import annotations

import html
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from app.board.flamenco import WorkerCallError
from app.board.service import BoardService
from app.core.access import Access, cross_site_origin, is_loopback, parse_origins
from app.core.config import Settings
from app.core.registry import WorkerRegistry
from app.relay.proxy import WORKER_COOKIE
from app.relay.skill import SKILL_NAME, skill_archive, skill_installer
from app.tunnel.hub import TunnelHub

log = logging.getLogger("bw.pages")

REPO_ROOT = Path(__file__).resolve().parents[2]

# 可以单独下载的文件：daemon 本身，在 blender worker 上安装它用的脚本和配置样例，自检脚本，
# 以及 Skill 里的两个脚本（不装 Skill 的人也可以直接拿来用）
DOWNLOADS = {
    "bw_daemon.py": REPO_ROOT / "daemon" / "bw_daemon.py",
    "install.sh": REPO_ROOT / "deploy" / "blender-worker" / "install.sh",
    "uninstall.sh": REPO_ROOT / "deploy" / "blender-worker" / "uninstall.sh",
    "daemon.env.example": REPO_ROOT / "deploy" / "blender-worker" / "daemon.env.example",
    "doctor.sh": REPO_ROOT / "scripts" / "doctor.sh",
    "render.py": REPO_ROOT / "skill" / SKILL_NAME / "scripts" / "render.py",
    "preflight.py": REPO_ROOT / "skill" / SKILL_NAME / "scripts" / "preflight.py",
}

# 探活工具和 curl -I 用 HEAD 访问，所以只读的地址两种方法都接受
READ = ["GET", "HEAD"]

_PAGE_CSS = (
    "body{font:15px/1.6 -apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
    "margin:2rem auto;max-width:68rem;padding:0 1rem;color:#1c2430;background:#fff}"
    "h1{font-size:1.4rem;margin-bottom:.25rem}h2{font-size:1.05rem;margin-top:2rem}"
    "a{color:#0b6bcb;text-decoration:none}a:hover{text-decoration:underline}"
    "table{border-collapse:collapse;width:100%;margin:1rem 0}th,td{text-align:left;padding:.55rem .6rem;"
    "border-bottom:1px solid #e3e7ee;vertical-align:top}th{font-weight:600;white-space:nowrap}"
    "code{font:13px ui-monospace,Menlo,monospace;background:#f1f3f7;padding:.1rem .3rem;border-radius:3px;"
    "word-break:break-all}pre{background:#f1f3f7;padding:.7rem .8rem;border-radius:4px;overflow:auto}"
    "pre code{background:none;padding:0}.muted{color:#66707f}.small{font-size:13px}"
    ".s-idle,.s-rendering,.s-waiting{color:#17794a}.s-offline{color:#66707f}.s-error{color:#b3261e}"
    ".warn{background:#fff4e0;border:1px solid #f0c36d;padding:.6rem .8rem;border-radius:4px}"
    ".job{margin:0 0 .5rem}.job:last-child{margin-bottom:0}progress{width:10rem;height:.6rem;vertical-align:middle}"
    "@media(prefers-color-scheme:dark){body{background:#14181f;color:#dde3ec}a{color:#6fb3ff}"
    "th,td{border-color:#2a313c}code,pre{background:#232a34}.muted,.s-offline{color:#97a1b0}"
    ".s-idle,.s-rendering,.s-waiting{color:#5fd39a}.s-error{color:#ff8a80}"
    ".warn{background:#3a2f17;border-color:#7a6226}}"
)

_STATE_MARK = {"offline": "○", "error": "▲", "rendering": "●", "waiting": "●", "idle": "●"}


def public_base(settings: Settings, access: Access, request: Request) -> str:
    """agent worker 访问本服务用的地址。配置了 BW_PUBLIC_URL 就用它，否则按这次请求的来路推断。"""
    if settings.public_url:
        return settings.public_url.rstrip("/")
    host = request.headers.get("host") or request.url.netloc
    return f"{access.scheme(request.scope)}://{host}"


def _job_line(job: dict[str, Any]) -> str:
    who = f" · {html.escape(job['submitter'])}" if job["submitter"] else ""
    link = '<a href="%s">%s</a>' % (html.escape(job["flamenco_url"]), html.escape(job["name"]))
    if job["group"] == "running":
        percent = round(job["progress"] * 100)
        steps = f"（{job['steps_completed']}/{job['steps_total']}）" if job["steps_total"] else ""
        return '<p class="job">%s%s<br><progress max="100" value="%d"></progress> %d%%%s</p>' % (
            link,
            who,
            percent,
            percent,
            steps,
        )
    label = "已暂停" if job["group"] == "paused" else "排队中"
    return '<p class="job muted">%s%s · %s</p>' % (link, who, label)


def _worker_row(view: dict[str, Any]) -> str:
    slug = view["slug"]
    facts = [slug]
    if view["blender_version"]:
        facts.append("Blender " + view["blender_version"])
    if view["render_device"]:
        facts.append(view["render_device"])
    state = '<span class="s-%s">%s %s</span>' % (view["state"], _STATE_MARK[view["state"]], view["state_text"])
    if view["message"]:
        state += '<br><span class="small s-error">%s</span>' % html.escape(view["message"])
    if view["counts"] is None:
        doing = '<span class="muted">—</span>'
    elif not view["jobs"]:
        doing = '<span class="muted">没有任务</span>'
    else:
        shown = view["jobs"][:6]
        doing = "".join(_job_line(job) for job in shown)
        if len(view["jobs"]) > len(shown):
            doing += '<p class="job muted small">另有 %d 个任务</p>' % (len(view["jobs"]) - len(shown))
    return (
        '<tr><td><strong>%s</strong><br><span class="muted small">%s</span></td><td>%s</td><td>%s</td>'
        '<td><code>%s</code></td><td class="small"><a href="/_native/%s/">Flamenco 界面</a><br>'
        '<a href="/w/%s/_renders/">渲染结果</a><br><a href="/w/%s/_worker/healthz">自检</a></td></tr>'
        % (
            html.escape(view["name"]),
            html.escape(" · ".join(facts)),
            state,
            doing,
            html.escape(view["urls"]["submit"]),
            slug,
            slug,
            slug,
        )
    )


def render_status_page(data: dict[str, Any]) -> str:
    base = html.escape(data["server_url"])
    rows = "".join(_worker_row(view) for view in data["workers"])
    if not rows:
        waiting = "server 刚启动，正在等各台的 daemon 重新连上来。" if data["settling"] else ""
        rows = (
            '<tr><td colspan="5" class="muted">还没有 blender worker 连上来。%s'
            "在渲染用的机器上运行安装脚本（见下面），它的 daemon 连上后会自动出现在这里。</td></tr>" % waiting
        )
    warnings = list(data["problems"])
    for item in data["refused"]:
        warnings.append(f"有一台机器想加入但被拒绝了（来自 {item['remote'] or '未知地址'}）：{item['reason']}")
    warn = "".join('<p class="warn">%s</p>' % html.escape(text) for text in warnings)
    online = sum(1 for view in data["workers"] if view["online"])
    install = (
        f"curl -fsSL {base}/_dl/install.sh -o bw-install.sh\n"
        f"BW_SERVER_URL={base} BW_TOKEN=&lt;加入口令&gt; BW_WORKER_NAME=&lt;这台的名字&gt; bash bw-install.sh"
    )
    skill = f"curl -fsSL {base}/_dl/install-skill.sh | bash"
    parts = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="refresh" content="10">',
        f"<title>Blender 渲染服务</title><style>{_PAGE_CSS}</style></head><body>",
        "<h1>Blender 渲染服务</h1>",
        f'<p class="muted">{len(data["workers"])} 台 blender worker，{online} 台在线。这个页面每 10 秒自动刷新。</p>',
        warn,
        "<table><thead><tr><th>blender worker</th><th>状态</th><th>任务和进度</th><th>提交地址</th><th>入口</th></tr>",
        f"</thead><tbody>{rows}</tbody></table>",
        "<h2>提交渲染任务</h2>",
        "<p>在 Blender 里：安装 Flamenco 插件（从“提交地址<code>/flamenco-addon.zip</code>”下载），",
        "Manager 地址填上表中那一台的提交地址。</p>",
        "<p>让 AI agent 提交：在 agent 所在的机器上运行下面这一行装好 Skill，之后直接对 agent 说“把这个工程渲染一下”。</p>",
        f"<pre><code>{skill}</code></pre>",
        "<h2>加入一台 blender worker</h2>",
        "<p>在渲染用的机器上先装好 Blender 和 FFmpeg，再运行下面两行。装好后它会自动出现在上面的表里。</p>",
        f"<pre><code>{install}</code></pre>",
        f'<p class="muted small">server {html.escape(data["version"])} · 实例 {html.escape(data["instance"])}</p>',
        "</body></html>",
    ]
    return "".join(parts)


def build_router(
    settings: Settings, access: Access, registry: WorkerRegistry, hub: TunnelHub, board: BoardService
) -> APIRouter:
    router = APIRouter()
    origins = parse_origins(settings.board_origins)

    def refusal(request: Request, loopback_ok: bool = False) -> str:
        """这个来源不能访问时返回原因，可以访问时返回空串。"""
        ip = access.client_ip(request.scope)
        if loopback_ok and is_loopback(ip):
            return ""
        if access.allowed(ip):
            return ""
        if not access.configured:
            return "服务还没有配置允许访问的网段（BW_ALLOW）"
        return f"你的地址 {ip or '未知'} 不在允许访问的网段内"

    def problems() -> list[str]:
        return [access.error] if access.error else []

    @router.api_route("/healthz", methods=READ, include_in_schema=False)
    async def livez() -> PlainTextResponse:
        # 存活探测：只说明进程在运行，不受 BW_ALLOW 限制，给负载均衡和容器平台用。详细状态见下面的 /_relay/healthz
        return PlainTextResponse("OK")

    @router.api_route("/_relay/healthz", methods=READ, include_in_schema=False)
    async def healthz(request: Request) -> Response:
        # 本机也可以读，方便在 server 上自检。这里不去问各台的 Flamenco，所以总是立刻返回
        reason = refusal(request, loopback_ok=True)
        if reason:
            return PlainTextResponse(reason + "。\n", status_code=403)
        workers = [
            {"slug": w.slug, "name": w.name, "online": hub.online(w.slug), "links": hub.stats(w.slug)["links"]}
            for w in registry.workers()
        ]
        online = sum(1 for w in workers if w["online"])
        body = {
            "status": "ok" if online else "no-worker",
            "instance": hub.instance_id,
            "workers": workers,
            "problems": [*registry.problems, *problems()],
        }
        return JSONResponse(body, status_code=200 if online else 503)

    @router.api_route("/_relay", methods=READ, include_in_schema=False)
    @router.api_route("/_relay/", methods=READ, include_in_schema=False)
    async def status_page(request: Request) -> Response:
        reason = refusal(request)
        if reason:
            return PlainTextResponse(reason + "。\n", status_code=403)
        try:
            data = await board.snapshot(public_base(settings, access, request), problems=problems())
        except Exception:
            log.exception("状态页的数据没有取到")
            message = "状态页暂时显示不出来，请查看 server 的日志。提交和渲染不受影响。\n"
            return PlainTextResponse(message, status_code=500)
        return HTMLResponse(render_status_page(data), headers={"Cache-Control": "no-store"})

    async def board_api(request: Request, load: Callable[[], Awaitable[dict[str, Any]]]) -> Response:
        """看板接口共用的外壳：只读；只放行允许的网段；跨站读取只给登记过的看板前端。"""
        headers = {"Cache-Control": "no-store"}
        origin = request.headers.get("origin", "").rstrip("/")
        if origin:
            foreign = cross_site_origin(request.scope, origins, settings.public_url)
            if foreign:
                message = f"看板前端的地址 {foreign} 不在允许名单内。请部署 server 的人把它加到 BW_BOARD_ORIGINS。"
                return JSONResponse({"error": "origin_not_allowed", "message": message}, status_code=403)
            headers.update({"Access-Control-Allow-Origin": origin, "Vary": "Origin"})
        if request.method == "OPTIONS":
            headers.update({"Access-Control-Allow-Methods": "GET, HEAD, OPTIONS", "Access-Control-Max-Age": "600"})
            return Response(status_code=204, headers=headers)
        reason = refusal(request)
        if reason:
            return JSONResponse({"error": "forbidden", "message": reason}, status_code=403, headers=headers)
        try:
            data = await load()
        except WorkerCallError as exc:
            body = {"error": exc.code, "message": exc.message}
            return JSONResponse(body, status_code=exc.status, headers=headers)
        except Exception:
            # 看板是附加功能：它出错只影响这几个地址，提交和渲染照常
            log.exception("看板数据没有取到")
            message = "看板数据没有取到，请查看 server 的日志。提交和渲染不受影响。"
            return JSONResponse({"error": "board_failed", "message": message}, status_code=500, headers=headers)
        return JSONResponse(data, headers=headers)

    @router.api_route("/api/board/v1/board", methods=["GET", "HEAD", "OPTIONS"], include_in_schema=False)
    async def board_data(request: Request, blender: str = "") -> Response:
        """看板的全部数据。看板前端和给 agent 用的提交脚本都读这一个地址。"""
        base = public_base(settings, access, request)
        return await board_api(request, lambda: board.snapshot(base, blender[:20], problems()))

    @router.api_route(
        "/api/board/v1/workers/{slug}/jobs/{job_id}", methods=["GET", "HEAD", "OPTIONS"], include_in_schema=False
    )
    async def board_job(slug: str, job_id: str, request: Request) -> Response:
        """一个任务的状态和进度。"""
        base = public_base(settings, access, request)
        return await board_api(request, lambda: board.job(slug, job_id, base))

    @router.get("/_native/{slug}", include_in_schema=False)
    @router.get("/_native/{slug}/", include_in_schema=False)
    async def choose_worker(slug: str, request: Request) -> Response:
        """Flamenco 自带的网页只认根路径，所以先用 cookie 记住要看哪一台，再跳过去。"""
        reason = refusal(request)
        if reason:
            return PlainTextResponse(reason + "。\n", status_code=403)
        worker = registry.get(slug)
        if worker is None:
            return PlainTextResponse(f"没有叫 {slug} 的 blender worker。可用的见状态页 /_relay/\n", status_code=404)
        response = RedirectResponse("/app/", status_code=303)
        response.set_cookie(WORKER_COOKIE, worker.slug, path="/", samesite="lax", httponly=True)
        return response

    @router.api_route("/_dl/{name}", methods=READ, include_in_schema=False)
    async def download(name: str, request: Request) -> Response:
        # 这些都是本项目公开的脚本，不含任何口令；blender worker 所在网段未必在放行名单里，所以不做网段限制
        base = public_base(settings, access, request)
        if name == f"{SKILL_NAME}.zip":
            headers = {"Content-Disposition": f'attachment; filename="{SKILL_NAME}.zip"'}
            return Response(skill_archive(base), media_type="application/zip", headers=headers)
        if name == "install-skill.sh":
            return PlainTextResponse(skill_installer(base), media_type="text/x-shellscript; charset=utf-8")
        path = DOWNLOADS.get(name)
        if path is None or not path.is_file():
            return PlainTextResponse("没有这个文件。\n", status_code=404)
        return FileResponse(path, media_type="text/plain; charset=utf-8", filename=name)

    return router
