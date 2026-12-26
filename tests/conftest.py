"""测试用的公共部件：假的 Flamenco、进程内启动的 server 和 daemon。"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.app import create_app  # noqa: E402
from app.core.config import Settings  # noqa: E402
from daemon import bw_daemon  # noqa: E402

TOKEN = "test-token-0123456789abcdef"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    # 测试不受开发机上的配置和公司代理影响
    for name in list(os.environ):
        if name.startswith("BW_") or name.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
    # daemon 的机器编号默认存在用户目录里：测试时改到临时目录，不在开发机上留文件
    monkeypatch.setenv("BW_ID_FILE", str(tmp_path_factory.mktemp("daemon-id") / "daemon-id"))


class Served:
    """在当前事件循环里跑一个 uvicorn。"""

    def __init__(self, app: Any, **config: Any):
        self.app = app
        # 和正式部署一致：不让应用服务器自己解读 X-Forwarded-*，来源地址只由 BW_TRUST_FORWARDED_FOR 决定
        config.setdefault("proxy_headers", False)
        config.setdefault("port", 0)  # 默认由系统挑一个空闲端口；要在原来的端口上重新起来时才指定
        self.config = uvicorn.Config(app, host="127.0.0.1", log_level="warning", lifespan="on", **config)
        self.server = uvicorn.Server(self.config)
        self.task: asyncio.Task[None] | None = None
        self.port = 0

    async def start(self) -> "Served":
        serve = getattr(self.server, "_serve", None) or self.server.serve
        self.task = asyncio.create_task(serve())
        for _ in range(500):
            if self.server.started:
                break
            if self.task.done():
                self.task.result()
            await asyncio.sleep(0.01)
        assert self.server.started, "uvicorn 没有启动"
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        # 正常退出（不强制）：让应用的收尾逻辑也跑一遍
        self.server.should_exit = True
        if self.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self.task), 10)
            except asyncio.TimeoutError:
                self.server.force_exit = True
                with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                    await asyncio.wait_for(self.task, 5)


def pattern(size: int, block: int = 1 << 20) -> AsyncIterator[bytes]:
    """生成可复现的数据流，用来校验大文件有没有传错。"""

    async def gen() -> AsyncIterator[bytes]:
        sent = 0
        index = 0
        while sent < size:
            piece = hashlib.sha256(str(index).encode()).digest() * (block // 32)
            piece = piece[: min(block, size - sent)]
            sent += len(piece)
            index += 1
            yield piece

    return gen()


def pattern_sha256(size: int, block: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    sent = 0
    index = 0
    while sent < size:
        piece = hashlib.sha256(str(index).encode()).digest() * (block // 32)
        piece = piece[: min(block, size - sent)]
        digest.update(piece)
        sent += len(piece)
        index += 1
    return digest.hexdigest()


# 和真实的 Flamenco 3.9 一致：Simple Blender Render 这种任务认识的设置
JOB_TYPE_KEYS = (
    "frames",
    "chunk_size",
    "render_output_root",
    "add_path_components",
    "render_output_path",
    "blendfile",
    "fps",
    "format",
    "image_file_extension",
    "has_previews",
    "scene",
)


def frame_count(frames: str) -> int:
    total = 0
    for piece in frames.split(","):
        first, _, last = piece.partition("-")
        total += int(last or first) - int(first) + 1
    return total


class FakeFlamenco:
    """只实现测试需要的行为，不是 Flamenco 的仿制品。

    读的部分供看板用（版本、Worker、任务清单）；写的部分供提交脚本用（Shaman 上传、提交任务）。
    """

    def __init__(self, name: str = "fake"):
        self.name = name
        self.release = asyncio.Event()
        self.produced = 0
        self.jobs: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, list[dict[str, Any]]] = {}
        self.seen: list[tuple[str, str]] = []  # 到达这里的每一个请求：(方法, 路径)
        self.job_type_keys: tuple[str, ...] = JOB_TYPE_KEYS
        self.worker_status = "awake"  # 这台上的 Flamenco Worker 的状态
        self.status_change = ""  # 有人请求它改成什么状态（Worker 下次取任务时才生效）
        self.status_requests: list[dict[str, Any]] = []  # 收到的“请求改变状态”，原样
        self.status_requests_fail = False  # 让“请求改变状态”失败一次看看调用方怎么办
        self.jobs_delay = 0.0  # 任务清单过多久才回答：模拟一台很慢的机器
        self.stored: dict[str, int] = {}  # Shaman 里已经有的文件：sha256 → 大小
        self.uploads: list[str] = []  # 传上来的文件（原来的相对路径）
        self.checkouts: list[dict[str, Any]] = []
        self.submitted: list[dict[str, Any]] = []  # 提交上来的任务，原样
        # 提交的任务被查询几次之后结束（None 表示一直排队），以及结束时的状态
        self.finish_after: int | None = None
        self.finish_status = "completed"
        self.polls: dict[str, int] = {}
        routes = Starlette(
            routes=[
                Route("/api/v3/version", self.version),
                Route("/api/v3/worker-mgt/workers", self.workers),
                Route("/api/v3/worker-mgt/workers/{worker_id}", self.worker),
                Route("/api/v3/worker-mgt/workers/{worker_id}/setstatus", self.set_worker_status, methods=["POST"]),
                Route("/api/v3/jobs", self.jobs_endpoint, methods=["GET", "POST"]),
                Route("/api/v3/jobs/type/{name}", self.job_type),
                Route("/api/v3/jobs/{job_id}", self.job),
                Route("/api/v3/jobs/{job_id}/tasks", self.job_tasks),
                Route("/api/v3/tasks/{task_id}/logtail", self.logtail),
                Route("/api/v3/shaman/checkout/requirements", self.shaman_requirements, methods=["POST"]),
                Route("/api/v3/shaman/checkout/create", self.shaman_checkout, methods=["POST"]),
                Route("/api/v3/shaman/files/{sha}/{size:int}", self.shaman_upload, methods=["POST"]),
                Route("/echo", self.echo, methods=["GET", "POST", "PUT", "DELETE"]),
                Route("/echo/{rest:path}", self.echo, methods=["GET", "POST", "PUT", "DELETE"]),
                Route("/upload", self.upload, methods=["POST"]),
                Route("/stream", self.stream),
                Route("/big", self.big),
                Route("/status/{code:int}", self.status),
                Route("/cookies", self.cookies),
                WebSocketRoute("/ws", self.ws),
            ]
        )

        async def recording(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                self.seen.append((scope["method"], scope["path"]))
            await routes(scope, receive, send)

        self.app = recording

    def add_job(
        self,
        job_id: str,
        name: str,
        status: str,
        done: int = 0,
        total: int = 10,
        updated: str = "2026-12-25T10:00:00Z",
        user: str = "alice",
        output: str = "",
        priority: int = 50,
        created: str = "2026-12-25T09:00:00Z",
    ) -> dict[str, Any]:
        job = {
            "id": job_id,
            "name": name,
            "type": "simple-blender-render",
            "status": status,
            "priority": priority,
            "activity": f"Changed to status '{status}'",
            "created": created,
            "updated": updated,
            "steps_completed": done,
            "steps_total": total,
            "submitter_platform": "darwin",
            "settings": {"frames": "1-10", "render_output_path": output},
            "metadata": {"user.name": user, "project": "demo"},
        }
        self.jobs[job_id] = job
        self.tasks[job_id] = [
            {
                "id": f"{job_id}-t{i}",
                "name": f"render-{i}",
                "status": "completed" if i < done else "queued",
                "index_in_job": i,
                "priority": 50,
                "task_type": "blender",
                "updated": updated,
                "steps_completed": 1 if i < done else 0,
                "steps_total": 1,
                "worker": {"id": "w1", "name": self.name + "-worker", "address": "127.0.0.1"},
            }
            for i in range(min(total, 3))
        ]
        return job

    async def version(self, request: Request) -> Response:
        return JSONResponse({"version": "3.9.3", "shortversion": "3.9.3", "name": f"Flamenco {self.name}", "git": ""})

    def _worker(self) -> dict[str, Any]:
        return {
            "id": "w1",
            "name": self.name + "-worker",
            "status": self.worker_status,
            "version": "3.9.3",
            "can_restart": False,
        }

    async def workers(self, request: Request) -> Response:
        return JSONResponse({"workers": [self._worker()]})

    async def worker(self, request: Request) -> Response:
        if request.path_params["worker_id"] != "w1":
            return JSONResponse({"code": 404, "message": "worker not found"}, status_code=404)
        data = self._worker()
        if self.status_change:  # 和真实的 Manager 一样：只有单个 Worker 的详情里带着待办的状态变更
            data["status_change"] = {"status": self.status_change, "is_lazy": False}
        return JSONResponse(data)

    async def set_worker_status(self, request: Request) -> Response:
        if request.path_params["worker_id"] != "w1":
            return JSONResponse({"code": 404, "message": "worker not found"}, status_code=404)
        body = await request.json()
        if self.status_requests_fail:
            return JSONResponse({"code": 500, "message": "could not begin database transaction"}, status_code=500)
        self.status_requests.append(body)
        if body.get("status") != self.worker_status:  # 已经是这个状态时，真实的 Manager 不留待办
            self.status_change = str(body.get("status") or "")
        return Response(status_code=204)

    def worker_asks_for_task(self) -> None:
        """Worker 来取任务：有待办的状态变更就照做。真实的 Worker 就是这样离开 error 状态的。"""
        if self.status_change:
            self.worker_status, self.status_change = self.status_change, ""

    async def jobs_endpoint(self, request: Request) -> Response:
        if request.method == "GET":
            if self.jobs_delay:
                await asyncio.sleep(self.jobs_delay)
            return JSONResponse({"jobs": list(self.jobs.values())})
        body = await request.json()
        unknown = sorted(set(body.get("settings") or {}) - set(self.job_type_keys))
        if unknown:  # 真实的 Flamenco 也不接受任务类型里没有的设置
            return JSONResponse({"code": 400, "message": f"unknown settings: {unknown}"}, status_code=400)
        self.submitted.append(body)
        job_id = str(uuid.uuid4())
        settings = body["settings"]
        total = -(-frame_count(settings["frames"]) // max(1, int(settings.get("chunk_size") or 1)))
        job = self.add_job(
            job_id,
            body["name"],
            "queued",
            total=total,
            user=body["metadata"]["user.name"],
            priority=body["priority"],
        )
        job["settings"] = settings
        job["metadata"] = body["metadata"]
        return JSONResponse(job)

    async def job_type(self, request: Request) -> Response:
        name = request.path_params["name"]
        if name != "simple-blender-render":
            return JSONResponse({"code": 404, "message": "no such job type"}, status_code=404)
        return JSONResponse(
            {"name": name, "label": "Simple Blender Render", "settings": [{"key": k} for k in self.job_type_keys]}
        )

    async def job(self, request: Request) -> Response:
        job_id = request.path_params["job_id"]
        job = self.jobs.get(job_id)
        if job is None:
            return JSONResponse({"code": 404, "message": "job not found"}, status_code=404)
        if self.finish_after is not None and job["status"] not in ("completed", "failed", "canceled"):
            # 每查一次往前走一步，到次数就结束：模拟渲染的过程
            self.polls[job_id] = self.polls.get(job_id, 0) + 1
            seen, total = self.polls[job_id], job["steps_total"]
            if seen >= self.finish_after:
                job["status"] = self.finish_status
                if self.finish_status == "completed":
                    job["steps_completed"] = total
                elif self.tasks.get(job_id):
                    self.tasks[job_id][0]["status"] = "failed"
            else:
                job["status"] = "active"
                job["steps_completed"] = min(total, total * seen // self.finish_after)
        return JSONResponse(job)

    async def job_tasks(self, request: Request) -> Response:
        return JSONResponse({"tasks": self.tasks.get(request.path_params["job_id"], [])})

    async def logtail(self, request: Request) -> Response:
        return PlainTextResponse(f"log of {request.path_params['task_id']}\nError: Cannot read file\n")

    # ---- Shaman：按内容存文件，传过的不用再传 ----

    async def shaman_requirements(self, request: Request) -> Response:
        files = (await request.json())["files"]
        missing = [{**spec, "status": "unknown"} for spec in files if spec["sha"] not in self.stored]
        return JSONResponse({"files": missing})

    async def shaman_upload(self, request: Request) -> Response:
        sha, size = request.path_params["sha"], request.path_params["size"]
        digest = hashlib.sha256()
        received = 0
        async for chunk in request.stream():
            digest.update(chunk)
            received += len(chunk)
        if received != size or digest.hexdigest() != sha:
            return JSONResponse({"code": 417, "message": "checksum or size mismatch"}, status_code=417)
        self.stored[sha] = size
        self.uploads.append(request.headers.get("x-shaman-original-filename", ""))
        return Response(status_code=204)

    async def shaman_checkout(self, request: Request) -> Response:
        body = await request.json()
        absent = [spec["path"] for spec in body["files"] if spec["sha"] not in self.stored]
        if absent:
            return JSONResponse({"code": 409, "message": f"files not uploaded: {absent}"}, status_code=409)
        if not re.match(r"^[\w.-]+$", body["checkoutPath"]):
            return JSONResponse({"code": 400, "message": "bad checkout path"}, status_code=400)
        self.checkouts.append(body)
        return JSONResponse({"checkoutPath": f"{body['checkoutPath']}-x1"})

    async def echo(self, request: Request) -> Response:
        body = await request.body()
        return JSONResponse(
            {
                "name": self.name,
                "method": request.method,
                "path": request.scope["path"],
                "raw_path": request.scope["raw_path"].decode("latin-1"),
                "query": request.scope["query_string"].decode("latin-1"),
                "headers": {k: v for k, v in request.headers.items()},
                "body": body.decode("utf-8", "replace"),
            },
            headers={"X-Upstream": self.name},
        )

    async def upload(self, request: Request) -> Response:
        digest = hashlib.sha256()
        size = 0
        async for chunk in request.stream():
            digest.update(chunk)
            size += len(chunk)
        return JSONResponse({"sha256": digest.hexdigest(), "size": size})

    async def stream(self, request: Request) -> Response:
        async def body() -> AsyncIterator[bytes]:
            yield b"first\n"
            await self.release.wait()
            yield b"second\n"

        return StreamingResponse(body(), media_type="text/plain")

    async def big(self, request: Request) -> Response:
        size = int(request.query_params.get("size", "1048576"))

        async def body() -> AsyncIterator[bytes]:
            async for piece in pattern(size, 256 * 1024):
                self.produced += len(piece)
                yield piece

        headers = {"Content-Length": str(size)} if "chunked" not in request.query_params else {}
        return StreamingResponse(body(), media_type="application/octet-stream", headers=headers)

    async def status(self, request: Request) -> Response:
        return PlainTextResponse("upstream says no", status_code=request.path_params["code"])

    async def cookies(self, request: Request) -> Response:
        response = PlainTextResponse("ok")
        response.raw_headers.append((b"set-cookie", b"a=1; Path=/"))
        response.raw_headers.append((b"set-cookie", b"b=2; Path=/"))
        return response

    async def ws(self, websocket: WebSocket) -> None:
        await websocket.accept(subprotocol=(websocket.scope.get("subprotocols") or [None])[0])
        await websocket.send_text(f"hello from {self.name}")
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("text") is not None:
                    if message["text"] == "bye":
                        await websocket.close(code=1000)
                        return
                    await websocket.send_text("echo:" + message["text"])
                elif message.get("bytes") is not None:
                    await websocket.send_bytes(message["bytes"][::-1])
        except WebSocketDisconnect:
            return


def fake_blender(folder: Path, version: str = "5.3.1", device: str = "Apple M2 Ultra") -> str:
    """一个假的 Blender：答得出版本号和渲染设备，供 daemon 上报。返回它的路径。"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"blender-{version}"
    report = '{"compute_device_type": "METAL", "devices": [{"name": "%s", "type": "METAL", "use": true}]}' % device
    path.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *--python-expr*) echo 'BW_DEVICE_JSON={report}' ;;\n"
        f"  *) echo 'Blender {version}' ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return str(path)


