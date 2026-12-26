#!/usr/bin/env python3
"""服务入口。

必需的部分只有“转发”：daemon 从 /_tunnel 连进来（连上就自动登记成一台 blender worker），
agent worker 的请求经这些连接送到 blender worker。看板数据（/api/board）和状态页（/_relay/）是只读的附加功能，
它们出错不影响转发。server 不保存任何数据，也不需要数据库。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from app.board.flamenco import WorkerClient
from app.board.service import BoardService
from app.core.access import Access
from app.core.config import Settings
from app.core.registry import WorkerRegistry
from app.relay.pages import build_router
from app.relay.proxy import Relay
from app.tunnel.hub import TunnelHub
from app.tunnel.transport import build_pool

VERSION = "0.3.0"

log = logging.getLogger("bw")


def _setup_logging() -> None:
    logger = logging.getLogger("bw")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False


def create_app(settings: Settings | None = None) -> FastAPI:
    _setup_logging()
    settings = settings or Settings()
    access = Access(settings.allow, settings.trust_forwarded_for)
    registry = WorkerRegistry(settings.token, settings.offline_keep_hours * 3600, settings.settle_seconds)
    hub = TunnelHub(registry, settings.tunnel_wait_seconds)
    pool = build_pool(hub)
    board = BoardService(registry, hub, WorkerClient(hub, pool), VERSION)
    relay = Relay(settings, access, registry, hub, pool, on_change=board.touched)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        log.info(
            "启动：版本 %s，实例 %s，放行网段 %s。blender worker 的 daemon 连上来后会自动登记",
            VERSION,
            hub.instance_id,
            access.describe() or "未配置（所有请求都会被拒绝）",
        )
        for problem in [*registry.problems, *([access.error] if access.error else [])]:
            log.error("配置问题：%s", problem)
        yield
        await hub.close_all()
        await pool.aclose()

    app = FastAPI(
        title="blender-worker server",
        version=VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.access = access
    app.state.registry = registry
    app.state.hub = hub
    app.state.pool = pool
    app.state.board = board

    app.add_api_websocket_route("/_tunnel", hub.endpoint)
    app.include_router(build_router(settings, access, registry, hub, board))

    # 其余所有地址都交给转发
    app.mount("/", relay)
    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run("app.app:app", host="0.0.0.0", port=8080, log_level="info")
