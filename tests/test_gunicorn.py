"""按正式部署的方式启动：gunicorn + captain-conf.py + wsgi:application。"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from tests.conftest import ROOT, TOKEN, Stack, wait_until


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _start(tmp_path: Path, workers: int) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("BW_") and "proxy" not in k.lower()}
    env.update(
        {
            "BW_ALLOW": "127.0.0.0/8",
            "BW_TOKEN": TOKEN,
            "BW_TUNNEL_WAIT_SECONDS": "5",
        }
    )
    command = [
        sys.executable,
        "-m",
        "gunicorn",
        "-c",
        "captain-conf.py",
        "--bind",
        f"127.0.0.1:{port}",
        "--workers",
        str(workers),
        "wsgi:application",
    ]
    process = subprocess.Popen(
        command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )  # noqa: ASYNC220
    url = f"http://127.0.0.1:{port}"
    async with httpx.AsyncClient(trust_env=False) as client:
        for _ in range(100):
            if process.poll() is not None:
                break
            try:
                if (await client.get(url + "/vi/health")).status_code == 200:
                    return process, url
            except httpx.TransportError:
                await asyncio.sleep(0.1)
    output = process.communicate(timeout=5)[0].decode("utf-8", "replace") if process.poll() is not None else ""
    process.kill()
    pytest.fail(f"gunicorn 没有启动：{output[-2000:]}")


def _stop(process: subprocess.Popen) -> str:
    process.send_signal(signal.SIGTERM)
    try:
        output, _ = process.communicate(timeout=40)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
    return output.decode("utf-8", "replace")


@pytest.mark.parametrize("workers", [1, 2])
async def test_runs_under_gunicorn(tmp_path: Path, workers: int) -> None:
    process, url = await _start(tmp_path, workers)
    env = Stack(tmp_path)
    await env.first.start_upstream()
    daemon = await env.first.start_daemon(url)
    client = httpx.AsyncClient(base_url=url, trust_env=False, timeout=30)
    try:
        await wait_until(
            lambda: len(daemon.client.instances) == workers, timeout=40, message=f"daemon 应该连上全部 {workers} 个进程"
        )
        await wait_until(lambda: all(daemon.client._idle(i) >= 2 for i in daemon.client.instances), timeout=20)
        seen = set()
        for _ in range(10 * workers):
            # 每次都新建连接，让请求分散到各个进程
            response = await client.post("/upload", content=b"x" * 100_000, headers={"Connection": "close"})
            assert response.status_code == 200 and response.json()["size"] == 100_000, response.text
            seen.add((await client.get("/_relay/healthz", headers={"Connection": "close"})).json()["instance"])
        assert seen <= set(daemon.client.instances)
        if workers == 1:
            assert len(seen) == 1

        # 配置文件里关掉了应用服务器对 X-Forwarded-For 的解读：本机冒充别的来源不会被采信
        echoed = (await client.get("/echo", headers={"X-Forwarded-For": "10.9.9.9"})).json()
        assert echoed["headers"]["x-forwarded-for"] == "127.0.0.1"
        # 每个进程各有一份名单，daemon 连上之后它们都认识这台
        for _ in range(4 * workers):
            board = (await client.get("/api/board/v1/board", headers={"Connection": "close"})).json()
            assert [(w["slug"], w["online"]) for w in board["workers"]] == [("default", True)]
    finally:
        await client.aclose()
        await env.stop()
        output = _stop(process)
    assert process.returncode == 0, output[-2000:]
    assert "Traceback" not in output, output[-3000:]
