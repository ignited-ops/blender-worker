"""大文件、并发和流式传输：数据不能错、不能被整段缓存。"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

import httpx

from tests.conftest import Stack, pattern, pattern_sha256, wait_until

BIG = int(os.environ.get("BW_TEST_BIG_MB", "200")) * 1024 * 1024


async def test_large_upload_arrives_intact(stack: Stack) -> None:
    response = await stack.http.post("/upload", content=pattern(BIG), headers={"Content-Length": str(BIG)})
    assert response.status_code == 200
    assert response.json() == {"sha256": pattern_sha256(BIG), "size": BIG}


async def test_chunked_upload_without_length(stack: Stack) -> None:
    size = 5 * 1024 * 1024 + 123
    response = await stack.http.post("/upload", content=pattern(size))  # httpx 对未知长度的内容使用分块传输
    assert response.request.headers.get("transfer-encoding") == "chunked"
    assert response.json() == {"sha256": pattern_sha256(size), "size": size}


async def test_large_download_arrives_intact(stack: Stack) -> None:
    size = 64 * 1024 * 1024
    digest = hashlib.sha256()
    received = 0
    async with stack.http.stream("GET", f"/big?size={size}") as response:
        assert response.headers["content-length"] == str(size)
        async for chunk in response.aiter_bytes():
            digest.update(chunk)
            received += len(chunk)
    assert received == size
    assert digest.hexdigest() == pattern_sha256(size, 256 * 1024)


async def test_many_requests_at_once(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=10).start()
    try:
        payload = os.urandom(1024 * 1024)
        expected = hashlib.sha256(payload).hexdigest()

        async def one() -> None:
            response = await env.http.post("/upload", content=payload)
            assert response.status_code == 200, response.text
            assert response.json()["sha256"] == expected

        await asyncio.gather(*(one() for _ in range(40)))
        # 用完的连接要回到待命状态，可以继续用
        await wait_until(lambda: env.hub.stats("default")["idle"] == env.hub.stats("default")["links"])
        assert env.hub.stats("default")["links"] <= 32
        assert (await env.http.get("/echo")).status_code == 200
    finally:
        await env.stop()


async def test_response_is_streamed_not_buffered(stack: Stack) -> None:
    async with stack.http.stream("GET", "/stream") as response:
        chunks = response.aiter_bytes()
        first = await asyncio.wait_for(chunks.__anext__(), 5)  # 上游还没发完，第一段就应该到了
        assert first == b"first\n"
        stack.flamenco.release.set()
        rest = b"".join([chunk async for chunk in chunks])
    assert rest == b"second\n"


async def test_slow_reader_does_not_pull_whole_file_into_memory(stack: Stack) -> None:
    size = 256 * 1024 * 1024
    async with stack.http.stream("GET", f"/big?size={size}") as response:
        chunks = response.aiter_raw(64 * 1024)
        await chunks.__anext__()
        await asyncio.sleep(1.0)  # 不读：上游应该被挡住，而不是把整个文件灌进 server 或 daemon
        produced = stack.flamenco.produced
        assert produced < 64 * 1024 * 1024, f"下载方没读，上游却已经吐出 {produced >> 20} MB"
    # 提前断开之后，连接要能回收再用
    await wait_until(lambda: stack.hub.stats("default")["idle"] >= 1, timeout=10)
    assert (await stack.http.get("/echo")).status_code == 200


async def test_client_disconnect_frees_the_link(stack: Stack) -> None:
    for _ in range(5):
        with_timeout = httpx.Timeout(60, read=0.3)
        try:
            async with stack.http.stream("GET", "/stream", timeout=with_timeout) as response:
                async for _chunk in response.aiter_bytes():
                    pass
        except httpx.ReadTimeout:
            pass
    await wait_until(lambda: stack.hub.stats("default")["idle"] == stack.hub.stats("default")["links"], timeout=10)
    assert stack.hub.stats("default")["links"] >= 1
    assert (await stack.http.get("/echo")).status_code == 200


async def test_head_and_empty_bodies(stack: Stack) -> None:
    head = await stack.http.head("/big?size=1000")
    assert head.status_code == 200
    assert head.headers["content-length"] == "1000"
    assert head.content == b""
    empty = await stack.http.post("/upload", content=b"")
    assert empty.json()["size"] == 0
