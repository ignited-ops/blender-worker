"""多台 blender worker、多个 server 实例，以及网页用到的 WebSocket。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.app import create_app
from tests.conftest import Daemon, RoundRobinProxy, Served, Stack, make_settings, wait_until


@pytest.fixture
async def two(tmp_path: Path):
    env = await Stack(tmp_path, workers=("alpha", "beta")).start()
    try:
        yield env
    finally:
        await env.stop()


async def test_each_prefix_reaches_its_own_worker(two: Stack) -> None:
    alpha = await two.http.get("/w/alpha/echo")
    beta = await two.http.get("/w/beta/echo")
    assert alpha.json()["name"] == "alpha" and beta.json()["name"] == "beta"
    # 有两台时，不带前缀的地址说不清要哪一台：明确告诉对方该怎么写
    vague = await two.http.get("/echo")
    assert vague.status_code == 409 and "/w/alpha" in vague.text and "/w/beta" in vague.text
    # 浏览器直接打开时，送去状态页自己挑
    page = await two.http.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/_relay/"
    assert two.flamenco.seen == [("GET", "/echo")]  # 说不清的请求没有被送到任何一台

    (two.workers["beta"].renders / "b.txt").write_text("from beta", encoding="utf-8")
    assert (await two.http.get("/w/beta/_renders/b.txt")).text == "from beta"
    assert (await two.http.get("/w/alpha/_renders/b.txt")).status_code == 404


async def test_root_address_works_while_there_is_only_one_worker(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("solo", "later")).start(daemon=False)
    try:
        nobody = await env.http.get("/echo")
        assert nobody.status_code == 503 and "还没有 blender worker" in nobody.text

        await env.start_daemon("solo")
        assert (await env.http.get("/echo")).json()["name"] == "solo"
        assert (await env.http.get("/w/solo/echo")).json()["name"] == "solo"

        # 第二台加入之后，不带前缀的地址就不再指向任何一台
        await env.start_daemon("later")
        assert (await env.http.get("/echo")).status_code == 409
        assert (await env.http.get("/w/solo/echo")).json()["name"] == "solo"
    finally:
        await env.stop()


async def test_native_ui_cookie_selects_the_worker(two: Stack) -> None:
    chosen = await two.http.get("/_native/beta/", follow_redirects=False)
    assert chosen.status_code == 303 and chosen.headers["location"] == "/app/"
    assert "bw_worker=beta" in chosen.headers["set-cookie"]
    # httpx 会记住 cookie：之后不带前缀的地址都到 beta
    assert (await two.http.get("/echo")).json()["name"] == "beta"
    # 明确写了前缀的仍然以前缀为准
    assert (await two.http.get("/w/alpha/echo")).json()["name"] == "alpha"
    assert (await two.http.get("/_native/nobody/", follow_redirects=False)).status_code == 404

    # 浏览器直接打开带前缀的 Flamenco 页面：同样先记住选择再跳到根路径
    page = await two.http.get("/w/alpha/app/jobs/123?x=1", headers={"Accept": "text/html"}, follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/app/jobs/123?x=1"
    assert "bw_worker=alpha" in page.headers["set-cookie"]

    # 选过的那一台后来不在名单里了：不能悄悄换成另一台，要让人重新选
    stale = httpx.AsyncClient(base_url=two.server.url, trust_env=False, cookies={"bw_worker": "gone"})
    try:
        answer = await stale.get("/echo")
        assert answer.status_code == 404 and "gone" in answer.text
        assert "bw_worker=;" in answer.headers["set-cookie"] or 'bw_worker="";' in answer.headers["set-cookie"]
        browser = await stale.get("/app/", headers={"Accept": "text/html"}, follow_redirects=False)
        assert browser.status_code == 303 and browser.headers["location"] == "/_relay/"
    finally:
        await stale.aclose()
    assert all(path != "/echo" or method != "GET" for method, path in two.workers["alpha"].flamenco.seen[2:])


async def test_one_worker_offline_does_not_affect_the_other(two: Stack) -> None:
    await two.workers["beta"].stop_daemon()
    await wait_until(lambda: not two.hub.online("beta"))
    assert (await two.http.get("/w/alpha/echo")).status_code == 200
    down = await two.http.get("/w/beta/echo")
    assert down.status_code == 502 and "beta" in down.text
    health = (await two.http.get("/_relay/healthz")).json()
    assert {w["slug"]: w["online"] for w in health["workers"]} == {"alpha": True, "beta": False}


async def test_another_machine_with_the_same_name_is_kept_out(two: Stack) -> None:
    # 另一台机器也报了 alpha 这个名字：不能让它混进来，否则请求会被随机送到两台中的一台
    beta = two.workers["beta"]
    twin = await Daemon(
        two.server.url, beta.upstream.url, beta.renders, name="Alpha", instance="another-machine-1"
    ).start()
    try:
        await wait_until(lambda: two.registry.refused(), message="server 应该记下这次被拒绝的加入")
        assert not twin.client.links and "/w/alpha" in twin.client._last_error
        for _ in range(5):
            assert (await two.http.get("/w/alpha/echo")).json()["name"] == "alpha"
        noted = two.registry.refused()[0]
        assert noted["slug"] == "alpha" and noted["name"] == "Alpha" and noted["remote"] == "127.0.0.1"

        # 原来那台下线之后，这台自己重试时就能接手这个名字
        await two.workers["alpha"].stop_daemon()
        await wait_until(
            lambda: len(twin.client.links) >= 1, timeout=15, message="原来那台下线后，同名的机器应该能接手"
        )
        assert twin.client.worker == "alpha" and two.registry.get("alpha").instance == "another-machine-1"
        assert (await two.http.get("/w/alpha/echo")).json()[
            "name"
        ] == "beta"  # 现在 alpha 这个地址通向这台机器的 Flamenco
        assert two.registry.refused() == []
    finally:
        await twin.stop()


async def test_websocket_passthrough(two: Stack) -> None:
    base = two.server.url.replace("http://", "ws://")
    async with connect(base + "/w/beta/ws", proxy=None, subprotocols=["demo"]) as ws:
        assert ws.subprotocol == "demo"
        assert await ws.recv() == "hello from beta"
        await ws.send("ping")
        assert await ws.recv() == "echo:ping"
        await ws.send(b"\x01\x02\x03")
        assert await ws.recv() == b"\x03\x02\x01"
        big = "x" * 300_000
        await ws.send(big)
        assert await ws.recv() == "echo:" + big
        await ws.send("bye")  # 上游主动关闭
        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(ws.recv(), 5)
    # 用完的连接要回收
    await wait_until(lambda: two.hub.stats("beta")["idle"] == two.hub.stats("beta")["links"])

    # 不带前缀：Flamenco 自带的网页就是这样连的，靠 cookie 知道是哪一台
    async with connect(base + "/ws", proxy=None, additional_headers={"Cookie": "bw_worker=alpha"}) as ws:
        assert await ws.recv() == "hello from alpha"
    await wait_until(lambda: two.hub.stats("alpha")["idle"] == two.hub.stats("alpha")["links"])
    with pytest.raises((InvalidStatus, ConnectionClosed)):  # 没有 cookie 又有两台：说不清是哪一台
        async with connect(base + "/ws", proxy=None) as ws:
            await ws.recv()

    with pytest.raises((InvalidStatus, ConnectionClosed)):  # 上游没有这个地址
        async with connect(base + "/w/beta/no-such-ws", proxy=None) as ws:
            await ws.recv()
    await wait_until(lambda: two.hub.stats("beta")["idle"] == two.hub.stats("beta")["links"])
    assert (await two.http.get("/w/beta/echo")).status_code == 200


async def test_websocket_respects_the_allow_list(tmp_path: Path) -> None:
    env = await Stack(tmp_path, allow="10.0.0.0/8").start()
    try:
        with pytest.raises((InvalidStatus, ConnectionClosed)):
            async with connect(env.server.url.replace("http://", "ws://") + "/ws", proxy=None) as ws:
                await ws.recv()
    finally:
        await env.stop()


async def test_two_server_instances_behind_a_load_balancer(tmp_path: Path) -> None:
    """server 有两个实例时，daemon 要在每个实例上都保持连接，请求落到哪个实例都能转发。"""
    settings = make_settings(tunnel_wait_seconds=3)
    apps = [create_app(settings), create_app(settings)]
    servers = [await Served(app).start() for app in apps]
    balancer = await RoundRobinProxy([s.port for s in servers]).start()
    env = Stack(tmp_path)
    await env.first.start_upstream()
    daemon = await env.first.start_daemon(balancer.url)
    client = httpx.AsyncClient(base_url=balancer.url, trust_env=False, timeout=30)
    try:
        hubs = [app.state.hub for app in apps]
        await wait_until(
            lambda: all(h.stats("default")["idle"] >= 2 for h in hubs),
            timeout=20,
            message="daemon 应该在两个实例上都建好连接",
        )
        assert len(daemon.client.instances) == 2

        seen = set()
        for _ in range(12):
            response = await client.get("/echo", headers={"Connection": "close"})
            assert response.status_code == 200
            health = await client.get("/_relay/healthz", headers={"Connection": "close"})
            seen.add(health.json()["instance"])
        assert seen == {h.instance_id for h in hubs}

        # 其中一个实例重启（换了实例标识）：daemon 自己发现并补上连接
        await servers[1].stop()
        apps[1] = create_app(settings)
        servers[1] = await Served(apps[1]).start()
        balancer.ports[1] = servers[1].port
        await wait_until(
            lambda: apps[1].state.hub.stats("default")["idle"] >= 2,
            timeout=40,
            message="实例重启后 daemon 应该重新连上",
        )
        for _ in range(6):
            assert (await client.get("/echo", headers={"Connection": "close"})).status_code == 200
    finally:
        await client.aclose()
        await env.stop()
        await balancer.stop()
        for server in servers:
            await server.stop()
