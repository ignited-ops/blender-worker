"""隧道：blender worker 上的 daemon 主动连进来，server 在这些连接上把请求送过去。

一条连接同一时间只承载一次请求，用完放回去复用。约定如下（文本帧是 JSON 控制消息，二进制帧是数据）：

    server → daemon   {"op":"open","id":N,"target":"flamenco"|"local"}
    daemon → server   {"op":"ready","id":N} 或 {"op":"error","id":N,"message":"…"}
    双向              二进制帧：这次请求的原始字节
    双向              {"op":"ack","id":N,"n":字节数}   对端已经消费掉这么多，可以继续发
    daemon → server   {"op":"eof","id":N}             本机目标已经发完
    server → daemon   {"op":"close","id":N}           这次请求结束
    daemon → server   {"op":"closed","id":N}          已收尾，连接可以复用

数据按额度发送（ack），而不是靠连接本身的拥塞，这样读连接的一侧始终在读，保活的 ping/pong 不会被大文件堵住。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections import deque
from typing import Any
from urllib.parse import unquote

from starlette.responses import PlainTextResponse
from starlette.websockets import WebSocket

from app.core.access import bearer_token
from app.core.registry import JoinRefused, WorkerRegistry

log = logging.getLogger("bw.tunnel")

PROTOCOL = 3
CHUNK = 64 * 1024
WINDOW = 4 * 1024 * 1024
ACK_EVERY = 512 * 1024
ACTIVATE_TIMEOUT = 3.0
RELEASE_TIMEOUT = 5.0


class TunnelError(Exception):
    pass


class NoTunnel(TunnelError):
    """这台 blender worker 目前没有可用的连接。"""


class TargetUnavailable(TunnelError):
    """连接是通的，但 blender worker 上的目标（通常是 Flamenco）没有响应。"""


class TunnelLost(TunnelError):
    """请求进行到一半，连接断了。"""


class _Credit:
    def __init__(self, window: int):
        self._avail = window
        self._event = asyncio.Event()
        self._failed = False

    async def take(self, n: int) -> None:
        while self._avail < n:
            if self._failed:
                raise TunnelLost("和 blender worker 的连接断开了")
            self._event.clear()
            await self._event.wait()
        self._avail -= n

    def give(self, n: int) -> None:
        self._avail += n
        self._event.set()

    def fail(self) -> None:
        self._failed = True
        self._event.set()


class Exchange:
    """一次请求用的字节流。"""

    def __init__(self, link: "TunnelLink", xid: int):
        self.link = link
        self.xid = xid
        self._inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._credit = _Credit(WINDOW)
        self._consumed = 0
        self._eof = False
        self.finished = False

    async def read(self, timeout: float | None = None) -> bytes:
        """读下一段数据；对端发完时返回空串。"""
        if self._eof:
            return b""
        item = await asyncio.wait_for(self._inbox.get(), timeout)
        if item is None:
            self._inbox.put_nowait(None)
            raise TunnelLost("和 blender worker 的连接断开了")
        if not item:
            self._eof = True
            return b""
        self._consumed += len(item)
        if self._consumed >= ACK_EVERY:
            n, self._consumed = self._consumed, 0
            await self.link.send_json({"op": "ack", "id": self.xid, "n": n})
        return item

    async def write(self, data: bytes) -> None:
        if self.finished:
            raise TunnelLost("这次请求已经结束")
        view = memoryview(data)
        for offset in range(0, len(view), CHUNK):
            chunk = bytes(view[offset : offset + CHUNK])
            await self._credit.take(len(chunk))
            await self.link.send_bytes(chunk)

    async def close(self) -> None:
        if self.finished:
            return
        self.finished = True
        # 即使处理这次请求的协程被取消，也要把连接收尾，否则这条连接就废了
        await asyncio.shield(self.link.hub._release(self.link, self))


class TunnelLink:
    """daemon 连进来的一条连接。"""

    def __init__(self, hub: "TunnelHub", slug: str, instance: str, websocket: WebSocket):
        self.hub = hub
        self.slug = slug
        self.instance = instance
        self.ws = websocket
        self.remote = websocket.client.host if websocket.client else ""
        self.connected_at = time.time()
        self.alive = True
        self.exchange: Exchange | None = None
        self._send_lock = asyncio.Lock()
        self._next_id = 0
        self._waiting: dict[tuple[str, int], asyncio.Future[dict[str, Any]]] = {}

    async def send_json(self, obj: dict[str, Any]) -> None:
        if not self.alive:
            raise TunnelLost("和 blender worker 的连接断开了")
        try:
            async with self._send_lock:
                await self.ws.send_text(json.dumps(obj, separators=(",", ":")))
        except TunnelError:
            raise
        except Exception as exc:
            raise TunnelLost("和 blender worker 的连接断开了") from exc

    async def send_bytes(self, data: bytes) -> None:
        if not self.alive:
            raise TunnelLost("和 blender worker 的连接断开了")
        try:
            async with self._send_lock:
                await self.ws.send_bytes(data)
        except TunnelError:
            raise
        except Exception as exc:
            raise TunnelLost("和 blender worker 的连接断开了") from exc

    def _expect(self, kinds: tuple[str, ...], xid: int) -> asyncio.Future[dict[str, Any]]:
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        for kind in kinds:
            self._waiting[(kind, xid)] = future
        return future

    def _forget(self, kinds: tuple[str, ...], xid: int) -> None:
        for kind in kinds:
            self._waiting.pop((kind, xid), None)

    async def read_loop(self) -> None:
        try:
            while True:
                message = await self.ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                data = message.get("bytes")
                if data is not None:
                    ex = self.exchange
                    if ex is not None and not ex.finished and data:
                        ex._inbox.put_nowait(data)
                    continue
                text = message.get("text")
                if text is not None:
                    self._on_control(text)
        finally:
            self._lost()

    def _on_control(self, text: str) -> None:
        try:
            msg = json.loads(text)
            op = msg["op"]
            xid = int(msg.get("id", -1))
        except (ValueError, KeyError, TypeError):
            return
        future = self._waiting.pop((op, xid), None)
        if future is not None:
            if not future.done():
                future.set_result(msg)
            return
        ex = self.exchange
        if ex is None or ex.xid != xid:
            return
        if op == "ack":
            ex._credit.give(int(msg.get("n", 0)))
        elif op == "eof" and not ex.finished:
            ex._inbox.put_nowait(b"")

    def _lost(self) -> None:
        self.alive = False
        for future in self._waiting.values():
            if not future.done():
                future.set_exception(TunnelLost("和 blender worker 的连接断开了"))
        self._waiting.clear()
        ex = self.exchange
        if ex is not None:
            ex._credit.fail()
            ex._inbox.put_nowait(None)
        self.hub._remove(self)

    async def kill(self) -> None:
        if not self.alive:
            return
        self.alive = False
        self.hub._remove(self)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.ws.close(code=1011), 2)

    async def open(self, target: str) -> Exchange:
        self._next_id += 1
        xid = self._next_id
        ex = Exchange(self, xid)
        self.exchange = ex
        future = self._expect(("ready", "error"), xid)
        try:
            await self.send_json({"op": "open", "id": xid, "target": target})
            reply = await asyncio.wait_for(future, ACTIVATE_TIMEOUT)
        finally:
            self._forget(("ready", "error"), xid)
        if reply.get("op") == "error":
            self.exchange = None
            raise TargetUnavailable(str(reply.get("message") or "目标没有响应"))
        return ex


class _Pool:
    def __init__(self) -> None:
        self.links: set[TunnelLink] = set()
        self.idle: deque[TunnelLink] = deque()
        self.arrived = asyncio.Event()
        # 这台 blender worker 从什么时候起一直在线。daemon 会定期换连接，所以不能用某一条连接的建立时间。
        self.online_since: float | None = None


class TunnelHub:
    def __init__(self, registry: WorkerRegistry, wait_seconds: float = 5.0):
        self.registry = registry
        self.wait_seconds = wait_seconds
        self.instance_id = secrets.token_hex(4)
        self._pools: dict[str, _Pool] = {}
        self._rejected_at: dict[str, float] = {}

    # ---- 状态 ----

    def _pool(self, slug: str) -> _Pool:
        pool = self._pools.get(slug)
        if pool is None:
            pool = self._pools[slug] = _Pool()
        return pool

    def online(self, slug: str) -> bool:
        pool = self._pools.get(slug)
        return bool(pool and pool.links)

    def stats(self, slug: str) -> dict[str, Any]:
        pool = self._pools.get(slug)
        links = len(pool.links) if pool else 0
        return {
            "online": bool(links),
            "links": links,
            "idle": len(pool.idle) if pool else 0,
            "connected_since": pool.online_since if pool and links else None,
        }

    # ---- daemon 连进来 ----

    async def endpoint(self, websocket: WebSocket) -> None:
        """daemon 连进来。口令对、名字不和别的机器重复，就登记成一台 blender worker。"""
        headers = websocket.headers
        remote = websocket.client.host if websocket.client else ""
        name = unquote(headers.get("x-daemon-name", ""))
        instance = headers.get("x-daemon-id", "")
        version = headers.get("user-agent", "").removeprefix("bw-daemon/")[:20]
        probing = bool(headers.get("x-tunnel-probe"))
        try:
            if not self.registry.token_ok(bearer_token(websocket.scope.get("headers") or [])):
                problems = self.registry.problems
                if problems:
                    raise JoinRefused(503, "server 这边的问题：" + problems[0])
                raise JoinRefused(401, "口令不对：这台 blender worker 的 BW_TOKEN 要和 server 上的 BW_TOKEN 一致")
            candidate = self.registry.check(name, instance, remote=remote, note=not probing)
        except JoinRefused as exc:
            await self._deny(websocket, remote, exc)
            return
        accepted = [
            (b"x-tunnel-instance", self.instance_id.encode()),
            (b"x-tunnel-worker", candidate.slug.encode()),
            (b"x-tunnel-protocol", str(PROTOCOL).encode()),
        ]
        if probing:
            # daemon 的 check 命令：只是来确认地址、口令、名字和 WebSocket 通路。答复之后就断开，
            # 不登记，也不放进连接池，免得真有请求被派到这条马上要关的连接上
            await websocket.accept(headers=[*accepted, (b"x-tunnel-probe", b"ok")])
            with contextlib.suppress(Exception):
                answer = {
                    "op": "probe",
                    "worker": candidate.slug,
                    "name": candidate.name,
                    "online": self.online(candidate.slug),
                }
                await websocket.send_text(json.dumps(answer, ensure_ascii=False))
                await websocket.close(code=1000)
            return
        await websocket.accept(headers=accepted)
        # 从这里到放进连接池之间不能有等待：名单和连接池要一起变
        try:
            worker = self.registry.enlist(name, instance, remote=remote, version=version)
        except JoinRefused:
            # 握手的这一瞬间，另一台同名的机器抢先连上了。断开即可：daemon 重连时会收到写明原因的拒绝
            with contextlib.suppress(Exception):
                await websocket.close(code=1008, reason="name taken")
            return
        link = TunnelLink(self, worker.slug, instance, websocket)
        pool = self._pool(worker.slug)
        first = not pool.links
        pool.links.add(link)
        pool.idle.append(link)
        pool.arrived.set()
        if first:
            pool.online_since = link.connected_at
            self.registry.connected(worker.slug)
            log.info(
                "blender worker %s 已连上（名字 %s，来自 %s）", worker.slug, worker.name, link.remote or "未知地址"
            )
        await link.read_loop()

    async def _deny(self, websocket: WebSocket, remote: str, refusal: JoinRefused) -> None:
        now = time.monotonic()
        if now - self._rejected_at.get(remote, 0) > 60:  # 同一来源一分钟只记一次，避免刷屏
            self._rejected_at[remote] = now
            log.warning("拒绝了来自 %s 的隧道连接：%s", remote or "?", refusal.message)
        if len(self._rejected_at) > 1000:
            self._rejected_at.clear()
        try:
            await websocket.send_denial_response(PlainTextResponse(refusal.message + "\n", status_code=refusal.status))
        except RuntimeError:
            await websocket.close(code=1008)

    def _remove(self, link: TunnelLink) -> None:
        pool = self._pools.get(link.slug)
        if pool is None:
            return
        had = link in pool.links
        pool.links.discard(link)
        with contextlib.suppress(ValueError):
            pool.idle.remove(link)
        if had and not pool.links:
            pool.online_since = None
            self.registry.disconnected(link.slug)
            log.warning("blender worker %s 的连接已全部断开", link.slug)

    async def close_all(self) -> None:
        for pool in list(self._pools.values()):
            for link in list(pool.links):
                await link.kill()

    # ---- 发起一次请求 ----

    async def claim(self, slug: str, target: str = "flamenco") -> Exchange:
        pool = self._pool(slug)
        deadline = time.monotonic() + self.wait_seconds
        while True:
            link: TunnelLink | None = None
            while pool.idle:
                candidate = pool.idle.pop()  # 最近用过的那条最可能还活着
                if candidate.alive:
                    link = candidate
                    break
            if link is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise NoTunnel(slug)
                pool.arrived.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(pool.arrived.wait(), remaining)
                continue
            try:
                return await link.open(target)
            except TargetUnavailable:
                if link.alive:
                    pool.idle.append(link)
                    pool.arrived.set()
                raise
            except (asyncio.TimeoutError, TunnelLost):
                await link.kill()  # 这条连接没有回应：丢掉，换下一条
            except BaseException:
                await asyncio.shield(link.kill())
                raise

    async def _release(self, link: TunnelLink, ex: Exchange) -> None:
        if not link.alive:
            return
        future = link._expect(("closed",), ex.xid)
        try:
            await link.send_json({"op": "close", "id": ex.xid})
            await asyncio.wait_for(future, RELEASE_TIMEOUT)
        except (asyncio.TimeoutError, TunnelError):
            await link.kill()
            return
        finally:
            link._forget(("closed",), ex.xid)
        link.exchange = None
        pool = self._pool(link.slug)
        if link.alive and link in pool.links:
            pool.idle.append(link)
            pool.arrived.set()
