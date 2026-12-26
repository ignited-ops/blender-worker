"""出问题时的表现：说清楚原因，恢复后自动好。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import Daemon, Stack, wait_until


async def test_clear_answers_before_a_daemon_joins_and_after_it_drops(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=0.3).start(daemon=False)
    try:
        # 一台也没有连上来过
        nobody = await env.http.get("/echo")
        assert nobody.status_code == 503 and "还没有 blender worker 连上来" in nobody.text
        unknown = await env.http.get("/w/default/echo")
        assert unknown.status_code == 404 and "没有叫 default 的 blender worker" in unknown.text

        health = await env.http.get("/_relay/healthz")
        assert health.status_code == 503
        assert health.json()["status"] == "no-worker" and health.json()["workers"] == []

        # daemon 连上来：不用在 server 上做任何登记，它就能用了
        await env.start_daemon()
        assert (await env.http.get("/echo")).status_code == 200
        assert (await env.http.get("/w/default/echo")).status_code == 200
        health = (await env.http.get("/_relay/healthz")).json()
        assert health["status"] == "ok"
        assert health["workers"] == [
            {"slug": "default", "name": "default", "online": True, "links": health["workers"][0]["links"]}
        ]

        # daemon 停了：这台还在名单里，显示离线，并说清楚是它没连上
        await env.first.stop_daemon()
        await wait_until(lambda: not env.hub.online("default"))
        for path in ("/echo", "/w/default/echo"):
            down = await env.http.get(path)
            assert down.status_code == 502
            assert "没有连上 server" in down.text and "default" in down.text
        health = await env.http.get("/_relay/healthz")
        assert health.status_code == 503 and health.json()["workers"][0]["online"] is False

        await env.start_daemon()
        assert (await env.http.get("/echo")).status_code == 200
    finally:
        await env.stop()


async def test_request_waits_briefly_for_a_reconnecting_daemon(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=5).start()
    try:
        await env.first.stop_daemon()
        await wait_until(lambda: not env.hub.online("default"))
        pending = asyncio.create_task(env.http.get("/echo"))
        await asyncio.sleep(0.3)
        assert not pending.done()
        await env.start_daemon()
        assert (await pending).status_code == 200
    finally:
        await env.stop()


async def test_requests_wait_for_daemons_right_after_a_server_restart(tmp_path: Path) -> None:
    """server 重启后名单是空的。这时来的请求要等一等正在重连的 daemon，而不是立刻说“没有这台”。"""
    env = await Stack(tmp_path, tunnel_wait_seconds=5, settle_seconds=30).start(daemon=False)
    try:
        named = asyncio.create_task(env.http.get("/w/default/echo"))
        plain = asyncio.create_task(env.http.get("/echo"))
        await asyncio.sleep(0.3)
        assert not named.done() and not plain.done()
        await env.start_daemon()
        assert (await named).status_code == 200 and (await plain).status_code == 200
    finally:
        await env.stop()


async def test_right_after_a_restart_a_missing_worker_is_reported_as_not_back_yet(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=0.2, settle_seconds=30).start(daemon=False)
    try:
        missing = await env.http.get("/w/default/echo")
        assert missing.status_code == 503
        assert "server 刚启动不久" in missing.text and "default" in missing.text
    finally:
        await env.stop()


async def test_flamenco_down_is_reported_as_such(stack: Stack) -> None:
    await stack.first.upstream.stop()
    response = await stack.http.get("/echo")
    assert response.status_code == 502
    assert "Flamenco 没有响应" in response.text
    # daemon 自己的接口不受影响，并且会如实报告 Flamenco 不在
    health = await stack.http.get("/_worker/healthz")
    assert health.status_code == 200
    assert health.json()["daemon"] == "ok" and health.json()["flamenco"] == "down"
    # 连接没有因此作废
    assert stack.hub.stats("default")["links"] >= 1


async def test_rotation_never_drops_a_request(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=5).start(max_age=0.4)
    try:
        first_links = set(env.daemon.client.links)
        failures: list[str] = []
        stop = asyncio.Event()

        async def hammer() -> None:
            while not stop.is_set():
                response = await env.http.post("/upload", content=b"x" * 4096)
                if response.status_code != 200:
                    failures.append(f"{response.status_code} {response.text}")

        tasks = [asyncio.create_task(hammer()) for _ in range(4)]
        try:
            await asyncio.sleep(3.0)
            # 正在转发请求的连接要等空下来才会被换掉，全部换完要多久并不固定：继续发请求，直到最初的连接一条不剩
            await wait_until(
                lambda: not (first_links & set(env.daemon.client.links)),
                timeout=20,
                message="连接应该已经全部换过一轮",
            )
        finally:
            stop.set()
            await asyncio.gather(*tasks)
        assert not failures, failures[:3]
    finally:
        await env.stop()


async def test_connected_since_survives_link_rotation(tmp_path: Path) -> None:
    """连接会定期轮换；“从什么时候连上的”说的是这台 blender worker 的在线时间，不能跟着每条连接重置。"""
    env = await Stack(tmp_path, tunnel_wait_seconds=5).start(max_age=0.3)
    try:
        since = env.hub.stats("default")["connected_since"]
        assert since is not None
        first_links = set(env.daemon.client.links)
        await wait_until(
            lambda: not (first_links & set(env.daemon.client.links)) and env.hub.stats("default")["idle"] >= 1,
            timeout=8,
            message="连接应该全部换过一轮",
        )
        assert env.hub.stats("default")["connected_since"] == since
    finally:
        await env.stop()


async def test_connected_since_resets_after_going_offline(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=0.2).start()
    try:
        since = env.hub.stats("default")["connected_since"]
        await env.first.stop_daemon()
        await wait_until(lambda: not env.hub.online("default"), message="daemon 停了之后应该显示离线")
        assert env.hub.stats("default")["connected_since"] is None

        await asyncio.sleep(0.05)
        await env.start_daemon()
        again = env.hub.stats("default")["connected_since"]
        assert again is not None and again > since
    finally:
        await env.stop()


async def test_wrong_token_is_rejected(tmp_path: Path) -> None:
    env = await Stack(tmp_path, tunnel_wait_seconds=0.2).start(daemon=False)
    try:
        intruder = await Daemon(
            env.server.url, env.first.upstream.url, env.renders, token="not-the-right-token-000000"
        ).start()
        await wait_until(lambda: "口令" in intruder.client._last_error, message="daemon 应该得知口令被拒绝")
        assert "401" in intruder.client._last_error
        assert not env.hub.online("default") and env.registry.workers() == []
        assert (await env.http.get("/echo")).status_code == 503
        await intruder.stop()
    finally:
        await env.stop()


async def test_tunnel_endpoint_is_not_a_proxy_for_strangers(stack: Stack) -> None:
    # 没带口令的普通请求碰不到隧道入口
    response = await stack.http.get("/_tunnel")
    assert response.status_code in (400, 404, 405, 426)
