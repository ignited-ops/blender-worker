"""看板访问各台 blender worker 的方式：和转发走同一条隧道，不需要额外的网络通路。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable

import httpcore

from app.relay.proxy import UPSTREAM_ERRORS
from app.tunnel.hub import TunnelHub
from app.tunnel.transport import NoTunnelError, TargetDownError, tunnel_url


class WorkerCallError(Exception):
    """访问某台 blender worker 失败。code 给程序分类用，message 给人看。"""

    def __init__(self, code: str, message: str, status: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class WorkerClient:
    def __init__(self, hub: TunnelHub, pool: httpcore.AsyncConnectionPool):
        self.hub = hub
        self.pool = pool

    async def call(
        self,
        slug: str,
        method: str,
        path: str,
        *,
        target: str = "flamenco",
        body: Any = None,
        timeout: float = 15.0,
    ) -> tuple[int, Any]:
        """发一个请求，返回（状态码，内容）。内容是 JSON 时已解析，否则是文本。"""
        if not self.hub.online(slug):
            raise WorkerCallError("offline", f"blender worker {slug} 现在没有连上 server", 503)
        headers = [(b"host", b"blender-worker"), (b"accept", b"application/json"), (b"user-agent", b"bw-board")]
        content = None
        if body is not None:
            content = json.dumps(body).encode("utf-8")
            headers += [(b"content-type", b"application/json"), (b"content-length", str(len(content)).encode())]
        try:
            response = await self.pool.request(
                method,
                tunnel_url(slug, target, path.encode("utf-8")),
                headers=headers,
                content=content,
                extensions={"timeout": {"connect": None, "pool": None, "read": timeout, "write": timeout}},
            )
        except NoTunnelError as exc:
            raise WorkerCallError("offline", f"blender worker {slug} 现在没有连上 server", 503) from exc
        except TargetDownError as exc:
            raise WorkerCallError("flamenco_down", f"blender worker {slug} 上的 Flamenco 没有响应", 502) from exc
        except (httpcore.ReadTimeout, httpcore.WriteTimeout, asyncio.TimeoutError) as exc:
            raise WorkerCallError("timeout", f"blender worker {slug} 响应超时", 504) from exc
        except UPSTREAM_ERRORS as exc:
            raise WorkerCallError(
                "unreachable", f"访问 blender worker {slug} 出错：{exc or exc.__class__.__name__}", 502
            ) from exc

        raw = response.content
        content_type = ""
        for name, value in response.headers:
            if name.lower() == b"content-type":
                content_type = value.decode("latin-1")
        if "json" in content_type and raw:
            try:
                return response.status, json.loads(raw)
            except ValueError:
                pass
        return response.status, raw.decode("utf-8", "replace")

    async def get_json(self, slug: str, path: str, *, target: str = "flamenco", timeout: float = 15.0) -> Any:
        status, data = await self.call(slug, "GET", path, target=target, timeout=timeout)
        if status != 200 or not isinstance(data, (dict, list)):
            raise WorkerCallError(
                "bad_response", f"blender worker {slug} 返回了意外的结果（HTTP {status}）：{_brief(data)}", 502
            )
        return data


def _brief(data: Any) -> str:
    if isinstance(data, dict):
        data = data.get("message") or data.get("error") or data
    return str(data)[:200]


class TtlCache:
    """很短的缓存：几个人同时开着看板时，不必对同一台 blender worker 重复查询。"""

    def __init__(self) -> None:
        self._values: dict[str, tuple[float, Any]] = {}
        self._pending: dict[str, asyncio.Future[Any]] = {}

    async def get(self, key: str, ttl: float, load: Callable[[], Awaitable[Any]], fresh: bool = False) -> Any:
        now = time.monotonic()
        hit = self._values.get(key)
        if hit is not None and not fresh and now - hit[0] < ttl:
            return hit[1]
        pending = self._pending.get(key)
        if pending is not None:
            return await asyncio.shield(pending)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        try:
            value = await load()
        except BaseException as exc:
            if not future.cancelled():
                future.set_exception(exc)
                future.exception()  # 没有别人在等时，避免“异常没有被取走”的告警
            raise
        else:
            self._values[key] = (time.monotonic(), value)
            future.set_result(value)
            return value
        finally:
            self._pending.pop(key, None)

    def drop(self, key: str) -> None:
        self._values.pop(key, None)