def machine_id(name: str) -> str:
    """测试里一台机器的编号：每个名字对应一台。编号只能是字母、数字、下划线和连字符，所以从名字换算。"""
    return "machine-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]


class Daemon:
    def __init__(
        self,
        server_url: str,
        flamenco_url: str,
        renders: Path,
        token: str = TOKEN,
        name: str = "default",
        instance: str = "",
        **overrides: Any,
    ):
        self.cfg = bw_daemon.Config(
            server=server_url,
            token=token,
            name=name,
            instance=instance or machine_id(name),
            flamenco=flamenco_url,
            renders=str(renders),
            blender="none",
            conns=2,
        )
        for key, value in overrides.items():
            setattr(self.cfg, key, value)
        self.info = bw_daemon.InfoCache(self.cfg)
        self.client = bw_daemon.TunnelClient(self.cfg, bw_daemon.LocalServer(self.cfg, self.info))
        self.info.tunnel_summary = self.client.summary
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> "Daemon":
        self.task = asyncio.create_task(self.client.run())
        return self

    async def stop(self) -> None:
        self.client.stop()
        if self.task is not None:
            with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                await asyncio.wait_for(self.task, 5)
        await asyncio.sleep(0.05)


async def wait_until(check: Any, timeout: float = 5.0, message: str = "条件没有在限定时间内成立") -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(message)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "allow": "127.0.0.0/8",
        "token": TOKEN,
        "tunnel_wait_seconds": 1.0,
        # 测试里的 server 当作已经运行了很久：不认识的名字立刻回答，不等 daemon 重新连上来
        "settle_seconds": 0.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class WorkerEnv:
    """一台 blender worker：假的 Flamenco、渲染结果目录和 daemon。daemon 报的名字就是 slug。"""

    def __init__(self, slug: str, tmp_path: Path):
        self.slug = slug
        self.flamenco = FakeFlamenco(slug)
        self.renders = tmp_path / slug / "renders"
        self.renders.mkdir(parents=True, exist_ok=True)
        self.upstream: Served | None = None
        self.daemon: Daemon | None = None

    async def start_upstream(self) -> None:
        self.upstream = await Served(self.flamenco.app).start()

    async def start_daemon(self, server_url: str, **overrides: Any) -> Daemon:
        assert self.upstream is not None
        overrides.setdefault("name", self.slug)
        self.daemon = await Daemon(server_url, self.upstream.url, self.renders, **overrides).start()
        return self.daemon

    async def stop_daemon(self) -> None:
        if self.daemon is not None:
            await self.daemon.stop()
            self.daemon = None

    async def stop(self) -> None:
        await self.stop_daemon()
        if self.upstream is not None:
            await self.upstream.stop()
            self.upstream = None


