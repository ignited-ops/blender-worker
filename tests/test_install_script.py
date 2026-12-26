"""blender worker 的安装脚本：在临时目录里跑一遍，只生成文件，不注册常驻服务。"""

from __future__ import annotations

import asyncio
import json
import os
import plistlib
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from daemon import bw_daemon
from tests.conftest import ROOT
from tests.conftest import TOKEN as JOIN_TOKEN
from tests.conftest import Stack, wait_until

INSTALL = ROOT / "deploy" / "blender-worker" / "install.sh"
UNINSTALL = ROOT / "deploy" / "blender-worker" / "uninstall.sh"
TOKEN = "install-test-token-0123456789"
NAME = "三楼 渲染机 <A&B>"

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="安装脚本只支持 macOS")


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


class Sandbox:
    """一台假的机器：假的家目录、Blender、FFmpeg 和 Flamenco 压缩包。"""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.bw_home = self.home / "blender-worker"
        self.storage = tmp_path / "storage"
        self.agents = tmp_path / "agents"
        self.logs = tmp_path / "logs"
        self.home.mkdir(parents=True)
        self.blender = _script(tmp_path / "Blender.app" / "Contents" / "MacOS" / "Blender", 'echo "Blender 5.3.1"\n')
        self.ffmpeg_dir = tmp_path / "ffbin"
        _script(self.ffmpeg_dir / "ffmpeg", 'echo "ffmpeg version 7.1 fake"\n')
        self.archive = tmp_path / "flamenco-3.9.3-macos-arm64.tar.gz"
        source = tmp_path / "pack" / "flamenco-3.9.3-macos-arm64"
        _script(source / "flamenco-manager", "echo manager\n")
        _script(source / "flamenco-worker", "echo worker\n")
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(source, arcname=source.name)

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "BW_NO_START": "1",
            "BW_AGENTS_DIR": str(self.agents),
            "BW_LOG_DIR": str(self.logs),
        }
        env.update(extra)
        return env

    def full_env(self, **extra: str) -> dict[str, str]:
        values = {
            "BW_SERVER_URL": "http://127.0.0.1:9/",
            "BW_TOKEN": TOKEN,
            "BW_WORKER_NAME": NAME,
            "BW_STORAGE_DIR": str(self.storage),
            "BW_BLENDER_BIN": str(self.blender),
            "BW_FFMPEG_DIR": str(self.ffmpeg_dir),
            "BW_FLAMENCO_ARCHIVE": str(self.archive),
            "BW_FLAMENCO_PORT": "18555",
        }
        values.update(extra)
        return self.env(**values)

    def run(
        self, env: dict[str, str], cwd: Path | None = None, script: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(script or INSTALL)],
            env=env,
            cwd=str(cwd or self.root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def plist(self, name: str) -> dict:
        with open(self.agents / f"com.ignited.blender-worker.{name}.plist", "rb") as fh:
            return plistlib.load(fh)


@pytest.fixture
def box(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def _read_manager_yaml(path: Path) -> dict[str, object]:
    """用系统自带的 Ruby 把 Flamenco 的配置按 YAML 读一遍，取出安装脚本填进去的几个值。"""
    ruby = shutil.which("ruby")
    if ruby is None:
        pytest.skip("这台机器没有可以用来读 YAML 的 ruby")
    code = (
        "d = YAML.load_file(ARGV[0]); "
        'puts JSON.generate({"manager_name" => d["manager_name"], "listen" => d["listen"], '
        '"shared_storage_path" => d["shared_storage_path"], "shaman" => d["shaman"]["enabled"], '
        '"blender" => d["variables"]["blender"]["values"][0]["value"]})'
    )
    done = subprocess.run([ruby, "-ryaml", "-rjson", "-e", code, str(path)], capture_output=True, text=True)
    assert done.returncode == 0, f"生成的 Flamenco 配置不是合法的 YAML：{done.stderr}"
    return json.loads(done.stdout)


def test_names_and_paths_with_special_characters_survive(box: Sandbox) -> None:
    """机器名和目录名里常有冒号、井号、引号：写进各个配置后读回来必须还是原样。"""
    name = 'A 组: "主力" #1 \\ 备用'
    storage = box.root / "共享 #1: 盘"
    done = box.run(box.full_env(BW_WORKER_NAME=name, BW_STORAGE_DIR=str(storage)))
    assert done.returncode == 0, done.stdout + done.stderr

    parsed = _read_manager_yaml(box.bw_home / "flamenco" / "flamenco-manager.yaml")
    assert parsed["manager_name"] == name
    assert parsed["shared_storage_path"] == str(storage)
    assert parsed["blender"] == str(box.blender)
    assert parsed["listen"] == "127.0.0.1:18555" and parsed["shaman"] is True

    values = bw_daemon.load_env_file(str(box.bw_home / "daemon.env"))
    assert values["BW_WORKER_NAME"] == name
    assert values["BW_RENDERS_DIR"] == str(storage / "renders") and (storage / "renders").is_dir()

    # 不带任何参数再装一次，读回来的还是同样的值
    again = box.run(box.env())
    assert again.returncode == 0, again.stdout + again.stderr
    assert bw_daemon.load_env_file(str(box.bw_home / "daemon.env"))["BW_WORKER_NAME"] == name


def test_install_writes_everything_a_blender_worker_needs(box: Sandbox) -> None:
    done = box.run(box.full_env())
    assert done.returncode == 0, done.stdout + done.stderr
    assert "BW_NO_START" in done.stdout
    assert TOKEN not in done.stdout + done.stderr, "安装过程不能把口令打印出来"

    # daemon 和它的配置
    assert (box.bw_home / "bw_daemon.py").read_bytes() == (ROOT / "daemon" / "bw_daemon.py").read_bytes()
    assert (box.bw_home / "doctor.sh").is_file() and (box.bw_home / "uninstall.sh").is_file()
    config = box.bw_home / "daemon.env"
    assert stat.S_IMODE(config.stat().st_mode) == 0o600, "配置里有口令，只能自己读"
    values = bw_daemon.load_env_file(str(config))
    assert values["BW_SERVER_URL"] == "http://127.0.0.1:9"
    assert values["BW_TOKEN"] == TOKEN and values["BW_WORKER_NAME"] == NAME
    assert values["BW_FLAMENCO_URL"] == "http://127.0.0.1:18555"
    assert values["BW_RENDERS_DIR"] == str(box.storage / "renders")
    assert values["BW_BLENDER_BIN"] == str(box.blender)
    assert values["BW_RETENTION_DAYS"] == "30"
    assert (box.storage / "renders").is_dir()

    # Flamenco 和它的配置
    flamenco = box.bw_home / "flamenco"
    assert os.access(flamenco / "flamenco-manager", os.X_OK) and os.access(flamenco / "flamenco-worker", os.X_OK)
    manager_yaml = (flamenco / "flamenco-manager.yaml").read_text(encoding="utf-8")
    assert "listen: 127.0.0.1:18555" in manager_yaml, "Flamenco 只能监听本机"
    assert f'shared_storage_path: "{box.storage}"' in manager_yaml and f'value: "{box.blender}"' in manager_yaml
    assert "enabled: true" in manager_yaml
    assert "manager_url: http://127.0.0.1:18555/" in (flamenco / "flamenco-worker.yaml").read_text(encoding="utf-8")

    # 常驻服务的配置
    for name in ("manager", "worker", "daemon", "keepawake"):
        plist = box.plist(name)
        assert plist["Label"] == f"com.ignited.blender-worker.{name}"
        assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
        assert plist["StandardOutPath"] == str(box.logs / f"{name}.log")
        assert plist["EnvironmentVariables"]["PATH"].startswith(str(box.ffmpeg_dir) + ":")
    assert box.plist("manager")["ProgramArguments"] == [str(flamenco / "flamenco-manager")]
    assert box.plist("manager")["WorkingDirectory"] == str(flamenco)
    assert box.plist("worker")["ProgramArguments"] == [str(flamenco / "flamenco-worker")]
    daemon = box.plist("daemon")["ProgramArguments"]
    assert daemon[1:] == [str(box.bw_home / "bw_daemon.py"), "run", "--env-file", str(config)]
    assert subprocess.run([daemon[0], daemon[1], "version"], capture_output=True, text=True).stdout.strip() == (
        bw_daemon.VERSION
    )
    assert box.plist("keepawake")["ProgramArguments"] == ["/usr/bin/caffeinate", "-s", "-i"]
    # 设置了 BW_NO_START 时不碰真正的 LaunchAgents 目录
    assert not (box.home / "Library" / "LaunchAgents").exists()


async def test_installed_daemon_joins_the_server_without_being_registered(box: Sandbox) -> None:
    """安装脚本写出来的常驻服务，原样拿来启动：不用在 server 上做任何登记，这台机器就出现在看板上。"""
    env = await Stack(box.root / "stack").start(daemon=False)
    process = None
    try:
        values = box.full_env(BW_SERVER_URL=env.server.url, BW_TOKEN=JOIN_TOKEN, BW_WORKER_NAME="Render 07")
        values["BW_FLAMENCO_URL"] = env.first.upstream.url
        done = await asyncio.to_thread(box.run, values)
        assert done.returncode == 0, done.stdout + done.stderr
        assert not (box.bw_home / "daemon-id").exists()

        service = box.plist("daemon")
        process = subprocess.Popen(  # noqa: ASYNC220
            service["ProgramArguments"],
            cwd=service["WorkingDirectory"],
            env={"HOME": str(box.home), **service["EnvironmentVariables"]},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        await wait_until(lambda: env.hub.online("render-07"), timeout=20, message="装好的 daemon 应该自己连上 server")
        joined = env.registry.get("render-07")
        assert joined.name == "Render 07" and joined.version == bw_daemon.VERSION
        # 机器编号存在配置旁边，重装、重启都不变
        assert (box.bw_home / "daemon-id").read_text(encoding="utf-8").strip() == joined.instance
        assert stat.S_IMODE((box.bw_home / "daemon-id").stat().st_mode) == 0o600

        board = (await env.http.get("/api/board/v1/board")).json()
        assert [(w["slug"], w["name"], w["online"]) for w in board["workers"]] == [("render-07", "Render 07", True)]
        assert (await env.http.get("/w/render-07/echo")).json()["name"] == "default"
    finally:
        output = ""
        if process is not None:
            process.send_signal(signal.SIGTERM)
            try:
                output = process.communicate(timeout=10)[0].decode("utf-8", "replace")
            except subprocess.TimeoutExpired:
                process.kill()
                output = process.communicate()[0].decode("utf-8", "replace")
        await env.stop()
    assert JOIN_TOKEN not in output, "daemon 的日志里不能有口令"
    assert f"{env.server.url}/w/render-07" in output, output


def test_rerun_without_arguments_keeps_the_same_setup(box: Sandbox) -> None:
    assert box.run(box.full_env()).returncode == 0
    manager_yaml = box.bw_home / "flamenco" / "flamenco-manager.yaml"
    manager_yaml.write_text(manager_yaml.read_text(encoding="utf-8") + "# 手动加的一行\n", encoding="utf-8")
    before = (box.bw_home / "daemon.env").read_text(encoding="utf-8")

    # 第二次什么参数都不带：从上次留下的配置里读
    again = box.run(box.env())
    assert again.returncode == 0, again.stdout + again.stderr
    assert "已经装过，跳过" in again.stdout
    assert (box.bw_home / "daemon.env").read_text(encoding="utf-8") == before
    assert "# 手动加的一行" in manager_yaml.read_text(encoding="utf-8"), "已有的 Flamenco 配置不能被覆盖"

    # 带上新的值就更新
    changed = box.run(box.env(BW_WORKER_NAME="换了名字", BW_RETENTION_DAYS="7"))
    assert changed.returncode == 0, changed.stdout + changed.stderr
    values = bw_daemon.load_env_file(str(box.bw_home / "daemon.env"))
    assert values["BW_WORKER_NAME"] == "换了名字" and values["BW_RETENTION_DAYS"] == "7"
    assert values["BW_TOKEN"] == TOKEN and values["BW_FLAMENCO_URL"] == "http://127.0.0.1:18555"


def test_installer_keeps_a_copy_of_itself_for_later_changes(box: Sandbox) -> None:
    """装完以后要改配置，不用再去下载安装脚本：安装目录里留着一份，改完 daemon.env 直接运行它。"""
    downloaded = box.root / "downloads" / "bw-install.sh"
    downloaded.parent.mkdir()
    shutil.copy(INSTALL, downloaded)  # 单独下载下来的脚本：旁边没有仓库，这里的 server 也连不上
    first = box.run(box.full_env(), script=downloaded)
    assert first.returncode != 0 and "bw_daemon.py" in first.stderr, "拿不到 daemon 时应该停下来说明原因"

    assert box.run(box.full_env()).returncode == 0
    kept = box.bw_home / "install.sh"
    assert kept.read_bytes() == INSTALL.read_bytes()

    config = box.bw_home / "daemon.env"
    text = config.read_text(encoding="utf-8")
    assert "BW_RETENTION_DAYS=30" in text
    config.write_text(text.replace("BW_RETENTION_DAYS=30", "BW_RETENTION_DAYS=7"), encoding="utf-8")
    again = box.run(box.env(), script=kept)
    assert again.returncode == 0, again.stdout + again.stderr
    values = bw_daemon.load_env_file(str(config))
    assert values["BW_RETENTION_DAYS"] == "7" and values["BW_TOKEN"] == TOKEN
    assert kept.read_bytes() == INSTALL.read_bytes(), "从 server 拿不到新的安装脚本时，原来的那份要留着"
    assert f"bash {kept}" in again.stdout, "结尾的提示里要告诉人以后怎么重新运行"


def test_config_can_come_from_a_file(box: Sandbox) -> None:
    folder = box.root / "downloads"
    folder.mkdir()
    (folder / "daemon.env").write_text(
        "# 注释\n"
        "BW_SERVER_URL=https://render.example.internal\n"
        f"BW_TOKEN={TOKEN}\n"
        f'BW_WORKER_NAME="{NAME}"\n'
        f"BW_STORAGE_DIR={box.storage}\n"
        f"BW_BLENDER_BIN={box.blender}\n"
        f"BW_FFMPEG_DIR={box.ffmpeg_dir}\n"
        f"BW_FLAMENCO_ARCHIVE={box.archive}\n"
        "BW_CA_FILE=/Users/Shared/company-ca.pem\n"
        "SOMETHING_ELSE=不是本脚本的配置，不能读进来\n",
        encoding="utf-8",
    )
    # 当前目录里的 daemon.env 会被读到；环境变量比文件优先
    done = box.run(box.env(BW_WORKER_NAME="命令行上的名字"), cwd=folder)
    assert done.returncode == 0, done.stdout + done.stderr
    values = bw_daemon.load_env_file(str(box.bw_home / "daemon.env"))
    assert values["BW_SERVER_URL"] == "https://render.example.internal"
    assert values["BW_WORKER_NAME"] == "命令行上的名字"
    assert values["BW_CA_FILE"] == "/Users/Shared/company-ca.pem"
    assert "SOMETHING_ELSE" not in values

    # 也可以用 BW_ENV_FILE 指定
    other = Sandbox(box.root / "other")
    explicit = other.run(other.env(BW_ENV_FILE=str(folder / "daemon.env"), BW_STORAGE_DIR=str(other.storage)))
    assert explicit.returncode == 0, explicit.stdout + explicit.stderr
    assert bw_daemon.load_env_file(str(other.bw_home / "daemon.env"))["BW_WORKER_NAME"] == NAME


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"BW_SERVER_URL": ""}, "BW_SERVER_URL"),
        ({"BW_SERVER_URL": "render.example.internal"}, "http://"),
        ({"BW_TOKEN": ""}, "BW_TOKEN"),
        ({"BW_TOKEN": "short"}, "16"),
        ({"BW_BLENDER_BIN": "/nonexistent/Blender"}, "找不到 Blender"),
        ({"BW_FLAMENCO_ARCHIVE": "/nonexistent/flamenco.tar.gz"}, "找不到 Flamenco 压缩包"),
        ({"BW_FLAMENCO_SHA256": "0" * 64}, "SHA-256"),
        ({"BW_PYTHON": "/bin/sh"}, "BW_PYTHON"),
    ],
)
def test_install_stops_with_a_clear_reason(box: Sandbox, change: dict[str, str], expected: str) -> None:
    done = box.run(box.full_env(**change))
    assert done.returncode != 0
    assert "错误" in done.stderr and expected in done.stderr, done.stderr
    assert not box.agents.exists(), "出错时不该留下常驻服务的配置"


