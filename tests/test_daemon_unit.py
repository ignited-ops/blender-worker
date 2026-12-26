"""daemon 里不需要网络的部分，以及用系统自带的旧版 Python 实际跑一遍。"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from daemon import bw_daemon
from tests.conftest import ROOT, TOKEN, Stack, wait_until

DAY = 86400


def _touch(path: Path, age_days: float, data: bytes = b"x" * 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    stamp = time.time() - age_days * DAY
    os.utime(path, (stamp, stamp))
    return path


def test_cleanup_preview_then_delete(tmp_path: Path) -> None:
    root = tmp_path / "renders"
    old = _touch(root / "alice" / "shot" / "old.png", 40, b"x" * 100)
    fresh = _touch(root / "alice" / "shot2" / "new.png", 2)
    lonely = _touch(root / "bob" / "deep" / "er" / "old.exr", 31)
    link = root / "alice" / "link.png"
    os.symlink(old, link)

    plan = bw_daemon.plan_cleanup(str(root), 30)
    assert plan["count"] == 2 and plan["bytes"] == 110
    assert {d["path"] for d in plan["dirs"]} == {"alice/shot", "bob/deep/er"}
    assert old.exists() and lonely.exists(), "预览不能删任何东西"

    result = bw_daemon.run_cleanup(str(root), 30)
    assert result["deleted"] == 2 and result["freed_bytes"] == 110
    assert not old.exists() and not lonely.exists() and fresh.exists()
    # 删空的目录一并清掉，但每个人的那一层目录保留
    assert not (root / "alice" / "shot").exists() and not (root / "bob" / "deep").exists()
    assert (root / "bob").is_dir() and (root / "alice" / "shot2").is_dir()
    assert os.path.islink(link), "软链接本身不动"


def test_cleanup_refuses_unsafe_targets(tmp_path: Path) -> None:
    wrong = tmp_path / "documents"
    _touch(wrong / "a.txt", 100)
    with pytest.raises(bw_daemon.CleanupError, match="renders"):
        bw_daemon.plan_cleanup(str(wrong), 30)
    with pytest.raises(bw_daemon.CleanupError):
        bw_daemon.plan_cleanup(str(tmp_path / "renders"), 30)  # 不存在
    (tmp_path / "renders").mkdir()
    with pytest.raises(bw_daemon.CleanupError):
        bw_daemon.plan_cleanup(str(tmp_path / "renders"), 0)
    assert (wrong / "a.txt").exists()


def test_cleanup_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "renders"
    old = _touch(root / "alice" / "shot" / "old.png", 40)
    assert bw_daemon.main(["cleanup", "--renders", str(root), "--days", "30"]) == 0
    assert "预览" in capsys.readouterr().out and old.exists()
    assert bw_daemon.main(["cleanup", "--renders", str(root), "--days", "30", "--delete"]) == 0
    assert "已删除 1 个文件" in capsys.readouterr().out and not old.exists()
    assert bw_daemon.main(["cleanup", "--renders", str(tmp_path / "nope"), "--days", "30"]) == 1


@pytest.mark.parametrize(
    "header,size,expected",
    [
        ("bytes=0-99", 1000, (0, 99)),
        ("bytes=500-", 1000, (500, 999)),
        ("bytes=-100", 1000, (900, 999)),
        ("bytes=-5000", 1000, (0, 999)),
        ("bytes=990-2000", 1000, (990, 999)),
        ("bytes=1000-", 1000, None),
        ("bytes=5-2", 1000, None),
        ("bytes=0-1,5-6", 1000, None),
        ("items=0-1", 1000, None),
        ("bytes=abc-", 1000, None),
        ("bytes=-0", 1000, None),
    ],
)
def test_parse_range(header: str, size: int, expected: object) -> None:
    assert bw_daemon._parse_range(header, size) == expected


async def test_frames_round_trip() -> None:
    for size in (0, 1, 125, 126, 65535, 65536, 300_000):
        payload = os.urandom(size)
        for masked in (True, False):
            reader = asyncio.StreamReader()
            reader.feed_data(bw_daemon.encode_frame(bw_daemon.OP_BINARY, payload, masked=masked))
            fin, opcode, data = await bw_daemon.read_frame(reader)
            assert fin and opcode == bw_daemon.OP_BINARY and data == payload


def test_config_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token-from-file-0123456789\n", encoding="utf-8")
    env = tmp_path / "daemon.env"
    env.write_text(
        "# 注释\n"
        "BW_SERVER_URL=http://from-file:8080/\n"
        'BW_WORKER_NAME="渲染机 A"\n'
        f"export BW_TOKEN_FILE={token_file}\n"
        "BW_CONNS=6\n"
        "BW_RETENTION_DAYS=30\n",
        encoding="utf-8",
    )
    args = argparse.Namespace(
        env_file=str(env),
        server=None,
        token=None,
        token_file=None,
        id_file=None,
        name=None,
        flamenco=None,
        renders=None,
        blender=None,
        conns=None,
        retention_days=None,
        insecure=None,
    )
    cfg = bw_daemon.build_config(args)
    assert cfg.server == "http://from-file:8080" and cfg.name == "渲染机 A"
    assert cfg.token == "token-from-file-0123456789" and cfg.conns == 6 and cfg.retention_days == 30
    assert cfg.flamenco == "http://127.0.0.1:8080"

    monkeypatch.setenv("BW_SERVER_URL", "http://from-env:9000")
    assert bw_daemon.build_config(args).server == "http://from-env:9000"
    args.server = "https://from-flag"
    assert bw_daemon.build_config(args).server == "https://from-flag"


def test_machine_id_is_created_once_and_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """server 靠这个编号分辨“同一台重连”和“另一台重名”，所以它要存下来，每次启动都一样。"""
    env = tmp_path / "conf" / "daemon.env"
    env.parent.mkdir()
    env.write_text("BW_SERVER_URL=http://server\n", encoding="utf-8")
    monkeypatch.delenv("BW_ID_FILE")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    # 默认放在配置文件旁边；没有配置文件时放在用户目录
    cfg = bw_daemon.build_config(argparse.Namespace(env_file=str(env)))
    assert cfg.id_file == str(env.parent / "daemon-id") and cfg.instance == ""
    assert not (env.parent / "daemon-id").exists(), "只是读配置（比如 info、cleanup 命令）不应该生成编号"
    assert bw_daemon.build_config(argparse.Namespace(env_file=None)).id_file == str(tmp_path / "home" / ".bw-daemon-id")
    assert (
        bw_daemon.build_config(argparse.Namespace(env_file=str(env), id_file="/elsewhere/id")).id_file
        == "/elsewhere/id"
    )

    first = bw_daemon.instance_id(cfg)
    assert len(first) == 16 and (env.parent / "daemon-id").read_text(encoding="utf-8").strip() == first
    assert bw_daemon.instance_id(bw_daemon.build_config(argparse.Namespace(env_file=str(env)))) == first

    # 文件内容不像编号（被人改坏了）：换一个新的并存下来
    (env.parent / "daemon-id").write_text("not an id\n", encoding="utf-8")
    fresh = bw_daemon.load_instance_id(str(env.parent / "daemon-id"))
    assert fresh != first and (env.parent / "daemon-id").read_text(encoding="utf-8").strip() == fresh

    assert stat.S_IMODE((env.parent / "daemon-id").stat().st_mode) == 0o600

    # daemon 和自检同时第一次运行：两边要拿到同一个编号，否则 server 会把它们当成两台重名的机器
    shared = str(tmp_path / "race" / "daemon-id")
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        seen = set(pool.map(bw_daemon.load_instance_id, [shared] * 16))
    assert len(seen) == 1 and Path(shared).read_text(encoding="utf-8").strip() in seen

    # 存不下来（目录不可写）也不影响使用：这次运行临时用一个
    assert len(bw_daemon.load_instance_id("/dev/null/nowhere/daemon-id")) == 16
    # 直接给了编号（测试里这样用）就不去读文件
    assert bw_daemon.instance_id(bw_daemon.Config(instance="given-id-0001", id_file="/dev/null/x")) == "given-id-0001"


def test_run_refuses_incomplete_config(capsys: pytest.CaptureFixture[str]) -> None:
    assert bw_daemon.main(["run"]) == 2
    assert "BW_SERVER_URL" in capsys.readouterr().err
    assert bw_daemon.main(["run", "--server", "http://x", "--token", "short"]) == 2
    assert "16" in capsys.readouterr().err
    assert bw_daemon.main(["run", "--server", "ftp://x", "--token", "a" * 20]) == 2


async def test_info_reports_flamenco_and_storage(stack: Stack) -> None:
    (stack.renders / "a.bin").write_bytes(b"x" * 2048)
    info = await asyncio.to_thread(stack.daemon.info.get, False, True)
    assert info["daemon"]["version"] == bw_daemon.VERSION and info["daemon"]["name"] == "default"
    assert info["flamenco"]["up"] is True and info["flamenco"]["version"] == "3.9.3"
    assert info["flamenco"]["workers"] == [{"name": "default-worker", "status": "awake"}]
    assert info["storage"]["renders_bytes"] == 2048 and info["storage"]["renders_files"] == 1
    assert info["storage"]["free_bytes"] > 0 and info["blender"] is None
    assert info["tunnel"]["worker"] == "default" and info["tunnel"]["links"] >= 1


SYSTEM_PYTHON = "/usr/bin/python3"


@pytest.mark.skipif(not os.path.exists(SYSTEM_PYTHON), reason="没有系统自带的 python3")
async def test_daemon_runs_on_system_python(tmp_path: Path) -> None:
    """daemon 只用标准库，要能在 blender worker 自带的旧版 Python 上直接运行。"""
    version = subprocess.run(
        [SYSTEM_PYTHON, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], capture_output=True, text=True
    ).stdout.strip()
    env = await Stack(tmp_path).start(daemon=False)
    script = tmp_path / "bw_daemon.py"
    shutil.copy(ROOT / "daemon" / "bw_daemon.py", script)  # 单个文件拷走就能用
    config = tmp_path / "daemon.env"
    config.write_text(
        f"BW_SERVER_URL={env.server.url}\nBW_TOKEN={TOKEN}\nBW_WORKER_NAME=System Python\n"
        f"BW_FLAMENCO_URL={env.first.upstream.url}\nBW_RENDERS_DIR={env.renders}\nBW_BLENDER_BIN=none\nBW_CONNS=2\n",
        encoding="utf-8",
    )
    (env.renders / "hello.txt").write_text("from system python", encoding="utf-8")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("BW_") and "proxy" not in k.lower()}
    process = subprocess.Popen(
        [SYSTEM_PYTHON, str(script), "run", "--env-file", str(config)],
        env=clean,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        await wait_until(
            lambda: env.hub.stats("system-python")["idle"] >= 2,
            timeout=20,
            message=f"Python {version} 上的 daemon 没有连上",
        )
        joined = env.registry.get("system-python")
        assert joined.name == "System Python" and joined.version == bw_daemon.VERSION
        assert joined.instance == (tmp_path / "daemon-id").read_text(encoding="utf-8").strip()
        assert (await env.http.get("/w/system-python/echo")).json()["name"] == "default"
        assert (await env.http.get("/_renders/hello.txt")).text == "from system python"
        body = os.urandom(3 * 1024 * 1024)
        assert (await env.http.post("/upload", content=body)).json()["size"] == len(body)
        health = (await env.http.get("/_worker/healthz")).json()
        assert health["daemon"] == "ok" and health["flamenco"] == "up"
    finally:
        process.send_signal(signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _ = process.communicate()
        await env.stop()
    text = output.decode("utf-8", "replace")
    assert process.returncode == 0, text
    assert "已连上 server" in text and "已停止" in text
    assert "Traceback" not in text, text
    print(f"daemon 在 Python {version} 上运行正常", file=sys.stderr)
