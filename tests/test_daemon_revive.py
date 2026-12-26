"""Flamenco Worker 卡在 error 状态时，daemon 请求 Manager 把它叫回来。

背景是一次真实的故障：Manager 内部超时让 Worker 取任务失败，Worker 等一分钟再问，
Manager 这时已经因为“一分钟没见到”把它标成 error，之后不再派任务，渲染到一半的任务就停住了。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from app.board import service
from daemon import bw_daemon
from tests.conftest import TOKEN, FakeFlamenco, Served, Stack, machine_id, wait_until
from tests.test_board import board, by_slug

WAKE = {"status": "awake", "is_lazy": False}


async def _revive(url: str, asked: dict[str, float], now: float) -> list[str]:
    return await asyncio.to_thread(bw_daemon.revive_workers, url, asked, now)


async def test_a_worker_stuck_in_error_is_asked_to_wake_up_once() -> None:
    fake = FakeFlamenco("render")
    upstream = await Served(fake.app).start()
    asked: dict[str, float] = {}
    try:
        assert await _revive(upstream.url, asked, 1000.0) == [] and fake.status_requests == []

        fake.worker_status = "error"
        assert await _revive(upstream.url, asked, 1010.0) == ["render-worker"]
        assert fake.status_requests == [WAKE] and fake.status_change == "awake"
        assert ("POST", "/api/v3/worker-mgt/workers/w1/setstatus") in fake.seen

        # Worker 还没来取任务：请求留在 Manager 那里，不用再发，隔多久都一样
        assert await _revive(upstream.url, asked, 1020.0) == []
        assert await _revive(upstream.url, asked, 1020.0 + bw_daemon.REVIVE_GAP * 3) == []
        assert fake.status_requests == [WAKE]

        fake.worker_asks_for_task()  # Worker 取任务时照做，恢复工作
        assert fake.worker_status == "awake"
        assert await _revive(upstream.url, asked, 2000.0) == [] and asked == {}

        # 以后再出同样的事，马上重新处理，不受上一次的间隔限制
        fake.worker_status = "error"
        assert await _revive(upstream.url, asked, 2001.0) == ["render-worker"]
        assert fake.status_requests == [WAKE, WAKE]
    finally:
        await upstream.stop()


@pytest.mark.parametrize("status", ["awake", "starting", "asleep", "offline", "testing"])
async def test_only_the_error_state_is_touched(status: str) -> None:
    fake = FakeFlamenco("render")
    fake.worker_status = status
    upstream = await Served(fake.app).start()
    try:
        assert await _revive(upstream.url, {}, 1000.0) == []
        assert fake.status_requests == [], "休息（asleep）是有人安排的，下线（offline）是进程退出了，都不该去动"
        assert not any(method == "POST" for method, _ in fake.seen)
    finally:
        await upstream.stop()


async def test_a_request_somebody_else_made_is_not_overridden() -> None:
    fake = FakeFlamenco("render")
    fake.worker_status, fake.status_change = "error", "offline"  # 管理员已经让它下线
    upstream = await Served(fake.app).start()
    try:
        assert await _revive(upstream.url, {}, 1000.0) == []
        assert fake.status_requests == [] and fake.status_change == "offline"
    finally:
        await upstream.stop()


async def test_a_failed_request_is_tried_again_next_time() -> None:
    fake = FakeFlamenco("render")
    fake.worker_status = "error"
    fake.status_requests_fail = True
    upstream = await Served(fake.app).start()
    asked: dict[str, float] = {}
    try:
        with pytest.raises(urllib.error.HTTPError):
            await _revive(upstream.url, asked, 1000.0)
        assert asked == {}, "没请求成功就不能记成已经处理过"
        fake.status_requests_fail = False
        assert await _revive(upstream.url, asked, 1001.0) == ["render-worker"]
        assert fake.status_requests == [WAKE]
    finally:
        await upstream.stop()


async def test_the_loop_survives_flamenco_being_down_and_stops_on_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(bw_daemon, "REVIVE_EVERY", 0.02)
    fake = FakeFlamenco("render")
    fake.worker_status = "error"
    upstream = await Served(fake.app).start()
    url = upstream.url
    await upstream.stop()  # 先让 Flamenco 不在：循环不能因此退出

    cfg = bw_daemon.Config(
        server="http://127.0.0.1:9", token=TOKEN, name="render", flamenco=url, renders=str(tmp_path), blender="none"
    )
    stop = threading.Event()
    thread = threading.Thread(target=bw_daemon._revive_loop, args=(cfg, stop), daemon=True)
    with caplog.at_level(logging.WARNING, logger=bw_daemon.log.name):
        thread.start()
        try:
            await asyncio.sleep(0.2)
            assert thread.is_alive() and fake.status_requests == []
            assert "已请求唤醒" not in caplog.text

            port = int(url.rsplit(":", 1)[1])
            upstream = await Served(fake.app, port=port).start()  # Flamenco 回来了
            await wait_until(lambda: fake.status_requests, message="Flamenco 恢复之后没有去唤醒 Worker")
            await wait_until(lambda: "已请求唤醒" in caplog.text)
            assert "render-worker" in caplog.text
            await asyncio.sleep(0.2)
            assert fake.status_requests == [WAKE], "请求留在 Manager 那里的时候不要反复发"
        finally:
            stop.set()
            thread.join(timeout=5)
            await upstream.stop()
    assert not thread.is_alive()


async def test_a_refused_request_is_reported_once_and_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(bw_daemon, "REVIVE_EVERY", 0.02)
    fake = FakeFlamenco("render")
    fake.worker_status = "error"
    fake.status_requests_fail = True
    upstream = await Served(fake.app).start()
    cfg = bw_daemon.Config(
        server="http://127.0.0.1:9",
        token=TOKEN,
        name="render",
        flamenco=upstream.url,
        renders=str(tmp_path),
        blender="none",
    )
    stop = threading.Event()
    thread = threading.Thread(target=bw_daemon._revive_loop, args=(cfg, stop), daemon=True)

    def posts() -> int:
        return sum(1 for method, _ in fake.seen if method == "POST")

    with caplog.at_level(logging.WARNING, logger=bw_daemon.log.name):
        thread.start()
        try:
            await wait_until(lambda: posts() >= 3, message="请求被拒绝之后没有再试")
            assert caplog.text.count("没有成功（Manager 回答 HTTP 500）") == 1, "被拒绝要让人知道，但不能每一轮都刷一行"
            assert "已请求唤醒" not in caplog.text
            fake.status_requests_fail = False
            await wait_until(lambda: fake.status_requests, message="Manager 恢复之后没有请求成功")
            await wait_until(lambda: "已请求唤醒" in caplog.text)
        finally:
            stop.set()
            thread.join(timeout=5)
            await upstream.stop()
    assert fake.status_requests == [WAKE]


async def test_the_running_daemon_revives_the_worker_and_the_board_says_what_is_going_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bw_daemon, "REVIVE_EVERY", 0.05)
    monkeypatch.setattr(service, "INFO_TTL", 0.0)
    env = await Stack(tmp_path, workers=("render-a",)).start(daemon=False)
    fake = env.flamenco
    fake.add_job("j1", "片头", "active", done=58, total=91)
    fake.worker_status = "error"
    cfg = bw_daemon.Config(
        server=env.server.url,
        token=TOKEN,
        name="render-a",
        instance=machine_id("render-a"),
        flamenco=env.first.upstream.url,
        renders=str(env.renders),
        blender="none",
        conns=2,
        retention_days=0,
    )
    running: asyncio.Task[Any] = asyncio.create_task(bw_daemon._serve(cfg))
    try:
        await wait_until(lambda: fake.status_requests, message="常驻的 daemon 没有去唤醒卡住的 Worker")
        assert fake.status_requests == [WAKE]

        await wait_until(lambda: env.hub.stats("render-a")["online"], message="daemon 没有连上 server")
        view = by_slug(await board(env))["render-a"]
        assert view["state"] == "error"
        assert view["message"].startswith("这台上的 Flamenco Worker 被标成了 error")
        assert "自动请求唤醒" in view["message"]
        assert view["jobs"][0]["steps_completed"] == 58, "任务和进度照常显示"

        fake.worker_asks_for_task()
        view = by_slug(await board(env))["render-a"]
        assert view["state"] == "rendering" and not view["message"]
        await asyncio.sleep(0.2)
        assert fake.status_requests == [WAKE]
    finally:
        running.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await running
        await env.stop()
