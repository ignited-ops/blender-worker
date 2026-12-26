"""daemon 的自检：一次性的握手探测、check 命令，以及 server 用内部证书时怎么连。"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import ssl
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from daemon import bw_daemon
from tests.conftest import TOKEN, Daemon, Served, Stack, machine_id, wait_until


def _cfg(env: Stack, **overrides: Any) -> bw_daemon.Config:
    """和 Stack 里那个 daemon 同一台机器（同名、同编号）上跑的自检。"""
    cfg = bw_daemon.Config(
        server=env.server.url,
        token=TOKEN,
        name="default",
        instance=machine_id("default"),
        flamenco=env.first.upstream.url,
        renders=str(env.renders),
        blender="none",
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def _fake_blender(tmp_path: Path) -> Path:
    path = tmp_path / "fake-blender"
    path.write_text('#!/bin/sh\necho "Blender 5.3.1"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


# ---- 探测：只握一次手，确认地址、口令、名字和 WebSocket 通路 ----


async def test_probe_confirms_token_without_becoming_a_link(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start(daemon=False)
    try:
        result = await bw_daemon.probe(_cfg(env, name="三楼 Render"))
        assert result["name"] == "三楼 Render" and result["worker"].startswith("render-")
        assert result["online"] is False
        assert result["frames"] is True, "握手之后还要确认数据帧能过来"
        # 探测不能让这台机器出现在名单里，更不能让 server 以为它上线了
        assert env.registry.workers() == []
        stats = env.hub.stats(result["worker"])
        assert stats["links"] == 0 and not stats["online"] and stats["connected_since"] is None
        assert (await env.http.get("/_relay/healthz")).status_code == 503
    finally:
        await env.stop()


async def test_probe_leaves_a_running_daemon_alone(stack: Stack) -> None:
    since = stack.hub.stats("default")["connected_since"]
    for _ in range(5):
        result = await bw_daemon.probe(_cfg(stack))
        assert result["worker"] == "default" and result["online"] is True  # 同一台机器上的 daemon 正在线
        # 探测的连接要是进了连接池，请求就可能被派到这条马上要关的连接上
        assert (await stack.http.get("/echo")).status_code == 200
    assert stack.hub.stats("default")["connected_since"] == since
    assert [w.slug for w in stack.registry.workers()] == ["default"]


async def test_probe_reports_why_it_was_refused(stack: Stack) -> None:
    with pytest.raises(bw_daemon.HandshakeError) as wrong:
        await bw_daemon.probe(_cfg(stack, token="not-the-right-token-0123456789"))
    assert wrong.value.status == 401
    text = bw_daemon.connect_problem(wrong.value)
    assert "401" in text and "BW_TOKEN" in text
    assert "BW_TOKEN" in bw_daemon._connect_hint(wrong.value)

    # 另一台机器（编号不同）想用一个已经在线的名字
    with pytest.raises(bw_daemon.HandshakeError) as taken:
        await bw_daemon.probe(_cfg(stack, name="Default", instance="some-other-machine"))
    assert taken.value.status == 409
    text = bw_daemon.connect_problem(taken.value)
    assert "409" in text and "/w/default" in text and "BW_WORKER_NAME" in text
    assert "BW_WORKER_NAME" in bw_daemon._connect_hint(taken.value)
    # 自检被拒绝不算一次真正的加入，看板上不用提示
    assert stack.registry.refused() == []

    assert (await stack.http.get("/echo")).status_code == 200


async def test_probe_says_so_when_the_server_has_no_join_token(tmp_path: Path) -> None:
    env = await Stack(tmp_path, token="").start(daemon=False)
    try:
        with pytest.raises(bw_daemon.HandshakeError) as closed:
            await bw_daemon.probe(_cfg(env))
        assert closed.value.status == 503
        text = bw_daemon.connect_problem(closed.value)
        assert "503" in text and "BW_TOKEN" in text
        health = await env.http.get("/_relay/healthz")
        assert any("BW_TOKEN" in problem for problem in health.json()["problems"])
    finally:
        await env.stop()


async def test_probe_says_so_when_nothing_listens(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start(daemon=False)
    port = env.server.port
    await env.stop()
    cfg = bw_daemon.Config(
        server=f"http://127.0.0.1:{port}", token=TOKEN, name="check", instance="check-machine-01", blender="none"
    )
    with pytest.raises(OSError) as refused:
        await bw_daemon.probe(cfg, timeout=3)
    assert "连不上 server" in bw_daemon.connect_problem(refused.value)


# ---- check 命令 ----


async def _check(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    # main 里面自己起事件循环，所以放到另一个线程里跑
    code = await asyncio.to_thread(bw_daemon.main, ["check", *argv])
    return code, capsys.readouterr().out


async def test_check_command_reports_each_item(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = await Stack(tmp_path).start(daemon=False)
    blender = _fake_blender(tmp_path)
    base = ["--server", env.server.url, "--flamenco", env.first.upstream.url, "--blender", str(blender)]
    base += ["--name", "Render 01", "--id-file", str(tmp_path / "daemon-id")]
    try:
        code, out = await _check(capsys, *base, "--token", TOKEN, "--renders", str(env.renders))
        assert code == 0, out
        assert "失败" not in out, out
        assert "Blender 5.3.1" in out
        assert "Flamenco Manager 3.9.3" in out and "default-worker" in out
        assert str(env.renders) in out
        assert "口令有效" in out and f"{env.server.url}/w/render-01" in out and "daemon 启动后" in out
        assert TOKEN not in out, "输出里不能带口令"
        # 检查完之后 server 上不该留下连接，名单里也不该多出这台
        assert env.hub.stats("render-01")["links"] == 0 and env.registry.workers() == []
        # 机器编号存了下来，以后一直用同一个
        saved = (tmp_path / "daemon-id").read_text(encoding="utf-8").strip()
        assert len(saved) == 16
        await _check(capsys, *base, "--token", TOKEN, "--renders", str(env.renders))
        assert (tmp_path / "daemon-id").read_text(encoding="utf-8").strip() == saved

        code, out = await _check(
            capsys, *base, "--token", "not-the-right-token-0123456789", "--renders", str(env.renders)
        )
        assert code == 1 and "401" in out and "BW_TOKEN" in out

        code, out = await _check(capsys, *base, "--token", TOKEN, "--renders", str(tmp_path / "nowhere" / "renders"))
        assert code == 1 and "渲染结果目录不存在" in out

        await env.first.upstream.stop()
        env.first.upstream = None
        code, out = await _check(capsys, *base, "--token", TOKEN, "--renders", str(env.renders))
        assert code == 1 and "Flamenco Manager 没有响应" in out
        assert "口令有效" in out, "一项失败不影响其他项照常检查"
    finally:
        await env.stop()


async def test_check_command_reads_the_env_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = await Stack(tmp_path).start(daemon=False)
    config = tmp_path / "daemon.env"
    config.write_text(
        f"BW_SERVER_URL={env.server.url}\nBW_TOKEN={TOKEN}\nBW_WORKER_NAME=三楼渲染机\n"
        f"BW_FLAMENCO_URL={env.first.upstream.url}\nBW_RENDERS_DIR={env.renders}\n"
        f"BW_BLENDER_BIN={_fake_blender(tmp_path)}\nBW_RETENTION_DAYS=30\n",
        encoding="utf-8",
    )
    try:
        code, out = await _check(capsys, "--env-file", str(config))
        assert code == 0, out
        assert "三楼渲染机" in out and "保留 30 天" in out and "口令有效" in out
    finally:
        await env.stop()


async def test_check_command_without_config_says_what_is_missing(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = await _check(capsys, "--blender", "none", "--renders", "/nonexistent/renders")
    assert code == 1
    assert "BW_SERVER_URL" in out and "找不到 Blender" in out


# ---- server 用 https，证书由内部 CA 签发 ----


@pytest.fixture(scope="module")
def tls_files(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("没有 openssl，生成不了测试证书")
    folder = tmp_path_factory.mktemp("tls")
    cert, key = folder / "cert.pem", folder / "key.pem"
    made = subprocess.run(
        [
            openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
            "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],  # fmt: skip
        capture_output=True,
        text=True,
    )
    if made.returncode != 0:
        pytest.skip("openssl 生成不了测试证书：" + made.stderr[-200:])
    return cert, key


async def _tls_stack(tmp_path: Path, tls_files: tuple[Path, Path]) -> tuple[Stack, str]:
    cert, key = tls_files
    env = Stack(tmp_path)
    await env.first.start_upstream()
    env.server = await Served(env.app, ssl_certfile=str(cert), ssl_keyfile=str(key)).start()
    return env, f"https://localhost:{env.server.port}"


async def test_daemon_connects_over_tls_with_an_internal_ca(tmp_path: Path, tls_files: tuple[Path, Path]) -> None:
    env, url = await _tls_stack(tmp_path, tls_files)
    cert = str(tls_files[0])
    daemon = Daemon(url, env.first.upstream.url, env.renders, ca_file=cert)
    try:
        # 没有指定 CA：证书校验不过，并且要告诉人怎么办
        with pytest.raises(ssl.SSLError) as unknown:
            await bw_daemon.probe(_cfg(env, server=url))
        text = bw_daemon.connect_problem(unknown.value)
        assert "证书" in text and "BW_CA_FILE" in text

        assert (await bw_daemon.probe(_cfg(env, server=url, ca_file=cert)))["worker"] == "default"
        assert (await bw_daemon.probe(_cfg(env, server=url, insecure=True)))["worker"] == "default"

        await daemon.start()
        await wait_until(lambda: env.hub.stats("default")["idle"] >= 1, message="daemon 没有通过 https 连上 server")
        async with httpx.AsyncClient(
            base_url=url, verify=ssl.create_default_context(cafile=cert), trust_env=False
        ) as http:
            echoed = await http.get("/echo")
            assert echoed.status_code == 200 and echoed.json()["name"] == "default"
    finally:
        await daemon.stop()
        await env.stop()


async def test_daemon_explains_a_certificate_it_cannot_verify(tmp_path: Path, tls_files: tuple[Path, Path]) -> None:
    env, url = await _tls_stack(tmp_path, tls_files)
    daemon = Daemon(url, env.first.upstream.url, env.renders)
    try:
        await daemon.start()
        await wait_until(lambda: bool(daemon.client._last_error), message="daemon 没有报告连接失败")
        assert "BW_CA_FILE" in daemon.client._last_error
        assert not env.hub.online("default")
    finally:
        await daemon.stop()
        await env.stop()


def test_tls_context_uses_the_system_bundle_when_python_ships_none(
    monkeypatch: pytest.MonkeyPatch, tls_files: tuple[Path, Path]
) -> None:
    """Blender 自带的 Python 没有带根证书，这时改用系统的那一份。"""
    cert = str(tls_files[0])
    empty = ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/dev/null/cert.pem", "SSL_CERT_DIR", "/dev/null/certs")
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: empty)
    monkeypatch.setattr(bw_daemon, "_CA_BUNDLES", ("/nonexistent/bundle.pem", cert))
    before = ssl.create_default_context().cert_store_stats()["x509"]
    ctx = bw_daemon.tls_context(bw_daemon.Config())
    assert ctx.cert_store_stats()["x509"] == before + 1
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname

    # Python 自己带了根证书时不去动它
    present = ssl.DefaultVerifyPaths(cert, None, "SSL_CERT_FILE", cert, "SSL_CERT_DIR", "/dev/null/certs")
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: present)
    assert bw_daemon.tls_context(bw_daemon.Config()).cert_store_stats()["x509"] == before

    insecure = bw_daemon.tls_context(bw_daemon.Config(insecure=True))
    assert insecure.verify_mode == ssl.CERT_NONE and not insecure.check_hostname


def test_ca_file_comes_from_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = tmp_path / "daemon.env"
    env.write_text("BW_SERVER_URL=https://render.example.internal\nBW_CA_FILE=~/company-ca.pem\n", encoding="utf-8")
    args = argparse.Namespace(env_file=str(env))
    assert bw_daemon.build_config(args).ca_file == "~/company-ca.pem"
    monkeypatch.setenv("BW_CA_FILE", "/etc/company/ca.pem")
    assert bw_daemon.build_config(args).ca_file == "/etc/company/ca.pem"
    args.ca_file = "/from/flag.pem"
    assert bw_daemon.build_config(args).ca_file == "/from/flag.pem"
