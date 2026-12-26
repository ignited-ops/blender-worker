"""让 httpcore 把隧道当成普通的网络连接来用。

这样 HTTP 的细节（分块、长度、头部解析）都交给成熟的库，转发和管理接口共用同一套访问 blender worker 的方式。
地址里的主机名写成 "<blender worker 的名字>.<目标>"，目标是 flamenco（本机 Flamenco）或 local（daemon 自己的接口）。
"""

from __future__ import annotations

import asyncio
import typing

import httpcore

from app.tunnel.hub import Exchange, NoTunnel, TargetUnavailable, TunnelError, TunnelHub


class NoTunnelError(httpcore.ConnectError):
    """这台 blender worker 没有连上来。"""


class TargetDownError(httpcore.ConnectError):
    """blender worker 连着，但它上面的目标没有响应。"""


class TunnelStream(httpcore.AsyncNetworkStream):
    def __init__(self, exchange: Exchange):
        self._exchange = exchange
        self._buffer = b""

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if not self._buffer:
            try:
                self._buffer = await self._exchange.read(timeout)
            except asyncio.TimeoutError as exc:
                raise httpcore.ReadTimeout("blender worker 迟迟没有返回数据") from exc
            except TunnelError as exc:
                raise httpcore.ReadError(str(exc)) from exc
        data, self._buffer = self._buffer[:max_bytes], self._buffer[max_bytes:]
        return data

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        try:
            await asyncio.wait_for(self._exchange.write(buffer), timeout)
        except asyncio.TimeoutError as exc:
            raise httpcore.WriteTimeout("blender worker 迟迟没有接收数据") from exc
        except TunnelError as exc:
            raise httpcore.WriteError(str(exc)) from exc

    async def aclose(self) -> None:
        await self._exchange.close()

    def get_extra_info(self, info: str) -> typing.Any:
        return None


class TunnelBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, hub: TunnelHub):
        self._hub = hub

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        slug, _, target = host.partition(".")
        try:
            exchange = await self._hub.claim(slug, target or "flamenco")
        except NoTunnel as exc:
            raise NoTunnelError(slug) from exc
        except TargetUnavailable as exc:
            raise TargetDownError(str(exc)) from exc
        return TunnelStream(exchange)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def build_pool(hub: TunnelHub) -> httpcore.AsyncConnectionPool:
    # 不让 httpcore 自己保留空闲连接：一次请求结束就把隧道连接还给 hub，由 hub 负责复用
    return httpcore.AsyncConnectionPool(
        network_backend=TunnelBackend(hub),
        http1=True,
        http2=False,
        max_connections=None,
        max_keepalive_connections=0,
        retries=0,
    )


def tunnel_url(slug: str, target: str, raw_target: bytes) -> httpcore.URL:
    return httpcore.URL(scheme=b"http", host=f"{slug}.{target}".encode(), port=80, target=raw_target)
