"""谁能访问、能访问什么。"""

from __future__ import annotations

from pathlib import Path

from tests.conftest import Stack


async def test_unconfigured_allow_list_refuses_everyone(tmp_path: Path) -> None:
    env = await Stack(tmp_path, allow="").start()
    try:
        response = await env.http.get("/echo")
        assert response.status_code == 403
        assert "BW_ALLOW" in response.text
        # 健康检查不受影响：平台探活和本机自检用
        assert (await env.http.get("/vi/health")).status_code == 200
        assert (await env.http.get("/_relay/healthz")).status_code == 200
        assert (await env.http.get("/_relay/")).status_code == 403
    finally:
        await env.stop()


async def test_bad_allow_list_fails_closed(tmp_path: Path) -> None:
    env = await Stack(tmp_path, allow="10.0.0.0/8, not-a-network").start()
    try:
        response = await env.http.get("/echo")
        assert response.status_code == 403
        assert "not-a-network" in response.text
    finally:
        await env.stop()


async def test_client_outside_allow_list_is_refused(tmp_path: Path) -> None:
    env = await Stack(tmp_path, allow="10.0.0.0/8").start()
    try:
        response = await env.http.get("/echo")
        assert response.status_code == 403
        assert "127.0.0.1" in response.text
        # 自己声称来自内网也没用：没有声明可信代理时不看 X-Forwarded-For
        spoofed = await env.http.get("/echo", headers={"X-Forwarded-For": "10.1.2.3"})
        assert spoofed.status_code == 403
    finally:
        await env.stop()


async def test_forwarded_for_is_used_only_for_trusted_hops(tmp_path: Path) -> None:
    env = await Stack(tmp_path, allow="10.0.0.0/8", trust_forwarded_for=1).start()
    try:
        # 可信代理会把真实来源追加在最后；前面的内容是客户端自己写的，不可信
        ok = await env.http.get("/echo", headers={"X-Forwarded-For": "8.8.8.8, 10.1.2.3"})
        assert ok.status_code == 200
        assert ok.json()["headers"]["x-forwarded-for"] == "10.1.2.3"
        spoofed = await env.http.get("/echo", headers={"X-Forwarded-For": "10.1.2.3, 8.8.8.8"})
        assert spoofed.status_code == 403
        assert "8.8.8.8" in spoofed.text
    finally:
        await env.stop()


async def test_internal_and_worker_registration_paths_are_blocked(stack: Stack) -> None:
    for path in ("/_worker/info", "/_worker/cleanup?days=30", "/w/default/_worker/info"):
        response = await stack.http.get(path)
        assert response.status_code == 403, path
    cleanup = await stack.http.post("/_worker/cleanup?days=1")
    assert cleanup.status_code == 403
    register = await stack.http.post("/api/v3/worker/register-worker", json={})
    assert register.status_code == 403
    assert "Worker" in register.text
    sneaky = await stack.http.get("/w/default/%5Fworker/info")
    assert sneaky.status_code == 403
    assert (await stack.http.get("/_worker/healthz")).status_code == 200


async def test_the_servers_own_addresses_are_never_passed_on(stack: Stack) -> None:
    """server 自己的地址，不管用什么方法访问，都由 server 回答，不会被转给 blender worker。"""
    # 探活工具和 curl -I 用的是 HEAD
    for path in ("/vi/health", "/_relay/healthz", "/_relay/", "/_dl/install.sh"):
        head = await stack.http.head(path)
        assert head.status_code == 200, path
        assert head.content == b""

    seen = stack.first.flamenco.seen
    before = len(seen)
    cases = (
        ("POST", "/vi/health", 404),
        ("POST", "/_relay/healthz", 404),
        ("DELETE", "/_relay/", 404),
        ("GET", "/_relay/no-such-page", 404),
        ("PUT", "/_dl/install.sh", 404),
        ("POST", "/_native/default/", 404),
        ("GET", "/_tunnel", 426),  # 不是 daemon 的连接方式
        ("POST", "/_tunnel", 426),
    )
    for method, path, expected in cases:
        response = await stack.http.request(method, path)
        assert response.status_code == expected, (method, path, response.status_code, response.text)
    assert seen[before:] == [], "这些请求一个都不应该到达 blender worker"

    # 普通地址照常转发
    assert (await stack.http.get("/echo")).status_code == 200
    assert seen[before:] == [("GET", "/echo")]


async def test_status_page_and_downloads(stack: Stack) -> None:
    page = await stack.http.get("/_relay/")
    assert page.status_code == 200
    assert "在线" in page.text and "/w/default" in page.text
    assert "Mac Studio" not in page.text and "MacBook" not in page.text

    health = (await stack.http.get("/_relay/healthz")).json()
    assert health["status"] == "ok"
    assert health["workers"][0]["slug"] == "default" and health["workers"][0]["online"] is True

    daemon = await stack.http.get("/_dl/bw_daemon.py")
    assert daemon.status_code == 200
    assert "blender worker 上的常驻程序" in daemon.text
    assert (await stack.http.get("/_dl/../app/app.py")).status_code in (403, 404)
    assert (await stack.http.get("/_dl/nothing")).status_code == 404