def test_install_stops_without_ffmpeg(box: Sandbox) -> None:
    if any(os.path.exists(p) for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")):
        pytest.skip("这台机器的默认位置装了 FFmpeg，测不了缺 FFmpeg 的情况")
    empty = box.root / "empty"
    empty.mkdir()
    done = box.run(box.full_env(BW_FFMPEG_DIR=str(empty)))
    assert done.returncode != 0 and "找不到 FFmpeg" in done.stderr


def test_checksum_is_verified_when_given(box: Sandbox) -> None:
    digest = subprocess.run(["shasum", "-a", "256", str(box.archive)], capture_output=True, text=True).stdout.split()[0]
    done = box.run(box.full_env(BW_FLAMENCO_SHA256=digest))
    assert done.returncode == 0, done.stdout + done.stderr
    assert digest in done.stdout


@pytest.mark.skipif(not shutil.which("xattr"), reason="没有 xattr")
def test_quarantined_flamenco_needs_an_explicit_yes(box: Sandbox) -> None:
    """带着系统隔离标记的 Flamenco：没有人点头就不去掉标记。"""
    flamenco = box.bw_home / "flamenco"
    for name in ("flamenco-manager", "flamenco-worker"):
        _script(flamenco / name, "echo fake\n")
        subprocess.run(
            ["xattr", "-w", "com.apple.quarantine", "0081;00000000;Browser;", str(flamenco / name)], check=True
        )

    def quarantined() -> bool:
        probe = subprocess.run(
            ["xattr", "-p", "com.apple.quarantine", str(flamenco / "flamenco-manager")], capture_output=True
        )
        return probe.returncode == 0

    refused = box.run(box.full_env())
    assert refused.returncode != 0 and "BW_TRUST_FLAMENCO=1" in refused.stderr
    assert quarantined(), "没同意就不能动隔离标记"
    assert not box.agents.exists()

    agreed = box.run(box.full_env(BW_TRUST_FLAMENCO="1"))
    assert agreed.returncode == 0, agreed.stdout + agreed.stderr
    assert not quarantined()


def test_uninstall_only_touches_services(box: Sandbox) -> None:
    assert box.run(box.full_env()).returncode == 0
    env = box.env()
    done = subprocess.run(["/bin/bash", str(UNINSTALL)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("已移除 com.ignited.blender-worker.") == 4
    assert list(box.agents.iterdir()) == []
    # 程序、配置和渲染结果都还在
    assert (box.bw_home / "daemon.env").is_file() and (box.bw_home / "flamenco" / "flamenco-manager").is_file()
    assert (box.storage / "renders").is_dir()

    again = subprocess.run(["/bin/bash", str(UNINSTALL)], env=env, capture_output=True, text=True, timeout=60)
    assert again.returncode == 0 and "没有找到已注册的服务" in again.stdout
