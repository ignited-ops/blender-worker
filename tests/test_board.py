"""看板：连上来的 blender worker 自动出现，能看到每台的状态、任务和进度。只读。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from app.board.service import results_path
from tests.conftest import Daemon, Stack, fake_blender, wait_until

BOARD = "/api/board/v1/board"


async def board(env: Stack, query: str = "") -> dict[str, Any]:
    response = await env.http.get(BOARD + query)
    assert response.status_code == 200, response.text
    return response.json()


def by_slug(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {view["slug"]: view for view in data["workers"]}


async def board_until(env: Stack, check: Any, query: str = "") -> dict[str, Any]:
    """反复读看板，直到 check(看板数据) 成立。"""
    for _ in range(200):
        data = await board(env, query)
        if check(data):
            return data
        await asyncio.sleep(0.05)
    raise AssertionError("看板一直没有变成期望的样子")


# ---------------------------------------------------------------- 自动出现、离线、被忘掉


async def test_workers_appear_by_connecting_and_show_offline_after_they_drop(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a",)).start(daemon=False)
    try:
        empty = await board(env)
        assert empty["workers"] == [] and empty["available"] == 0 and empty["recommended"] is None
        assert empty["server_url"] == env.server.url and empty["version"] == "0.3.0"

        # 没有任何登记步骤：daemon 带着口令连上来，就在看板上了
        await env.start_daemon("render-a", name="Render A")
        data = await board(env)
        (view,) = data["workers"]
        assert (view["slug"], view["name"], view["online"], view["state"]) == ("render-a", "Render A", True, "idle")
        assert view["state_text"] == "空闲" and view["message"] == ""
        assert view["counts"] == {"queue": 0, "running": 0, "paused": 0, "done": 0, "failed": 0, "total": 0}
        assert view["load"] == 0 and view["jobs"] == [] and view["recent"] == []
        assert view["connected_since"] and view["first_seen"] and view["remote"] == "127.0.0.1"
        assert view["daemon_version"] == "0.3.0" and view["flamenco_version"] == "3.9.3"
        assert view["urls"] == {
            "submit": f"{env.server.url}/w/render-a",
            "addon_zip": f"{env.server.url}/w/render-a/flamenco-addon.zip",
            "flamenco": f"{env.server.url}/_native/render-a/",
            "renders": f"{env.server.url}/w/render-a/_renders/",
            "health": f"{env.server.url}/w/render-a/_worker/healthz",
        }
        assert data["available"] == 1 and data["recommended"]["slug"] == "render-a"

        # 名字是中文也行：地址名由名字换算出来
        other = await Daemon(env.server.url, env.first.upstream.url, env.renders, name="渲染机 03").start()
        data = await board_until(env, lambda d: len(d["workers"]) == 2)
        chinese = next(view for view in data["workers"] if view["name"] == "渲染机 03")
        assert chinese["slug"].startswith("03-") and chinese["online"] is True
        assert (await env.http.get(f"/w/{chinese['slug']}/echo")).status_code == 200
        await other.stop()

        # 断开之后留在看板上，显示离线
        await env.workers["render-a"].stop_daemon()
        data = await board_until(env, lambda d: not any(view["online"] for view in d["workers"]))
        view = by_slug(data)["render-a"]
        assert (view["state"], view["state_text"], view["counts"], view["load"]) == ("offline", "离线", None, None)
        assert view["connected_since"] is None and view["last_seen"]
        assert data["available"] == 0 and data["recommended"] is None

        # 重新连上：还是同一台，不是多出一台
        await env.start_daemon("render-a", name="Render A")
        data = await board(env)
        assert [v["slug"] for v in data["workers"] if v["online"]] == ["render-a"]
        assert len(data["workers"]) == 2
    finally:
        await env.stop()


async def test_offline_workers_are_forgotten_after_the_keep_time(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b"), offline_keep_hours=1.0).start()
    try:
        await env.workers["render-b"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-b"))
        assert set(by_slug(await board(env))) == {"render-a", "render-b"}

        # 离线超过保留时间：从名单里去掉；在线的不受影响
        env.registry.get("render-b").last_seen = time.time() - 3601
        assert set(by_slug(await board(env))) == {"render-a"}
        gone = await env.http.get("/w/render-b/echo")
        assert gone.status_code == 404 and "没有叫 render-b 的 blender worker" in gone.text

        # 它回来时重新出现
        await env.start_daemon("render-b")
        assert set(by_slug(await board(env))) == {"render-a", "render-b"}
    finally:
        await env.stop()


async def test_a_second_machine_using_a_taken_name_is_shown_as_refused(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a",)).start()
    try:
        intruder = await Daemon(
            env.server.url, env.first.upstream.url, env.renders, name="Render-A", instance="another-machine-01"
        ).start()
        data = await board_until(env, lambda d: d["refused"])
        (refused,) = data["refused"]
        assert (refused["name"], refused["slug"], refused["remote"]) == ("Render-A", "render-a", "127.0.0.1")
        assert "已经被另一台在线的 blender worker 占用" in refused["reason"] and "BW_WORKER_NAME" in refused["reason"]
        assert refused["at"].endswith("Z")
        # 原来那台不受影响
        assert [(v["slug"], v["online"]) for v in data["workers"]] == [("render-a", True)]
        await intruder.stop()

        page = await env.http.get("/_relay/")
        assert "有一台机器想加入但被拒绝了（来自 127.0.0.1）" in page.text
    finally:
        await env.stop()


# ---------------------------------------------------------------- 状态、任务和进度


async def test_board_shows_jobs_with_progress_for_every_worker(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start()
    try:
        a, b = env.workers["render-a"].flamenco, env.workers["render-b"].flamenco
        root = env.workers["render-a"].renders
        a.add_job(
            "j-active",
            "片头_v3",
            "active",
            done=42,
            total=250,
            user="alice",
            output=f"{root}/alice/片头_v3/{{timestamp}}/######",
            created="2026-12-25T09:00:00Z",
        )
        a.add_job("j-low", "low", "queued", total=10, priority=20, created="2026-12-25T09:01:00Z")
        a.add_job("j-high", "high", "queued", total=10, priority=80, created="2026-12-25T09:02:00Z")
        a.add_job("j-paused", "paused", "paused", done=5, total=10)
        a.add_job("j-stopping", "stopping", "cancel-requested", done=1, total=4, created="2026-12-25T09:03:00Z")
        for index in range(7):
            a.add_job(
                f"j-done-{index}", f"done-{index}", "completed", done=3, total=3, updated=f"2026-12-25T1{index}:00:00Z"
            )
        a.add_job("j-failed", "broken", "failed", done=1, total=8, updated="2026-12-25T18:00:00Z")
        a.add_job("j-canceled", "dropped", "canceled", done=0, total=8, updated="2026-12-25T10:30:00Z")
        b.add_job("j-wait", "waiting", "queued", total=3, user="bob")

        data = await board(env)
        views = by_slug(data)
        assert [views[s]["state"] for s in ("render-a", "render-b", "render-c")] == ["rendering", "waiting", "idle"]
        assert [views[s]["state_text"] for s in ("render-a", "render-b", "render-c")] == ["渲染中", "排队中", "空闲"]
        assert data["available"] == 3

        view = views["render-a"]
        assert view["counts"] == {"queue": 2, "running": 2, "paused": 1, "done": 7, "failed": 2, "total": 14}
        assert view["load"] == 4
        # 正在渲染的在前，然后是排队的（优先级高的先），最后是暂停的
        assert [job["id"] for job in view["jobs"]] == ["j-active", "j-stopping", "j-high", "j-low", "j-paused"]
        # 最近结束的五个，新的在前；失败和取消的也算
        assert [job["id"] for job in view["recent"]] == ["j-failed", "j-done-6", "j-done-5", "j-done-4", "j-done-3"]

        job = view["jobs"][0]
        assert (job["name"], job["status"], job["group"], job["submitter"]) == ("片头_v3", "active", "running", "alice")
        assert (job["steps_completed"], job["steps_total"], job["progress"]) == (42, 250, 0.168)
        assert job["project"] == "demo" and job["frames"] == "1-10" and job["priority"] == 50
        assert job["flamenco_url"] == f"{env.server.url}/w/render-a/app/jobs/j-active"
        assert job["results_url"] == f"{env.server.url}/w/render-a/_renders/alice/%E7%89%87%E5%A4%B4_v3/"
        assert view["jobs"][2]["results_url"] == ""  # 没有记录输出位置的任务
        assert [(j["group"], j["progress"]) for j in view["recent"][:2]] == [("failed", 0.125), ("done", 1.0)]

        assert views["render-b"]["jobs"][0]["submitter"] == "bob" and views["render-b"]["load"] == 1
        assert views["render-c"]["jobs"] == [] and views["render-c"]["load"] == 0
    finally:
        await env.stop()


async def test_board_shows_what_each_machine_is(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start(daemon=False)
    try:
        await env.start_daemon("render-a", blender=fake_blender(tmp_path / "bin", "5.3.1", "Apple M2 Ultra"))
        await env.start_daemon("render-b")  # 这台不知道 Blender 在哪里
        data = await board_until(env, lambda d: by_slug(d)["render-a"]["blender_version"])
        a, b = by_slug(data)["render-a"], by_slug(data)["render-b"]
        assert a["blender_version"] == "5.3.1" and a["render_device"] == "Metal：Apple M2 Ultra"
        assert a["host"]["hostname"] and a["host"]["cpu_count"] > 0
        assert a["disk_total_bytes"] > a["disk_free_bytes"] > 0
        assert b["blender_version"] == "" and b["render_device"] == ""
        assert b["state"] == "idle"  # 不知道 Blender 版本不算故障
    finally:
        await env.stop()


async def test_board_explains_a_worker_that_cannot_render(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start()
    try:
        env.workers["render-a"].flamenco.worker_status = "offline"
        await env.workers["render-b"].upstream.stop()  # Flamenco Manager 没在运行
        env.workers["render-b"].upstream = None
        env.workers["render-c"].flamenco.add_job("j1", "ok", "active", done=1, total=2)

        data = await board(env)
        views = by_slug(data)
        assert views["render-a"]["state"] == "error" and views["render-a"]["state_text"] == "异常"
        assert views["render-a"]["message"] == "这台上没有在线的 Flamenco Worker，任务提交后不会开始渲染"
        assert views["render-a"]["counts"]["total"] == 0  # 任务清单还是读得到的
        assert views["render-b"]["state"] == "error"
        assert views["render-b"]["message"] == "这台上的 Flamenco Manager 没有响应，提交不了任务"
        assert views["render-b"]["counts"] is None and views["render-b"]["online"] is True
        # 出问题的不算能接任务，也不会被推荐
        assert views["render-c"]["state"] == "rendering"
        assert data["available"] == 1 and data["recommended"]["slug"] == "render-c"
        assert "现在只有这一台能接任务" in data["recommended"]["reason"]
        assert [views[s]["recommended"] for s in ("render-a", "render-b", "render-c")] == [False, False, True]
    finally:
        await env.stop()


# ---------------------------------------------------------------- 推荐哪一台


async def test_recommendation_prefers_matching_blender_then_the_shortest_queue(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("a-new", "b-new", "c-old")).start(daemon=False)
    try:
        await env.start_daemon("a-new", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("b-new", blender=fake_blender(tmp_path / "bin", "5.3.0"))
        await env.start_daemon("c-old", blender=fake_blender(tmp_path / "bin", "4.2.3"))
        env.workers["a-new"].flamenco.add_job("j1", "x", "active")
        env.workers["a-new"].flamenco.add_job("j2", "y", "queued")
        env.workers["b-new"].flamenco.add_job("j3", "z", "queued")
        ready = lambda d: all(view["blender_version"] for view in d["workers"])  # noqa: E731

        # 不知道工程是哪个版本：只看谁手上的任务少
        data = await board_until(env, ready)
        assert data["recommended"]["slug"] == "c-old"
        assert data["recommended"]["reason"] == "在合适的机器里任务最少（现在没有任务）"
        assert data["recommended"]["submit_url"] == f"{env.server.url}/w/c-old"
        assert all(view["fit"] == "" for view in data["workers"])

        # 工程是 5.3 保存的：版本一致的优先，其中任务少的那台
        data = await board(env, "?blender=5.3")
        fits = {view["slug"]: view["fit"] for view in data["workers"]}
        assert fits == {"a-new": "same", "b-new": "same", "c-old": "older"}
        assert data["recommended"]["slug"] == "b-new"
        assert data["recommended"]["reason"] == (
            "Blender 版本和工程文件一致；在合适的机器里任务最少（现在有 1 个任务在排队或渲染）"
        )

        # 工程是 4.2 保存的：只有一台版本一致
        data = await board(env, "?blender=4.2.1")
        assert data["recommended"]["slug"] == "c-old"
        assert data["recommended"]["reason"] == "Blender 版本和工程文件一致，比其他几台更合适（现在没有任务）"

        # 工程比所有机器都新：都偏旧，仍然给出最不坏的选择，并说明白
        data = await board(env, "?blender=6.0")
        assert {view["fit"] for view in data["workers"]} == {"older"}
        assert data["recommended"]["slug"] == "c-old" and "可能打不开" in data["recommended"]["reason"]

        # 合适的几台任务一样多时按名字取第一台
        env.workers["b-new"].flamenco.add_job("j4", "w", "queued")
        env.app.state.board.touched("b-new")
        data = await board(env, "?blender=5.3")
        assert data["recommended"]["slug"] == "a-new"
        assert data["recommended"]["reason"] == (
            "Blender 版本和工程文件一致；和其他合适的机器任务一样多（现在有 2 个任务在排队或渲染），按名字取了第一台"
        )
    finally:
        await env.stop()


# ---------------------------------------------------------------- 单个任务


async def test_single_job_endpoint(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start()
    try:
        a = env.workers["render-a"]
        a.flamenco.add_job(
            "0f3c9a1e-01", "片头", "active", done=3, total=12, output=f"{a.renders}/alice/片头/{{timestamp}}/######"
        )
        response = await env.http.get("/api/board/v1/workers/render-a/jobs/0f3c9a1e-01")
        assert response.status_code == 200
        body = response.json()
        assert body["worker"] == {"slug": "render-a", "name": "render-a"}
        assert (body["job"]["status"], body["job"]["progress"], body["job"]["steps_total"]) == ("active", 0.25, 12)
        assert body["job"]["results_url"] == f"{env.server.url}/w/render-a/_renders/alice/%E7%89%87%E5%A4%B4/"
        assert response.headers["cache-control"] == "no-store"

        # 进度是现查的，不是几秒前的
        a.flamenco.jobs["0f3c9a1e-01"]["steps_completed"] = 6
        assert (await env.http.get("/api/board/v1/workers/render-a/jobs/0f3c9a1e-01")).json()["job"]["progress"] == 0.5

        cases = {
            "/api/board/v1/workers/render-a/jobs/no-such-job": (
                404,
                "unknown_job",
                "render-a 上没有编号为 no-such-job",
            ),
            "/api/board/v1/workers/render-a/jobs/bad%20id": (404, "unknown_job", "任务编号的格式不对"),
            "/api/board/v1/workers/render-z/jobs/0f3c9a1e-01": (404, "unknown_worker", "没有叫 render-z 的"),
        }
        for url, (status, code, message) in cases.items():
            response = await env.http.get(url)
            assert (response.status_code, response.json()["error"]) == (status, code), url
            assert message in response.json()["message"]

        await env.workers["render-b"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-b"))
        offline = await env.http.get("/api/board/v1/workers/render-b/jobs/0f3c9a1e-01")
        assert (offline.status_code, offline.json()["error"]) == (503, "offline")
        assert "render-b 现在没有连上 server" in offline.json()["message"]
    finally:
        await env.stop()


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("/renders/alice/片头/{timestamp}/######", "/w/r/_renders/alice/%E7%89%87%E5%A4%B4/"),
        ("/renders/alice/shot 010/2026-12-26_101500/######", "/w/r/_renders/alice/shot%20010/2026-12-26_101500/"),
        ("/renders/alice/job/frame_####.png", "/w/r/_renders/alice/job/"),
        ("/renders/alice/job/out.mp4", "/w/r/_renders/alice/job/"),
        ("/renders/alice/job/", "/w/r/_renders/alice/job/"),
        ("/renders", "/w/r/_renders/"),
        # 不在渲染结果目录里的输出没有浏览地址
        ("/other/alice/job/######", ""),
        ("/renders-old/alice/job/######", ""),
        ("/renders/../etc/passwd", ""),
        ("relative/path/######", ""),
        ("", ""),
    ],
)
def test_results_path(output: str, expected: str) -> None:
    assert results_path("r", output, "/renders") == expected
    assert results_path("r", output, "/renders/") == expected
    assert results_path("r", output, "") == ""


# ---------------------------------------------------------------- 只读、谁能读、出错不连累别的


async def test_board_only_reads(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        env.flamenco.add_job("j1", "x", "active", done=1, total=2)
        await board(env)
        await env.http.get("/api/board/v1/workers/default/jobs/j1")
        await env.http.get("/_relay/")
        assert env.flamenco.seen and all(method == "GET" for method, _path in env.flamenco.seen)

        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for url in (BOARD, "/api/board/v1/workers/default/jobs/j1"):
                response = await env.http.request(method, url, json={"status": "canceled"})
                assert response.status_code in (404, 405), (method, url)
        # 看板名下没有别的地址，写操作一个也没有；这些请求也不会被当成普通请求转给 Flamenco
        for url in ("/api/board/v1/workers", "/api/board/v1/settings", "/api/board/v1/workers/default/jobs/j1/cancel"):
            response = await env.http.post(url, json={})
            assert response.status_code in (404, 405), url
        assert all(method == "GET" for method, _path in env.flamenco.seen)
        assert env.flamenco.jobs["j1"]["status"] == "active"
        # 以前的管理接口（添加机器、改设置）已经不存在
        assert (await env.http.post("/api/console/v1/workers", json={"name": "x"})).status_code == 404
        assert (await env.http.get("/api/console/v1/session")).status_code == 404
    finally:
        await env.stop()


async def test_board_is_limited_to_the_allowed_networks(tmp_path: Path) -> None:
    env = await Stack(tmp_path, allow="10.0.0.0/8").start()
    try:
        for url in (BOARD, "/api/board/v1/workers/default/jobs/j1"):
            response = await env.http.get(url)
            assert response.status_code == 403
            assert response.json() == {"error": "forbidden", "message": "你的地址 127.0.0.1 不在允许访问的网段内"}
        assert (await env.http.get("/_relay/")).status_code == 403
    finally:
        await env.stop()


async def test_separately_deployed_board_frontend_needs_to_be_listed(tmp_path: Path) -> None:
    env = await Stack(tmp_path, board_origins="https://board.example.internal, http://localhost:13000/").start()
    try:
        allowed = await env.http.get(BOARD, headers={"Origin": "https://board.example.internal"})
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "https://board.example.internal"
        assert allowed.headers["vary"] == "Origin"
        # 只读数据，不带登录信息，所以不需要也不允许带 cookie
        assert "access-control-allow-credentials" not in allowed.headers

        local = await env.http.get(BOARD, headers={"Origin": "http://localhost:13000"})
        assert local.headers["access-control-allow-origin"] == "http://localhost:13000"

        preflight = await env.http.options(
            BOARD, headers={"Origin": "https://board.example.internal", "Access-Control-Request-Method": "GET"}
        )
        assert preflight.status_code == 204
        assert preflight.headers["access-control-allow-methods"] == "GET, HEAD, OPTIONS"

        stranger = await env.http.get(BOARD, headers={"Origin": "https://evil.example.com"})
        assert stranger.status_code == 403
        assert stranger.json()["error"] == "origin_not_allowed"
        assert (
            "https://evil.example.com" in stranger.json()["message"]
            and "BW_BOARD_ORIGINS" in stranger.json()["message"]
        )
        assert "access-control-allow-origin" not in stranger.headers

        # 页面和接口在同一个地址下（server 自带的状态页）：不需要登记
        same = await env.http.get(BOARD, headers={"Origin": env.server.url})
        assert same.status_code == 200
        # 没有 Origin 的请求（脚本、curl）照常
        assert (await env.http.get(BOARD)).status_code == 200
    finally:
        await env.stop()


async def test_board_failure_does_not_affect_submitting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = await Stack(tmp_path).start()
    try:

        async def broken(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("看板代码里的缺陷")

        monkeypatch.setattr(env.app.state.board, "snapshot", broken)
        monkeypatch.setattr(env.app.state.board, "job", broken)

        response = await env.http.get(BOARD)
        assert response.status_code == 500
        assert response.json()["error"] == "board_failed" and "提交和渲染不受影响" in response.json()["message"]
        assert (await env.http.get("/api/board/v1/workers/default/jobs/j1")).status_code == 500
        page = await env.http.get("/_relay/")
        assert page.status_code == 500 and "提交和渲染不受影响" in page.text

        # 转发照常
        assert (await env.http.get("/w/default/echo")).status_code == 200
        assert (await env.http.get("/api/v3/version")).json()["version"] == "3.9.3"
        assert (await env.http.get("/_relay/healthz")).status_code == 200
    finally:
        await env.stop()


async def test_one_slow_worker_does_not_hide_the_others(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.board import service

    monkeypatch.setattr(service, "JOBS_TIMEOUT", 0.3)
    monkeypatch.setattr(service, "INFO_TIMEOUT", 0.3)
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start()
    try:
        env.workers["render-b"].flamenco.jobs_delay = 5.0

        started = time.monotonic()
        data = await board(env)
        assert time.monotonic() - started < 3
        views = by_slug(data)
        assert views["render-a"]["state"] == "idle"
        assert views["render-b"]["state"] == "error" and "响应超时" in views["render-b"]["message"]
        # 慢的那台不能接任务，推荐的是另一台
        assert data["recommended"]["slug"] == "render-a"
    finally:
        await env.stop()


async def test_board_shows_a_job_right_after_it_is_submitted_through_the_relay(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        assert by_slug(await board(env))["default"]["jobs"] == []
        job = {
            "name": "刚提交的",
            "type": "simple-blender-render",
            "priority": 50,
            "settings": {"frames": "1-4", "chunk_size": 1},
            "metadata": {"user.name": "alice", "project": "demo"},
        }
        created = await env.http.post("/w/default/api/v3/jobs", json=job)
        assert created.status_code == 200
        # 任务清单平时会缓存两秒；提交之后要马上能看到
        view = by_slug(await board(env))["default"]
        assert [item["name"] for item in view["jobs"]] == ["刚提交的"]
        assert view["state"] == "waiting" and view["jobs"][0]["steps_total"] == 4
    finally:
        await env.stop()


# ---------------------------------------------------------------- server 自带的状态页


async def test_status_page_shows_the_same_information(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start(daemon=False)
    try:
        await env.start_daemon("render-a", name="Render <A>", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("render-b")
        await env.start_daemon("render-c")
        slug_a = next(w.slug for w in env.registry.workers() if w.name == "Render <A>")
        flamenco = env.workers["render-a"].flamenco
        flamenco.add_job("j1", "片头 <b>v3</b>", "active", done=42, total=250, user="alice & bob")
        flamenco.add_job("j2", "shot_020", "queued", user="bob")
        flamenco.add_job("j3", "held", "paused")
        await env.workers["render-c"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-c"))
        await board_until(env, lambda d: by_slug(d)[slug_a]["blender_version"])
        env.app.state.board.touched(slug_a)

        response = await env.http.get("/_relay/")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        page = response.text
        assert "3 台 blender worker，2 台在线" in page and 'http-equiv="refresh" content="10"' in page
        # 名字和任务名里的特殊字符不会变成网页代码
        assert "Render &lt;A&gt;" in page and "片头 &lt;b&gt;v3&lt;/b&gt;" in page and "alice &amp; bob" in page
        assert "<b>v3</b>" not in page and "Render <A>" not in page
        assert f"{slug_a} · Blender 5.3.1 · Metal：Apple M2 Ultra" in page
        assert "● 渲染中" in page and "● 空闲" in page and "○ 离线" in page
        assert '<progress max="100" value="17"></progress> 17%（42/250）' in page
        assert "shot_020</a> · bob · 排队中" in page and "held</a> · alice · 已暂停" in page
        assert f"<code>{env.server.url}/w/{slug_a}</code>" in page
        assert f'href="/_native/{slug_a}/"' in page and f'href="/w/{slug_a}/_renders/"' in page
        # 怎么加入一台、怎么给 agent 装 Skill
        assert f"curl -fsSL {env.server.url}/_dl/install.sh -o bw-install.sh" in page
        assert f"BW_SERVER_URL={env.server.url} BW_TOKEN=&lt;加入口令&gt; BW_WORKER_NAME=&lt;这台的名字&gt;" in page
        assert f"curl -fsSL {env.server.url}/_dl/install-skill.sh | bash" in page
        # 页面上不出现口令
        assert env.settings.token not in page

        assert (await env.http.head("/_relay/")).status_code == 200
        redirect = await env.http.get("/_relay")
        assert redirect.status_code == 200
    finally:
        await env.stop()


async def test_status_page_before_any_worker_joins(tmp_path: Path) -> None:
    env = await Stack(tmp_path, settle_seconds=60.0).start(daemon=False)
    try:
        page = (await env.http.get("/_relay/")).text
        assert "0 台 blender worker，0 台在线" in page
        assert "还没有 blender worker 连上来。server 刚启动，正在等各台的 daemon 重新连上来。" in page
        assert "它的 daemon 连上后会自动出现在这里" in page
        data = await board(env)
        assert data["settling"] is True and data["workers"] == []
    finally:
        await env.stop()


async def test_board_reports_configuration_problems(tmp_path: Path) -> None:
    env = await Stack(tmp_path, token="short").start(daemon=False)
    try:
        data = await board(env)
        assert any("BW_TOKEN" in problem for problem in data["problems"])
        page = (await env.http.get("/_relay/")).text
        assert 'class="warn"' in page and "BW_TOKEN" in page
        health = await env.http.get("/_relay/healthz")
        assert health.status_code == 503 and any("BW_TOKEN" in p for p in health.json()["problems"])
    finally:
        await env.stop()
