"""访问控制和 blender worker 的名单。"""

from __future__ import annotations

import asyncio
import time

import pytest

from app.core.access import Access, bearer_token
from app.core.registry import JoinRefused, WorkerRegistry, slugify

TOKEN = "a-long-enough-token-000"
ONE = "machine-one-0001"
TWO = "machine-two-0002"


def _scope(peer: str, forwarded: str | None = None, proto: str | None = None) -> dict:
    headers = []
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode()))
    if proto is not None:
        headers.append((b"x-forwarded-proto", proto.encode()))
    return {"client": (peer, 1234), "headers": headers, "scheme": "http"}


def test_access_networks() -> None:
    access = Access("10.0.0.0/8, 192.168.1.0/24\n::1 2001:db8::/32", 0)
    assert access.configured and not access.error
    for ip in ("10.2.3.4", "192.168.1.200", "::1", "2001:db8::5", "::ffff:10.1.1.1"):
        assert access.allowed(ip), ip
    for ip in ("11.0.0.1", "192.168.2.1", "8.8.8.8", "", "not-an-ip", "2001:db9::1"):
        assert not access.allowed(ip), ip
    assert not Access("", 0).configured
    broken = Access("10.0.0.0/8, nonsense", 0)
    assert not broken.configured and "nonsense" in broken.error


def test_client_ip_and_scheme_follow_trusted_hops() -> None:
    direct = Access("10.0.0.0/8", 0)
    assert direct.client_ip(_scope("203.0.113.9", "10.1.1.1")) == "203.0.113.9"
    assert direct.scheme(_scope("203.0.113.9", proto="https")) == "http"

    one = Access("10.0.0.0/8", 1)
    assert one.client_ip(_scope("10.9.9.9", "1.1.1.1, 10.1.1.1")) == "10.1.1.1"
    assert one.client_ip(_scope("10.9.9.9")) == "10.9.9.9"  # 代理没带这个头时退回直连地址
    assert one.scheme(_scope("10.9.9.9", proto="https")) == "https"
    assert one.scheme(_scope("10.9.9.9", proto="gopher")) == "http"

    two = Access("10.0.0.0/8", 2)
    assert two.client_ip(_scope("10.9.9.9", "6.6.6.6, 10.1.1.1, 10.8.8.8")) == "10.1.1.1"
    assert two.client_ip(_scope("10.9.9.9", "10.1.1.1")) == "10.9.9.9"


def test_bearer_token() -> None:
    assert bearer_token([(b"authorization", b"Bearer abc")]) == "abc"
    assert bearer_token([(b"authorization", b"bearer  abc ")]) == "abc"
    assert bearer_token([(b"authorization", b"Basic abc")]) == ""
    assert bearer_token([]) == ""


def test_join_token_must_be_configured_and_long_enough() -> None:
    registry = WorkerRegistry(TOKEN)
    assert not registry.problems
    assert registry.token_ok(TOKEN)
    assert not registry.token_ok(TOKEN + "x") and not registry.token_ok("")

    missing = WorkerRegistry("")
    assert "BW_TOKEN" in missing.problems[0] and not missing.token_ok("")
    short = WorkerRegistry("short")
    assert "16" in short.problems[0] and not short.token_ok("short")


def test_names_become_addresses() -> None:
    assert slugify("render-01") == "render-01"
    assert slugify("Render Box 2") == "render-box-2"
    assert slugify("  studio.local ") == "studio-local"
    # 换算不了的字符（比如中文）会丢掉，所以加一段校验码，免得不同的名字撞到同一个地址
    one, two = slugify("三楼机房 A"), slugify("五楼机房 A")
    assert one.startswith("a-") and two.startswith("a-") and one != two
    assert slugify("渲染机") != slugify("备用机") and slugify("渲染机").startswith("worker-")
    assert slugify("三楼机房 A") == one  # 同一个名字每次得到同一个地址
    long = slugify("x" * 80)
    assert len(long) <= 32 and long == "x" * 32


