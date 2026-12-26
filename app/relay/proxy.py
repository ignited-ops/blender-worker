"""转发：agent worker 发来的请求，经隧道送到对应的 blender worker。

这是必需的部分，不依赖看板。地址规则：
- /w/<名字>/…       送到指定的 blender worker（去掉前缀后原样转发）
- 其他地址          名单里只有一台时送到那一台；浏览器经 /_native/<名字>/ 选过的，以所选为准
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import unquote

import httpcore
from websockets.client import ClientProtocol
from websockets.frames import Opcode
from websockets.http11 import Response as WsResponse
from websockets.protocol import State
from websockets.uri import parse_uri

from app.core.access import Access, cross_site_origin
from app.core.config import Settings
from app.core.registry import Worker, WorkerRegistry
from app.tunnel.hub import NoTunnel, TargetUnavailable, TunnelError, TunnelHub
from app.tunnel.transport import NoTunnelError, TargetDownError, tunnel_url

log = logging.getLogger("bw.relay")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]

WORKER_COOKIE = "bw_worker"
# server 自己处理的地址：状态页、下载、选择 blender worker、看板数据、平台的健康检查
OWN_PATHS = ("/_relay", "/_dl", "/_native", "/api/board", "/vi/health")

_HOP_BY_HOP = {
    b"connection",
    b"keep-alive",
    b"proxy-authenticate",
    b"proxy-authorization",
    b"proxy-connection",
    b"te",
    b"trailers",
    b"transfer-encoding",
    b"upgrade",
}
_DROP_REQUEST = _HOP_BY_HOP | {
    b"host",
    b"expect",
    b"forwarded",
    b"x-forwarded-for",
    b"x-forwarded-host",
    b"x-forwarded-proto",
    b"x-forwarded-prefix",
}
_DROP_RESPONSE = _HOP_BY_HOP | {b"date", b"server"}


# httpcore 没有统一的异常基类，这里列出转发时可能遇到的全部种类
UPSTREAM_ERRORS = (
    httpcore.TimeoutException,
    httpcore.NetworkError,
    httpcore.ProtocolError,
    httpcore.ConnectionNotAvailable,
    httpcore.UnsupportedProtocol,
    TunnelError,
    OSError,
)


class _ClientGone(Exception):
    pass


@dataclass
class Route:
    worker: Worker
    target: str  # flamenco | local
    raw_target: bytes  # 送给 blender worker 的路径和查询串
    prefix: str  # 对外地址里的前缀，"" 或 "/w/<名字>"


@dataclass
class Reply:
    status: int
    message: str
    headers: list[tuple[bytes, bytes]] | None = None


def _header(scope: Scope, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1")
    return ""


class Relay:
    def __init__(
        self,
        settings: Settings,
        access: Access,
        registry: WorkerRegistry,
        hub: TunnelHub,
        pool: httpcore.AsyncConnectionPool,
        on_change: Callable[[str], None] | None = None,
    ):
        self.settings = settings
        self.access = access
        self.registry = registry
        self.hub = hub
        self.pool = pool
        # 有请求改动了某台 blender worker 上的东西（例如提交了任务）时调用，参数是它的名字
        self.on_change = on_change

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await self._http(scope, receive, send)
        elif scope["type"] == "websocket":
            await self._websocket(scope, receive, send)

    # ---- 决定送到哪里 ----

    def check_access(self, scope: Scope) -> Reply | None:
        if not self.access.configured:
            reason = self.access.error or "还没有配置允许访问的网段（BW_ALLOW）"
            return Reply(403, f"服务没有放行任何来源：{reason}。请管理员配置后重启。")
        ip = self.access.client_ip(scope)
        if not self.access.allowed(ip):
            return Reply(
                403,
                f"你的地址 {ip or '未知'} 不在允许访问的网段内。请连接公司内网或 VPN 后再试，仍然不行请联系管理员。",
            )
        if scope["type"] == "websocket" or scope.get("method") not in ("GET", "HEAD", "OPTIONS"):
            foreign = cross_site_origin(scope, set(), self.settings.public_url)
            if foreign:
                return Reply(403, f"拒绝了来自其他网站（{foreign}）的请求。")
        return None

    async def _find(self, slug: str) -> Worker | None:
        """按地址名找一台。server 刚启动、名单还不全时，稍等它的 daemon 重新连上来。"""
        worker = self.registry.get(slug)
        if worker is None and self.registry.settling:
            worker = await self.registry.wait_for(slug, self.settings.tunnel_wait_seconds)
        return worker

    def _missing(self, slug: str) -> Reply:
        if self.registry.settling:
            return Reply(
                503,
                f"server 刚启动不久，blender worker {slug} 还没有重新连上来。一般一分钟内会自动恢复，请稍后再试；"
                "一直不行就到那台机器上检查 daemon 是否在运行。",
            )
        names = "、".join(w.slug for w in self.registry.workers()) or "（现在一台也没有）"
        return Reply(
            404,
            f"没有叫 {slug} 的 blender worker。现在名单里有：{names}。\n"
            "如果它是刚装好的，请确认那台机器上的 daemon 已经启动并连上了 server；离线超过一天的会从名单里去掉。",
        )

    async def resolve(self, scope: Scope) -> Route | Reply:
        raw_path: bytes = scope.get("raw_path") or scope["path"].encode("utf-8")
        raw_path = raw_path.split(b"?", 1)[0]
        query: bytes = scope.get("query_string") or b""
        wants_page = scope.get("method") == "GET" and (
            "text/html" in _header(scope, b"accept") or _header(scope, b"sec-fetch-mode") == "navigate"
        )
        prefix = ""
        if raw_path == b"/w" or raw_path.startswith(b"/w/"):
            pieces = raw_path.split(b"/", 3)
            slug = unquote(pieces[2].decode("latin-1")) if len(pieces) > 2 else ""
            if not slug:
                return Reply(404, "地址不完整：/w/ 后面要跟 blender worker 的名字。可用的名字见状态页 /_relay/")
            worker = await self._find(slug)
            if worker is None:
                return self._missing(slug)
            if len(pieces) < 4:
                location = f"/w/{worker.slug}/" + (("?" + query.decode("latin-1")) if query else "")
                return Reply(307, "", [(b"location", location.encode("latin-1"))])
            prefix = f"/w/{worker.slug}"
            upstream = b"/" + pieces[3]
            if (upstream == b"/app" or upstream.startswith(b"/app/")) and wants_page:
                # Flamenco 自带的网页只认根路径：记住选的是哪一台，再跳到根路径下的同一个页面
                location = upstream + (b"?" + query if query else b"")
                cookie = f"{WORKER_COOKIE}={worker.slug}; Path=/; SameSite=Lax; HttpOnly"
                return Reply(303, "", [(b"location", location), (b"set-cookie", cookie.encode("latin-1"))])
        else:
            # server 自己的地址走到这里，说明访问方式不对（方法不支持，或者没有这个页面）：直接回答，不转给 blender worker
            own = unquote(raw_path.decode("latin-1"))
            if own == "/_tunnel" or own.startswith("/_tunnel/"):
                return Reply(426, "这个地址只供 blender worker 上的 daemon 连接。")
            if any(own == base or own.startswith(base + "/") for base in OWN_PATHS):
                return Reply(404, "server 上没有这个地址，或者它不支持这种访问方式。")
            chosen = ""
            cookie = _header(scope, b"cookie")
            if cookie and WORKER_COOKIE in cookie:
                jar: SimpleCookie = SimpleCookie()
                try:
                    jar.load(cookie)
                    morsel = jar.get(WORKER_COOKIE)
                    chosen = morsel.value if morsel else ""
                except Exception:
                    chosen = ""
            to_status_page = [(b"location", b"/_relay/")]
            if chosen:
                found = await self._find(chosen)
                if found is None:
                    # 之前选的那一台不在了：不能悄悄换成别的机器，让人回状态页重新选
                    forget = f"{WORKER_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax; HttpOnly".encode("latin-1")
                    if wants_page:
                        return Reply(303, "", [*to_status_page, (b"set-cookie", forget)])
                    missing = self._missing(chosen)
                    return Reply(missing.status, missing.message, [(b"set-cookie", forget)])
                worker = found
            else:
                only = self.registry.only()
                if only is None and self.registry.settling and not self.registry.workers():
                    only = await self.registry.wait_for(None, self.settings.tunnel_wait_seconds)
                if only is None:
                    if wants_page:
                        return Reply(303, "", to_status_page)
                    known = self.registry.workers()
                    if not known:
                        problems = "；".join(self.registry.problems)
                        return Reply(
                            503,
                            "还没有 blender worker 连上来。"
                            + (f"配置有问题：{problems}" if problems else "请在渲染用的机器上启动 daemon。"),
                        )
                    names = "、".join(f"/w/{w.slug}" for w in known)
                    return Reply(
                        409,
                        f"现在有 {len(known)} 台 blender worker，要在地址后面写明用哪一台：{names}",
                    )
                worker = only
            upstream = raw_path

        decoded = unquote(upstream.decode("latin-1"))
        if decoded.startswith("/_worker/") and decoded != "/_worker/healthz":
            return Reply(403, "这个地址只供 server 自己使用。")
        if decoded.startswith("/api/v3/worker/"):
            return Reply(403, "不允许经由 server 注册或冒充 Flamenco Worker。")
        target = "local" if decoded == "/_renders" or decoded.startswith(("/_renders/", "/_worker/")) else "flamenco"
        raw_target = upstream + (b"?" + query if query else b"")
        return Route(worker, target, raw_target, prefix)

    def upstream_headers(self, scope: Scope, route: Route) -> list[tuple[bytes, bytes]]:
        headers = [(k, v) for k, v in scope.get("headers") or [] if k not in _DROP_REQUEST]
        if _header(scope, b"transfer-encoding") and not _header(scope, b"content-length"):
            headers.append((b"transfer-encoding", b"chunked"))  # 请求体长度未知时按分块发给上游
        host = _header(scope, b"host") or "blender-worker"
        headers.append((b"host", host.encode("latin-1")))
        headers.append((b"x-forwarded-for", self.access.client_ip(scope).encode("latin-1")))
        headers.append((b"x-forwarded-host", host.encode("latin-1")))
        headers.append((b"x-forwarded-proto", self.access.scheme(scope).encode("latin-1")))
        if route.prefix:
            headers.append((b"x-forwarded-prefix", route.prefix.encode("latin-1")))
        return headers

    def describe_failure(self, exc: BaseException, worker: Worker) -> Reply:
        if isinstance(exc, (NoTunnelError, NoTunnel)):
            return Reply(
                502,
                f"blender worker {worker.slug} 现在没有连上 server。\n"
                "请确认那台机器已开机并已登录，daemon 在运行（在那台机器上执行 bash ~/blender-worker/doctor.sh blender-worker 可以检查）。",
            )
        if isinstance(exc, (TargetDownError, TargetUnavailable)):
            return Reply(
                502,
                f"blender worker {worker.slug} 已连上 server，但它上面的 Flamenco 没有响应：{exc}\n"
                "请在那台机器上检查 Flamenco Manager 是否在运行。",
            )
        if isinstance(exc, (httpcore.ReadTimeout, httpcore.WriteTimeout, httpcore.PoolTimeout)):
            return Reply(504, f"blender worker {worker.slug} 响应超时。")
        return Reply(502, f"转发到 blender worker {worker.slug} 时出错：{exc or exc.__class__.__name__}")

    # ---- HTTP ----

    async def _reply(self, send: Send, reply: Reply) -> None:
        body = (reply.message + "\n").encode("utf-8") if reply.message else b""
        headers = [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]
        headers += reply.headers or []
        await send({"type": "http.response.start", "status": reply.status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        denied = self.check_access(scope)
        if denied is not None:
            return await self._reply(send, denied)
        route = await self.resolve(scope)
        if isinstance(route, Reply):
            return await self._reply(send, route)

        has_body = bool(_header(scope, b"transfer-encoding")) or _header(scope, b"content-length") not in ("", "0")
        started = False
        finished = False
        task = asyncio.current_task()
        gone = False
        watcher: asyncio.Task[None] | None = None

        async def request_body() -> AsyncIterator[bytes]:
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    raise _ClientGone()
                chunk = message.get("body", b"")
                if chunk:
                    yield chunk
                if not message.get("more_body", False):
                    return

        async def watch_disconnect() -> None:
            # 请求体已经收完，之后 receive() 只会在对方断开时返回
            nonlocal gone
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    if finished:
                        return  # 响应已经发完，这只是正常收尾
                    gone = True
                    if task is not None:
                        task.cancel()
                    return

        timeouts = {
            "connect": None,
            "pool": None,
            "read": self.settings.upstream_read_timeout_seconds,
            "write": self.settings.upstream_read_timeout_seconds,
        }
        try:
            async with self.pool.stream(
                scope["method"],
                tunnel_url(route.worker.slug, route.target, route.raw_target),
                headers=self.upstream_headers(scope, route),
                content=request_body() if has_body else None,
                extensions={"timeout": timeouts},
            ) as response:
                headers = [(k.lower(), v) for k, v in response.headers if k.lower() not in _DROP_RESPONSE]
                if self.on_change is not None and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
                    # 对方已经处理完这个请求。要赶在答复发回去之前通知：调用方收到答复后马上去看，应当看到新的状态
                    self.on_change(route.worker.slug)
                started = True
                await send({"type": "http.response.start", "status": response.status, "headers": headers})
                watcher = asyncio.create_task(watch_disconnect())
                async for chunk in response.aiter_stream():
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                finished = True
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        except _ClientGone:
            return
        except asyncio.CancelledError:
            if gone:
                # 对方中途断开：收尾即可，不算错误
                if task is not None and hasattr(task, "uncancel"):
                    task.uncancel()
                return
            raise
        except UPSTREAM_ERRORS as exc:
            if started:
                # 响应已经发出一部分：只能中断连接，让对方知道内容不完整
                log.warning("转发 %s %s 中途失败：%s", scope["method"], scope["path"], exc or exc.__class__.__name__)
                raise
            await self._reply(send, self.describe_failure(exc, route.worker))
        finally:
            if watcher is not None:
                watcher.cancel()

    # ---- WebSocket（Flamenco 网页的实时更新用到） ----

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        await receive()  # websocket.connect
        route = self.check_access(scope) or await self.resolve(scope)
        if isinstance(route, Reply):
            await send({"type": "websocket.close", "code": 1008, "reason": route.message[:120]})
            return
        try:
            exchange = await self.hub.claim(route.worker.slug, "flamenco")
        except TunnelError:
            await send({"type": "websocket.close", "code": 1013})
            return

        protocol = ClientProtocol(
            parse_uri("ws://flamenco" + route.raw_target.decode("latin-1")),
            subprotocols=list(scope.get("subprotocols") or []) or None,
            max_size=None,
        )

        async def flush() -> None:
            for data in protocol.data_to_send():
                if data:
                    await exchange.write(data)

        try:
            request = protocol.connect()
            for name in (b"cookie", b"origin", b"user-agent"):
                value = _header(scope, name)
                if value:
                    request.headers[name.decode()] = value
            protocol.send_request(request)
            await flush()

            # 等上游完成握手
            accepted = False
            pending: list[Any] = []
            while not accepted:
                data = await exchange.read(10)
                if data:
                    protocol.receive_data(data)
                else:
                    protocol.receive_eof()
                for event in protocol.events_received():
                    if isinstance(event, WsResponse):
                        accepted = protocol.handshake_exc is None and protocol.state is State.OPEN
                        if not accepted:
                            await send({"type": "websocket.close", "code": 1011})
                            return
                    else:
                        pending.append(event)
                if not data and not accepted:
                    await send({"type": "websocket.close", "code": 1011})
                    return
            await send({"type": "websocket.accept", "subprotocol": protocol.subprotocol})

            fragments: list[bytes] = []
            kind: Opcode | None = None

            async def deliver(frame: Any) -> bool:
                """把上游来的一帧交给浏览器；返回 False 表示上游要关闭了。"""
                nonlocal fragments, kind
                if frame.opcode in (Opcode.TEXT, Opcode.BINARY, Opcode.CONT):
                    if frame.opcode is not Opcode.CONT:
                        kind, fragments = frame.opcode, []
                    fragments.append(bytes(frame.data))
                    if frame.fin:
                        payload = b"".join(fragments)
                        fragments = []
                        if kind is Opcode.TEXT:
                            await send({"type": "websocket.send", "text": payload.decode("utf-8", "replace")})
                        else:
                            await send({"type": "websocket.send", "bytes": payload})
                elif frame.opcode is Opcode.CLOSE:
                    return False
                return True

            async def from_upstream() -> None:
                for event in pending:
                    if not await deliver(event):
                        return
                while True:
                    data = await exchange.read()
                    if data:
                        protocol.receive_data(data)
                    else:
                        protocol.receive_eof()
                    for event in protocol.events_received():
                        if not await deliver(event):
                            await flush()
                            return
                    await flush()
                    if not data:
                        return

            async def from_client() -> None:
                while True:
                    message = await receive()
                    if message["type"] == "websocket.disconnect":
                        if protocol.state is State.OPEN:
                            protocol.send_close(1000)
                            await flush()
                        return
                    if message.get("text") is not None:
                        protocol.send_text(message["text"].encode("utf-8"))
                    elif message.get("bytes") is not None:
                        protocol.send_binary(message["bytes"])
                    await flush()

            tasks = [asyncio.create_task(from_upstream()), asyncio.create_task(from_client())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if tasks[0] in done:
                    code = protocol.close_code or 1000
                    await send(
                        {
                            "type": "websocket.close",
                            "code": code if 1000 <= code < 5000 and code not in (1005, 1006) else 1000,
                        }
                    )
            finally:
                for item in tasks:
                    item.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except (TunnelError, asyncio.TimeoutError, OSError):
            try:
                await send({"type": "websocket.close", "code": 1011})
            except Exception:
                pass
        finally:
            await exchange.close()