class RoundRobinProxy:
    """把新连接轮流分给几个后端，模拟 server 前面的负载均衡。"""

    def __init__(self, ports: list[int]):
        self.ports = ports
        self.count = 0
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> "RoundRobinProxy":
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        port = self.ports[self.count % len(self.ports)]
        self.count += 1
        try:
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            writer.close()
            return

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while True:
                    data = await src.read(65536)
                    if not data:
                        break
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                with contextlib.suppress(Exception):
                    dst.close()

        for coro in (pipe(reader, up_writer), pipe(up_reader, writer)):
            task = asyncio.create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


class Stack:
    """一套完整的环境：server、若干台 blender worker，外加一个不走代理的 HTTP 客户端。"""

    def __init__(self, tmp_path: Path, workers: tuple[str, ...] = ("default",), **settings: Any):
        self.tmp_path = tmp_path
        self.workers = {slug: WorkerEnv(slug, tmp_path) for slug in workers}
        self.settings = make_settings(**settings)
        self.app = create_app(self.settings)
        self.hub = self.app.state.hub
        self.registry = self.app.state.registry
        self.server: Served | None = None
        self.http: httpx.AsyncClient | None = None

    # 只有一台时的简写
    @property
    def first(self) -> WorkerEnv:
        return next(iter(self.workers.values()))

    @property
    def flamenco(self) -> FakeFlamenco:
        return self.first.flamenco

    @property
    def renders(self) -> Path:
        return self.first.renders

    @property
    def daemon(self) -> Daemon | None:
        return self.first.daemon

    async def start(self, daemon: bool = True, **daemon_overrides: Any) -> "Stack":
        for env in self.workers.values():
            await env.start_upstream()
        self.server = await Served(self.app).start()
        self.http = httpx.AsyncClient(base_url=self.server.url, trust_env=False, timeout=60)
        if daemon:
            for slug in self.workers:
                await self.start_daemon(slug, **daemon_overrides)
        return self

    async def start_daemon(self, slug: str | None = None, **overrides: Any) -> Daemon:
        assert self.server is not None
        env = self.workers[slug] if slug else self.first
        daemon = await env.start_daemon(self.server.url, **overrides)
        await wait_until(lambda: self.hub.stats(env.slug)["idle"] >= 1, message="daemon 没有连上 server")
        return daemon

    async def stop(self) -> None:
        if self.http is not None:
            await self.http.aclose()
        for env in self.workers.values():
            await env.stop()
        if self.server is not None:
            await self.server.stop()


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    env = await Stack(tmp_path).start()
    try:
        yield env
    finally:
        await env.stop()