def test_a_daemon_joins_and_comes_back_as_the_same_worker() -> None:
    registry = WorkerRegistry(TOKEN)
    assert registry.workers() == [] and registry.only() is None

    # 只是询问（握手之前）：不改动名单
    candidate = registry.check("Render A", ONE, remote="10.0.0.5")
    assert candidate.slug == "render-a" and registry.workers() == []

    worker = registry.enlist("Render A", ONE, remote="10.0.0.5", version="0.3.0")
    registry.connected(worker.slug)
    assert [w.slug for w in registry.workers()] == ["render-a"]
    assert worker.online and worker.online_since and worker.version == "0.3.0" and worker.remote == "10.0.0.5"
    assert registry.only() is worker and registry.get("render-a") is worker

    # 同一台再来一条连接，或者断开后重连：还是同一条记录
    assert registry.enlist("Render A", ONE, remote="10.0.0.5") is worker
    registry.disconnected("render-a")
    assert not worker.online and worker.online_since is None and worker.last_seen
    assert registry.enlist("render a", ONE, remote="10.0.0.6") is worker
    assert worker.name == "render a" and worker.remote == "10.0.0.6"


def test_same_name_from_another_machine_is_refused_while_the_first_is_online() -> None:
    registry = WorkerRegistry(TOKEN)
    registry.connected(registry.enlist("render", ONE, remote="10.0.0.5").slug)

    with pytest.raises(JoinRefused) as refused:
        registry.enlist("Render", TWO, remote="10.0.0.9")
    assert refused.value.status == 409
    assert "/w/render" in refused.value.message and "BW_WORKER_NAME" in refused.value.message
    assert [w.instance for w in registry.workers()] == [ONE]
    # 看板上要能看到这次被拒绝的加入，管理员才知道有台机器名字重了
    noted = registry.refused()
    assert len(noted) == 1 and noted[0]["remote"] == "10.0.0.9" and noted[0]["slug"] == "render"
    # daemon 会不停重试：同一台只记一条；自检（note=False）不算
    with pytest.raises(JoinRefused):
        registry.check("render", TWO, remote="10.0.0.9")
    with pytest.raises(JoinRefused):
        registry.check("render", "machine-three-03", remote="10.0.0.7", note=False)
    assert len(registry.refused()) == 1

    # 原来那台离线之后，新机器可以用这个名字（比如重装了系统）
    registry.disconnected("render")
    taken = registry.enlist("render", TWO, remote="10.0.0.9")
    registry.connected("render")
    assert taken.instance == TWO and [w.instance for w in registry.workers()] == [TWO]
    assert registry.refused() == []
    # 反过来，这时原来那台再回来就轮到它被拒绝
    with pytest.raises(JoinRefused):
        registry.enlist("render", ONE)


def test_bad_name_or_missing_id_is_refused() -> None:
    registry = WorkerRegistry(TOKEN)
    with pytest.raises(JoinRefused) as no_name:
        registry.check("   ", ONE)
    assert no_name.value.status == 400 and "BW_WORKER_NAME" in no_name.value.message
    for bad in ("", "short", "has space 000000", "x" * 65):
        with pytest.raises(JoinRefused) as old:
            registry.check("render", bad)
        assert old.value.status == 400 and "bw_daemon.py" in old.value.message
    assert registry.workers() == []


def test_offline_workers_are_forgotten_after_a_while() -> None:
    registry = WorkerRegistry(TOKEN, keep_offline_seconds=60)
    registry.connected(registry.enlist("a", ONE).slug)
    registry.connected(registry.enlist("b", TWO).slug)
    registry.disconnected("a")
    assert [w.slug for w in registry.workers()] == ["a", "b"]  # 刚离线：还留在名单里，显示为离线

    registry.get("a").last_seen = time.time() - 61
    registry.get("b").last_seen = time.time() - 3600  # 在线的不管多久都留着
    assert [w.slug for w in registry.workers()] == ["b"]
    assert registry.get("a") is None and registry.only().slug == "b"


async def test_waiting_for_a_worker_to_show_up() -> None:
    registry = WorkerRegistry(TOKEN, settle_seconds=30)
    assert registry.settling and not WorkerRegistry(TOKEN, settle_seconds=0).settling

    started = time.monotonic()
    assert await registry.wait_for("late", 0.2) is None
    assert 0.15 < time.monotonic() - started < 1.0

    async def join_later() -> None:
        await asyncio.sleep(0.1)
        registry.connected(registry.enlist("late", ONE).slug)

    task = asyncio.create_task(join_later())
    started = time.monotonic()
    found = await registry.wait_for("late", 5)
    assert found is not None and found.slug == "late" and time.monotonic() - started < 2.0
    await task

    # 不指定名字：名单里恰好一台时就是它，多于一台时说不清是谁
    assert (await registry.wait_for(None, 0.1)).slug == "late"
    registry.connected(registry.enlist("other", TWO).slug)
    assert await registry.wait_for(None, 0.1) is None
