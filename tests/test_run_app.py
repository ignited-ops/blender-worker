"""按 README 的最简方式启动 server：把 .env.example 复制成 .env，改两项，运行 run_app.sh。"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from tests.conftest import ROOT, TOKEN


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _prepare(tmp_path: Path) -> Path:
    """一个只有启动脚本、应用代码和 .env 的目录。.env 以 .env.example 为底，只做说明里要求的修改。"""
    home = tmp_path / "server"
    home.mkdir()
    shutil.copy(ROOT / "run_app.sh", home / "run_app.sh")
    (home / "app").symlink_to(ROOT / "app")
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "BW_TOKEN=请换成随机生成的口令" in text
    # 没有改过的例子：口令还是那句提示语，server 能启动，daemon 用这句话也确实能连上（所以说明里要求换掉它）
    text = text.replace("BW_TOKEN=请换成随机生成的口令", f"BW_TOKEN={TOKEN}")
    (home / ".env").write_text(text, encoding="utf-8")
    return home


async def _run(home: Path) -> tuple[subprocess.Popen, str]:
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("BW_") and "proxy" not in k.lower()}
    env.update({"HOST": "127.0.0.1", "PORT": str(port), "UVICORN": str(Path(sys.executable).parent / "uvicorn")})
    process = subprocess.Popen(  # noqa: ASYNC220
        ["/bin/bash", str(home / "run_app.sh")], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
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
    pytest.fail(f"run_app.sh 没有把 server 启动起来：{output[-2000:]}")


def _stop(process: subprocess.Popen) -> str:
    process.send_signal(signal.SIGTERM)
    try:
        output, _ = process.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
    return output.decode("utf-8", "replace")


async def test_server_starts_from_the_example_env_file(tmp_path: Path) -> None:
    process, url = await _run(_prepare(tmp_path))
    try:
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as client:
            health = (await client.get("/_relay/healthz")).json()
            assert health["problems"] == [], "照着例子填的配置不应该有问题"
            assert health["workers"] == [], "不用事先登记任何 blender worker"

            # 例子里的放行网段带空格和逗号，要原样生效：本机不在这些网段里，所以页面访问被拒绝
            page = await client.get("/_relay/")
            assert page.status_code == 403 and "127.0.0.1" in page.text
            board = await client.get("/api/board/v1/board")
            assert board.status_code == 403 and board.json()["error"] == "forbidden"

            # 口令也原样生效：带着它来的 daemon 能加入，别的不行
            headers = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13"}
            headers["Sec-WebSocket-Key"] = "dGhlIHNhbXBsZSBub25jZQ=="
            headers.update({"X-Daemon-Name": "render-a", "X-Daemon-Id": "machine-0123456789", "X-Tunnel-Probe": "1"})
            joined = await client.get("/_tunnel", headers={**headers, "Authorization": f"Bearer {TOKEN}"})
            assert joined.status_code == 101 and joined.headers["x-tunnel-worker"] == "render-a"
            wrong = await client.get(
                "/_tunnel", headers={**headers, "Authorization": "Bearer not-the-right-token-000000"}
            )
            assert wrong.status_code == 401
            assert (await client.get("/_tunnel", headers=headers)).status_code == 401
    finally:
        output = _stop(process)
    assert "No such file or directory" not in output and "command not found" not in output, output[-1500:]
