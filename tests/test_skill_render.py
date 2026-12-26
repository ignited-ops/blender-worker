"""给 agent 用的提交脚本（Skill 里的 render.py）。

脚本当成独立的程序来运行，对着一套真的启动起来的 server 和 daemon；Flamenco 和本机的 Blender 是假的。
"""

from __future__ import annotations

import asyncio
import gzip
import importlib.util
import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import ROOT, Stack, fake_blender, wait_until

SCRIPT = ROOT / "skill" / "blender-render" / "scripts" / "render.py"
SYSTEM_PYTHON = "/usr/bin/python3"

# Blender 5 的文件头：BLENDER + 头部长度 + 格式版本 + 保存它的 Blender 版本（0503 就是 5.3）
HEADER_5_3 = b"BLENDER17-01v0503"
HEADER_4_2 = b"BLENDER-v402"


@dataclass
class Run:
    code: int
    out: str
    err: str

    @property
    def data(self) -> dict[str, Any]:
        """--json 时标准输出里的那一段 JSON。标准输出里只能有它。"""
        return json.loads(self.out)

    @property
    def text(self) -> str:
        return self.out + self.err


def script_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """运行脚本时的环境：自己的 HOME 和临时目录；设了一个连不上的上网代理，脚本不应该用它。"""
    home = tmp_path / "home"
    temp = tmp_path / "tmp"
    home.mkdir(exist_ok=True)
    temp.mkdir(exist_ok=True)
    dead_proxy = "http://127.0.0.1:9"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "TMPDIR": str(temp),
        "USER": "tester",
        "LOGNAME": "tester",
        "BLENDER_BIN": "none",
        "BW_POLL_SECONDS": "0.1",
        "http_proxy": dead_proxy,
        "https_proxy": dead_proxy,
        "HTTP_PROXY": dead_proxy,
        "HTTPS_PROXY": dead_proxy,
        "all_proxy": dead_proxy,
    }
    env.update(extra)
    return env


async def render(
    *args: Any, env: dict[str, str], python: str = sys.executable, cwd: Path | None = None, script: Path = SCRIPT
) -> Run:
    process = await asyncio.create_subprocess_exec(
        python,
        str(script),
        *[str(arg) for arg in args],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        cwd=str(cwd) if cwd else None,
    )
    out, err = await asyncio.wait_for(process.communicate(), 120)
    return Run(process.returncode or 0, out.decode("utf-8"), err.decode("utf-8"))


def make_project(folder: Path, header: bytes = HEADER_5_3) -> Path:
    """一个像样的工程目录：.blend、贴图、说明，外加几样不该上传的东西。返回 .blend 的路径。"""
    (folder / "textures").mkdir(parents=True, exist_ok=True)
    blend = folder / "scene.blend"
    blend.write_bytes(header + b"REND" + os.urandom(4096))
    (folder / "textures" / "checker.png").write_bytes(b"\x89PNG" + os.urandom(2048))
    (folder / "说明.txt").write_text("镜头 12，第 3 版\n", encoding="utf-8")
    (folder / "scene.blend1").write_bytes(b"backup made by Blender")
    (folder / ".DS_Store").write_bytes(b"x")
    for hidden in (".git", "__pycache__"):
        (folder / hidden).mkdir(exist_ok=True)
        (folder / hidden / "junk").write_bytes(b"x")
    return blend


def local_blender(folder: Path, **report: Any) -> Path:
    """冒充装在本机的 Blender：不打开工程，只输出一份给定内容的检查报告，并记下每次被调用。"""
    folder.mkdir(parents=True, exist_ok=True)
    body = {
        "blender": "5.3.1",
        "file_version": "5.3",
        "errors": [],
        "warnings": [],
        "notes": ["渲染引擎 CYCLES"],
        "scene": {
            "scene": "Scene",
            "frame_start": 1,
            "frame_end": 3,
            "frame_step": 1,
            "fps": 24.0,
            "format": "PNG",
            "extension": ".png",
        },
    }
    body.update(report)
    (folder / "report.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    (folder / "blender.py").write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "here = Path(__file__).parent\n"
        "blend = sys.argv[sys.argv.index('-b') + 1]\n"
        "with open(here / 'calls.log', 'a', encoding='utf-8') as fh:\n"
        "    fh.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "report = json.loads((here / 'report.json').read_text(encoding='utf-8'))\n"
        "report.setdefault('file', blend)\n"
        "print('Blender 5.3.1 (假的)')\n"
        "print('PREFLIGHT_JSON ' + json.dumps(report, ensure_ascii=False))\n"
        "sys.exit(1 if report['errors'] else 0)\n",
        encoding="utf-8",
    )
    program = folder / "blender"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{folder / "blender.py"}" "$@"\n', encoding="utf-8")
    program.chmod(0o755)
    return program


def blender_calls(program: Path) -> int:
    log = program.parent / "calls.log"
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def writes(env: Stack, slug: str) -> list[tuple[str, str]]:
    """到达这台 blender worker 的 Flamenco 的、会改动东西的请求。"""
    return [(method, path) for method, path in env.workers[slug].flamenco.seen if method not in ("GET", "HEAD")]


async def board_knows_blender(env: Stack) -> None:
    """等看板拿到每台在线机器的 Blender 版本（daemon 启动后要过一会儿才查得出来）。"""

    async def ready() -> bool:
        board = (await env.http.get("/api/board/v1/board")).json()
        return all(view["blender_version"] for view in board["workers"] if view["online"])

    for _ in range(200):
        if await ready():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("看板一直没有拿到 Blender 版本")


# ---------------------------------------------------------------- 只有一台时


async def test_submit_with_one_worker_uploads_the_project_and_creates_the_job(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "片头 v3")
        result = await render(
            "submit", blend, "--frames", "1-3", "--json", "--server", env.server.url, env=script_env(tmp_path)
        )
        assert result.code == 0, result.text
        data = result.data
        flamenco = env.flamenco

        # 只有一台：直接用它，不问
        assert data["ok"] is True and data["worker"] == "default"
        assert "现在只有 default 能接任务" in result.err

        # 整个工程目录传上去了，隐藏文件、备份文件和 __pycache__ 没有传
        assert set(flamenco.uploads) == {"scene.blend", "textures/checker.png", "%E8%AF%B4%E6%98%8E.txt"}
        assert len(flamenco.uploads) == 3
        assert data["uploaded_bytes"] == sum(flamenco.stored.values())
        checkout = flamenco.checkouts[0]
        assert sorted(spec["path"] for spec in checkout["files"]) == ["scene.blend", "textures/checker.png", "说明.txt"]

        # 任务的内容
        job = flamenco.submitted[0]
        name = job["name"]
        assert name.startswith("scene-") and job["type"] == "simple-blender-render" and job["priority"] == 50
        assert job["metadata"] == {"user.name": "tester", "project": "片头 v3"}
        settings = job["settings"]
        assert settings["frames"] == "1-3" and settings["chunk_size"] == 1
        assert settings["blendfile"] == f"{{jobs}}/{name}-x1/scene.blend"
        assert settings["render_output_root"] == f"{env.renders}/tester"
        assert settings["render_output_path"] == f"{env.renders}/tester/{name}/{{timestamp}}/######"
        assert (settings["format"], settings["image_file_extension"], settings["fps"]) == ("PNG", ".png", 24)

        # 回给调用方的东西：任务编号、看板地址、结果地址
        job_id = next(iter(flamenco.jobs))
        assert data["job"] == f"default/{job_id}"
        assert data["frame_count"] == 3 and data["finished"] is False
        assert data["board_url"] == f"{env.server.url}/_relay/"
        assert data["results_url"] == f"{env.server.url}/w/default/_renders/tester/{name}/"
        assert data["flamenco_url"] == f"{env.server.url}/w/default/app/jobs/{job_id}"

        # 刚提交完，看板上马上就有它
        board = (await env.http.get("/api/board/v1/board")).json()
        assert [item["id"] for item in board["workers"][0]["jobs"]] == [job_id]
    finally:
        await env.stop()


async def test_plain_output_is_readable_and_the_same_run_works_on_the_system_python(tmp_path: Path) -> None:
    if not os.path.exists(SYSTEM_PYTHON):
        pytest.skip("这台机器没有系统自带的 python3")
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        env.flamenco.finish_after = 3
        result = await render(
            "submit",
            blend,
            "--frames",
            "1-3",
            "--name",
            "shot 010",
            "--member",
            "王 小明",
            "--wait",
            "--server",
            env.server.url,
            env=script_env(tmp_path),
            python=SYSTEM_PYTHON,
        )
        assert result.code == 0, result.text
        job_id = next(iter(env.flamenco.jobs))
        assert "已提交：shot_010" in result.out
        assert f"任务编号：default/{job_id}" in result.out
        assert "帧 1-3（共 3 帧）" in result.out
        assert "渲染中" in result.out and "已完成  100%（3/3）" in result.out
        assert "渲染完成。结果：" in result.out
        assert f"render.py fetch default/{job_id} <目录>" in result.out
        assert result.err == ""
        assert env.flamenco.submitted[0]["metadata"]["user.name"] == "王_小明"
    finally:
        await env.stop()


async def test_second_submit_only_uploads_what_changed(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        args = ("submit", blend, "--frames", "1", "--json", "--server", env.server.url)
        first = await render(*args, env=script_env(tmp_path))
        assert first.code == 0 and len(env.flamenco.uploads) == 3

        again = await render(*args, env=script_env(tmp_path))
        assert again.code == 0, again.text
        assert again.data["uploaded_bytes"] == 0 and len(env.flamenco.uploads) == 3

        texture = blend.parent / "textures" / "checker.png"
        texture.write_bytes(b"\x89PNG" + os.urandom(999))
        # 内容相同的两个文件只传一次
        shutil.copy(texture, blend.parent / "textures" / "copy.png")
        third = await render(*args, env=script_env(tmp_path))
        assert third.code == 0, third.text
        assert third.data["uploaded_bytes"] == texture.stat().st_size
        assert len(env.flamenco.uploads) == 4
        assert len(env.flamenco.checkouts[-1]["files"]) == 4
    finally:
        await env.stop()


async def test_exclude_and_project_dir_control_what_is_uploaded(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj" / "shots" / "010")
        (tmp_path / "proj" / "assets").mkdir()
        (tmp_path / "proj" / "assets" / "hdri.exr").write_bytes(os.urandom(500))
        (tmp_path / "proj" / "renders").mkdir()
        (tmp_path / "proj" / "renders" / "old.mov").write_bytes(os.urandom(500))
        (tmp_path / "proj" / "cache.abc").write_bytes(os.urandom(500))
        result = await render(
            "submit",
            blend,
            "--frames",
            "5,7,10-12",
            "--project-dir",
            tmp_path / "proj",
            "--exclude",
            "renders",
            "--exclude",
            "*.abc",
            "--json",
            "--server",
            env.server.url,
            env=script_env(tmp_path),
        )
        assert result.code == 0, result.text
        assert sorted(spec["path"] for spec in env.flamenco.checkouts[0]["files"]) == [
            "assets/hdri.exr",
            "shots/010/scene.blend",
            "shots/010/textures/checker.png",
            "shots/010/说明.txt",
        ]
        settings = env.flamenco.submitted[0]["settings"]
        assert settings["blendfile"].endswith("-x1/shots/010/scene.blend")
        assert settings["frames"] == "5,7,10-12" and result.data["frame_count"] == 5

        outside = await render(
            "submit",
            blend,
            "--frames",
            "1",
            "--project-dir",
            tmp_path / "proj" / "assets",
            "--server",
            env.server.url,
            env=script_env(tmp_path),
        )
        assert outside.code == 2 and "不在工程目录" in outside.err
    finally:
        await env.stop()


# ---------------------------------------------------------------- 有多台时：问用哪一台


async def test_several_workers_stop_and_ask_before_anything_is_uploaded(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start()
    try:
        env.workers["render-a"].flamenco.add_job("a1", "片头", "active", done=2, total=10)
        env.workers["render-a"].flamenco.add_job("a2", "shot_020", "queued")
        await env.workers["render-c"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-c"))
        blend = make_project(tmp_path / "proj")
        args = ("submit", blend, "--frames", "1-3", "--server", env.server.url)

        asked = await render(*args, "--json", env=script_env(tmp_path))
        assert asked.code == 3
        data = asked.data
        assert data["ok"] is False and data["need_choice"] is True
        # 只列出能接任务的；离线的那台不在里面
        assert [(w["name"], w["state"], w["running"], w["queued"]) for w in data["workers"]] == [
            ("render-a", "rendering", 1, 1),
            ("render-b", "idle", 0, 0),
        ]
        assert data["recommended"]["name"] == "render-b" and "任务最少" in data["recommended"]["reason"]
        assert [w["recommended"] for w in data["workers"]] == [False, True]
        # 还什么都没有传
        assert writes(env, "render-a") == [] and writes(env, "render-b") == []

        # 不要 JSON 时，这些话是给 agent 读的
        plain = await render(*args, env=script_env(tmp_path))
        assert plain.code == 3
        assert "有 2 台 blender worker 可以接这个任务，需要先选一台" in plain.err
        assert "render-a" in plain.err and "1 个在渲染，1 个在排队" in plain.err
        assert "← 推荐" in plain.err and "推荐 render-b" in plain.err
        assert "--worker <名字>" in plain.err and "--worker auto" in plain.err
        assert not plain.err.startswith("失败")

        # 用户选了忙的那台：照办
        chosen = await render(*args, "--worker", "render-a", "--json", env=script_env(tmp_path))
        assert chosen.code == 0, chosen.text
        assert chosen.data["worker"] == "render-a" and chosen.data["job"].startswith("render-a/")
        assert len(env.workers["render-a"].flamenco.submitted) == 1
        assert writes(env, "render-b") == []

        # 用户说都可以：用推荐的那台
        auto = await render(*args, "--worker", "auto", "--json", env=script_env(tmp_path))
        assert auto.code == 0, auto.text
        assert auto.data["worker"] == "render-b"
        assert "自动选了 render-b" in auto.err
        assert len(env.workers["render-b"].flamenco.submitted) == 1
    finally:
        await env.stop()


async def test_worker_can_be_named_in_the_server_address(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start()
    try:
        blend = make_project(tmp_path / "proj")
        result = await render(
            "submit",
            blend,
            "--frames",
            "1",
            "--json",
            "--server",
            f"{env.server.url}/w/render-b/",
            env=script_env(tmp_path),
        )
        assert result.code == 0, result.text
        assert result.data["worker"] == "render-b"
        # --worker 比地址里的名字优先
        result = await render(
            "submit",
            blend,
            "--frames",
            "1",
            "--worker",
            "render-a",
            "--json",
            "--server",
            f"{env.server.url}/w/render-b",
            env=script_env(tmp_path),
        )
        assert result.code == 0 and result.data["worker"] == "render-a"
    finally:
        await env.stop()


async def test_named_worker_that_cannot_take_jobs_is_reported_with_alternatives(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start()
    try:
        await env.workers["render-b"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-b"))
        env.workers["render-c"].flamenco.worker_status = "offline"
        blend = make_project(tmp_path / "proj")
        args = ("submit", blend, "--frames", "1", "--server", env.server.url)

        offline = await render(*args, "--worker", "render-b", env=script_env(tmp_path))
        assert offline.code == 1
        assert "render-b 现在不能接任务：离线。可以改用：render-a" in offline.err

        broken = await render(*args, "--worker", "render-c", env=script_env(tmp_path))
        assert broken.code == 1
        assert "render-c 现在不能接任务：这台上没有在线的 Flamenco Worker" in broken.err

        unknown = await render(*args, "--worker", "render-z", env=script_env(tmp_path))
        assert unknown.code == 1
        assert "没有叫 render-z 的 blender worker。现在有：render-a、render-b、render-c" in unknown.err

        # 只剩一台能用：不用问
        only = await render(*args, "--json", env=script_env(tmp_path))
        assert only.code == 0 and only.data["worker"] == "render-a"
        assert writes(env, "render-c") == []
    finally:
        await env.stop()


async def test_blender_version_decides_the_recommendation_and_blocks_an_older_worker(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("new", "old")).start(daemon=False)
    try:
        await env.start_daemon("new", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("old", blender=fake_blender(tmp_path / "bin", "4.2.3"))
        # 版本一致的那台更忙，仍然推荐它
        env.workers["new"].flamenco.add_job("n1", "别人的任务", "active", done=1, total=9)
        await board_knows_blender(env)
        blend = make_project(tmp_path / "proj", HEADER_5_3)
        args = ("submit", blend, "--frames", "1", "--server", env.server.url)

        asked = await render(*args, "--json", env=script_env(tmp_path))
        assert asked.code == 3
        fits = {w["name"]: (w["blender_version"], w["blender_fit"], w["running"]) for w in asked.data["workers"]}
        assert fits == {"new": ("5.3.1", "same", 1), "old": ("4.2.3", "older", 0)}
        assert asked.data["recommended"]["name"] == "new"
        assert "Blender 版本和工程文件一致" in asked.data["recommended"]["reason"]
        assert "Blender 4.2.3（比工程文件旧）" in asked.err

        auto = await render(*args, "--worker", "auto", "--json", env=script_env(tmp_path))
        assert auto.code == 0 and auto.data["worker"] == "new"

        refused = await render(*args, "--worker", "old", env=script_env(tmp_path))
        assert refused.code == 1
        assert "old 上的 Blender 是 4.2.3，比工程文件的 5.3 旧" in refused.err and "--force" in refused.err
        assert writes(env, "old") == []

        forced = await render(*args, "--worker", "old", "--force", "--json", env=script_env(tmp_path))
        assert forced.code == 0 and forced.data["worker"] == "old"

        # 工程是旧版本保存的：两台都能渲染，版本一致的那台优先，新的那台会提醒一句
        older = make_project(tmp_path / "proj42", HEADER_4_2)
        newer = await render(
            "submit", older, "--frames", "1", "--worker", "new", "--server", env.server.url, env=script_env(tmp_path)
        )
        assert newer.code == 0, newer.text
        assert "注意：new 上的 Blender 是 5.3.1，比工程文件的 4.2 新" in newer.out
        listing = await render(
            "workers", "--blend", older, "--json", "--server", env.server.url, env=script_env(tmp_path)
        )
        assert listing.data["blend_version"] == "4.2" and listing.data["recommended"]["name"] == "old"
    finally:
        await env.stop()


# ---------------------------------------------------------------- 提交前检查（本机有 Blender 时）


async def test_local_check_supplies_frames_and_format_and_is_not_repeated(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start()
    try:
        blend = make_project(tmp_path / "proj", b"\x28\xb5\x2f\xfd" + os.urandom(16))  # 压缩保存的，文件头读不出版本
        scene = {
            "frame_start": 10,
            "frame_end": 20,
            "frame_step": 5,
            "fps": 29.97,
            "format": "OPEN_EXR",
            "extension": ".exr",
        }
        program = local_blender(tmp_path / "local", scene=scene, warnings=["Cycles 的渲染设备是 CPU。"])
        blender_env = script_env(tmp_path, BLENDER_BIN=str(program), PATH="/usr/bin:/bin")
        args = ("submit", blend, "--server", env.server.url)

        asked = await render(*args, env=blender_env)
        assert asked.code == 3, asked.text
        assert "用本机的 Blender 5.3.1 检查了工程" in asked.out
        assert "! Cycles 的渲染设备是 CPU。" in asked.out
        assert blender_calls(program) == 1
        called = (program.parent / "calls.log").read_text(encoding="utf-8")
        assert f"-b {blend} --python {SCRIPT.parent / 'preflight.py'} -- --json --project-dir {blend.parent}" in called

        # 选好之后重新运行：刚检查过，不再等一遍
        chosen = await render(*args, "--worker", "render-b", "--json", env=blender_env)
        assert chosen.code == 0, chosen.text
        assert "工程刚刚检查过，没有再检查一遍" in chosen.err
        assert blender_calls(program) == 1
        settings = env.workers["render-b"].flamenco.submitted[0]["settings"]
        assert settings["frames"] == "10,15,20" and settings["fps"] == 29.97
        assert (settings["format"], settings["image_file_extension"]) == ("OPEN_EXR", ".exr")
        assert chosen.data["frame_count"] == 3

        # 工程目录里别的文件变了（换了贴图、删了缓存）也要重新检查：.blend 没变不代表工程没变
        (blend.parent / "textures" / "checker.png").unlink()
        again = await render(*args, "--worker", "render-b", "--json", env=blender_env)
        assert again.code == 0, again.text
        assert blender_calls(program) == 2 and "工程刚刚检查过" not in again.err

        # .blend 改过之后要重新检查；命令行给的帧范围和格式优先
        blend.write_bytes(b"\x28\xb5\x2f\xfd" + os.urandom(32))
        explicit = await render(
            *args,
            "--worker",
            "render-b",
            "--frames",
            "1-2",
            "--format",
            "PNG",
            "--fps",
            "25",
            "--json",
            env=blender_env,
        )
        assert explicit.code == 0, explicit.text
        assert blender_calls(program) == 3
        settings = env.workers["render-b"].flamenco.submitted[2]["settings"]
        assert (settings["frames"], settings["format"], settings["image_file_extension"]) == ("1-2", "PNG", ".png")
        assert settings["fps"] == 25
    finally:
        await env.stop()


async def test_local_check_reports_the_file_version_when_the_header_cannot_be_read(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("new", "old")).start(daemon=False)
    try:
        await env.start_daemon("new", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("old", blender=fake_blender(tmp_path / "bin", "4.2.3"))
        env.workers["new"].flamenco.add_job("n1", "别人的任务", "active", done=1, total=9)
        await board_knows_blender(env)
        blend = make_project(tmp_path / "proj", b"\x28\xb5\x2f\xfd" + os.urandom(16))
        program = local_blender(tmp_path / "local", file_version="5.3")
        blender_env = script_env(tmp_path, BLENDER_BIN=str(program), PATH="/usr/bin:/bin")

        auto = await render("submit", blend, "--worker", "auto", "--json", "--server", env.server.url, env=blender_env)
        assert auto.code == 0, auto.text
        assert auto.data["worker"] == "new" and auto.data["frames"] == "1-3"

        # 没有本机的 Blender 时读不出版本：照样能提交，但会提醒确认版本
        blind = await render(
            "submit",
            blend,
            "--worker",
            "old",
            "--frames",
            "1",
            "--server",
            env.server.url,
            env=script_env(tmp_path, PATH="/usr/bin:/bin"),
        )
        assert blind.code == 0, blind.text
        assert "读不出工程文件是哪个版本的 Blender 保存的。old 上是 Blender 4.2.3" in blind.out
    finally:
        await env.stop()


async def test_errors_from_the_local_check_stop_the_submission(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        problem = "找不到以下外部文件（渲染出来会是紫色或缺失）：\n      贴图“wood”：//textures/wood.png"
        program = local_blender(tmp_path / "local", errors=[problem])
        blender_env = script_env(tmp_path, BLENDER_BIN=str(program))
        args = ("submit", blend, "--json", "--server", env.server.url)

        stopped = await render(*args, env=blender_env)
        assert stopped.code == 1
        assert stopped.data["ok"] is False and stopped.data["errors"] == [problem]
        assert "工程有 1 个会导致渲染出错的问题" in stopped.data["error"]
        assert "✗ 找不到以下外部文件" in stopped.err and "贴图“wood”" in stopped.err
        assert writes(env, "default") == []

        # 有错误的检查结果不留着：改好之后必须重新检查
        again = await render(*args, env=blender_env)
        assert again.code == 1 and blender_calls(program) == 2

        forced = await render(*args, "--force", env=blender_env)
        assert forced.code == 0 and len(env.flamenco.submitted) == 1

        skipped = await render(*args, "--no-check", "--frames", "1", env=blender_env)
        assert skipped.code == 0 and blender_calls(program) == 3
    finally:
        await env.stop()


async def test_check_command_reports_without_uploading(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        program = local_blender(tmp_path / "local", notes=["渲染引擎 CYCLES，分辨率 1920×1080 @ 100%，帧范围 1-3"])
        ok = await render("check", blend, "--json", env=script_env(tmp_path, BLENDER_BIN=str(program)))
        assert ok.code == 0, ok.text
        data = ok.data
        assert data["ok"] is True and data["checked"] is True and data["frames"] == "1-3"
        assert data["blend_version"] == "5.3" and data["files"] == 3
        assert data["scene"]["format"] == "PNG"
        assert "结果：可以提交。" in ok.err and "帧范围 1-3，24 fps，输出格式 PNG" in ok.err

        bad_program = local_blender(tmp_path / "local-bad", errors=["场景没有设置活动摄像机。"])
        bad = await render("check", blend, env=script_env(tmp_path, BLENDER_BIN=str(bad_program)))
        assert bad.code == 1 and "✗ 场景没有设置活动摄像机。" in bad.out and "1 个错误，修复后再提交" in bad.out

        # 没有 Blender：说清楚没检查，并且提交时要自己给帧范围
        none = await render("check", blend, "--json", env=script_env(tmp_path))
        assert none.code == 0 and none.data["checked"] is False
        assert "本机没有找到 Blender" in none.err and "--frames" in none.err
        assert writes(env, "default") == []
    finally:
        await env.stop()


async def test_a_blender_that_cannot_open_the_file_is_reported(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        # 旧版本的 Blender 打不开新文件时，脚本照样运行，但当前文件是空的
        program = local_blender(tmp_path / "local", file="", blender="4.2.3")
        result = await render(
            "submit", blend, "--server", env.server.url, env=script_env(tmp_path, BLENDER_BIN=str(program))
        )
        assert result.code == 1
        assert "本机的 Blender（4.2.3）打不开这个工程文件" in result.err and "--no-check" in result.err

        crashed = tmp_path / "crashed"
        crashed.write_text("#!/bin/sh\necho 'Segmentation fault'\nexit 11\n", encoding="utf-8")
        crashed.chmod(0o755)
        result = await render(
            "submit", blend, "--server", env.server.url, env=script_env(tmp_path, BLENDER_BIN=str(crashed))
        )
        assert result.code == 1
        assert "本机的 Blender 没有完成检查" in result.err and "Segmentation fault" in result.err
        assert writes(env, "default") == []
    finally:
        await env.stop()


# ---------------------------------------------------------------- 该停下来确认的情况


async def test_frames_are_required_when_there_is_no_local_blender(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        result = await render("submit", blend, "--json", "--server", env.server.url, env=script_env(tmp_path))
        assert result.code == 2
        assert "不知道要渲染哪些帧" in result.data["error"] and "--frames 1-250" in result.data["error"]
        assert writes(env, "default") == []

        bad = await render("submit", blend, "--frames", "1..3", "--server", env.server.url, env=script_env(tmp_path))
        assert bad.code == 2 and "--frames 的写法不对" in bad.err
    finally:
        await env.stop()


async def test_a_folder_that_is_not_a_project_needs_confirmation(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        run_env = script_env(tmp_path)
        desktop = Path(run_env["HOME"]) / "Desktop"
        blend = make_project(desktop)
        (desktop / "家庭照片").mkdir()
        (desktop / "家庭照片" / "a.jpg").write_bytes(os.urandom(9000))
        args = ("submit", blend, "--frames", "1", "--json", "--server", env.server.url)

        stopped = await render(*args, env=run_env)
        assert stopped.code == 1
        data = stopped.data
        assert data["need_confirm"] is True and data["files"] == 4
        assert "不像是一个单独的工程目录" in data["error"] and "家庭照片/" in data["error"]
        assert "--yes" in data["error"] and "--exclude" in data["error"]
        assert writes(env, "default") == []

        confirmed = await render(*args, "--yes", "--exclude", "家庭照片", env=run_env)
        assert confirmed.code == 0, confirmed.text
        assert len(env.flamenco.checkouts[0]["files"]) == 3
    finally:
        await env.stop()


async def test_a_folder_with_too_many_files_needs_confirmation(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        cache = blend.parent / "cache"
        cache.mkdir()
        for index in range(2001):
            (cache / f"{index:05d}.vdb").write_bytes(b"v")
        result = await render("submit", blend, "--frames", "1", "--server", env.server.url, env=script_env(tmp_path))
        assert result.code == 1
        assert "里面有 2004 个文件" in result.err and "cache/" in result.err
        assert writes(env, "default") == []
    finally:
        await env.stop()


# ---------------------------------------------------------------- 等待、进度、取回


async def test_wait_reports_a_failed_job_with_the_task_log(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        env.flamenco.finish_after = 2
        env.flamenco.finish_status = "failed"
        result = await render(
            "submit", blend, "--frames", "1-4", "--wait", "--json", "--server", env.server.url, env=script_env(tmp_path)
        )
        assert result.code == 1
        data = result.data
        assert data["ok"] is False and data["status"] == "failed" and data["finished"] is True
        assert data["job"].startswith("default/")
        assert data["failed_tasks"][0]["name"] == "render-0"
        assert "Error: Cannot read file" in data["failed_tasks"][0]["log"]
        assert "任务没有成功：失败。" in result.err and "Error: Cannot read file" in result.err
    finally:
        await env.stop()


async def test_wait_gives_up_after_the_timeout_but_keeps_the_job(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        result = await render(
            "submit",
            blend,
            "--frames",
            "1",
            "--wait",
            "--timeout",
            "1",
            "--json",
            "--server",
            env.server.url,
            env=script_env(tmp_path),
        )
        assert result.code == 1
        data = result.data
        assert data["timeout"] is True and data["job"].startswith("default/")
        assert "任务还没有结束。它还在跑" in data["error"]
        assert len(env.flamenco.submitted) == 1
    finally:
        await env.stop()


async def test_status_shows_one_job_or_everything(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start()
    try:
        a, b = env.workers["render-a"], env.workers["render-b"]
        output = f"{a.renders}/alice/片头/{{timestamp}}/######"
        a.flamenco.add_job("0f3c9a1e-0001", "片头", "active", done=42, total=250, user="alice", output=output)
        a.flamenco.add_job("0f3c9a1e-0002", "shot_020", "queued", total=120, user="bob")
        b.flamenco.add_job("0f3c9a1e-0003", "logo", "completed", done=10, total=10, user="bob")
        b.flamenco.add_job("0f3c9a1e-0004", "broken", "failed", done=3, total=10)
        b.flamenco.tasks["0f3c9a1e-0004"][0]["status"] = "failed"
        run_env = script_env(tmp_path)

        one = await render("status", "render-a/0f3c9a1e-0001", "--json", "--server", env.server.url, env=run_env)
        assert one.code == 0, one.text
        data = one.data
        assert (data["status"], data["status_text"], data["finished"]) == ("active", "渲染中", False)
        assert (data["steps_completed"], data["steps_total"], data["progress"]) == (42, 250, 0.168)
        assert data["results_url"] == f"{env.server.url}/w/render-a/_renders/alice/%E7%89%87%E5%A4%B4/"
        assert "状态：渲染中  17%（42/250）" in one.err and "提交人 alice" in one.err

        # 地址里带了名字时，只给任务编号也行
        short = await render(
            "status", "0f3c9a1e-0002", "--json", "--server", f"{env.server.url}/w/render-a", env=run_env
        )
        assert short.code == 0 and short.data["status_text"] == "排队中"

        failed = await render("status", "render-b/0f3c9a1e-0004", "--server", env.server.url, env=run_env)
        assert failed.code == 0
        assert "状态：失败" in failed.out and "Error: Cannot read file" in failed.out

        everything = await render("status", "--json", "--server", env.server.url, env=run_env)
        assert everything.code == 0
        jobs = {item["job"]: item for item in everything.data["jobs"]}
        assert set(jobs) == {
            "render-a/0f3c9a1e-0001",
            "render-a/0f3c9a1e-0002",
            "render-b/0f3c9a1e-0003",
            "render-b/0f3c9a1e-0004",
        }
        assert jobs["render-b/0f3c9a1e-0003"]["finished"] is True and jobs["render-b/0f3c9a1e-0004"]["ok"] is False
        assert "最近结束：已完成  logo  100%（10/10）  render-b/0f3c9a1e-0003" in everything.err

        missing = await render("status", "render-a/no-such-job", "--json", "--server", env.server.url, env=run_env)
        assert missing.code == 1 and "render-a 上没有编号为 no-such-job 的任务" in missing.data["error"]
        nowhere = await render("status", "render-z/0f3c9a1e-0001", "--server", env.server.url, env=run_env)
        assert nowhere.code == 1 and "没有叫 render-z 的 blender worker" in nowhere.err
        vague = await render("status", "0f3c9a1e-0001", "--server", env.server.url, env=run_env)
        assert vague.code == 2 and "<blender worker 的名字>/<任务编号>" in vague.err
    finally:
        await env.stop()


async def test_fetch_brings_the_results_back(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = make_project(tmp_path / "proj")
        run_env = script_env(tmp_path)
        submitted = await render(
            "submit", blend, "--frames", "1-3", "--name", "片头", "--json", "--server", env.server.url, env=run_env
        )
        ref = submitted.data["job"]
        dest = tmp_path / "back"

        # 还没开始输出
        early = await render("fetch", ref, dest, "--server", env.server.url, env=run_env)
        assert early.code == 1 and "渲染结果目录还不存在" in early.err

        # blender worker 渲染出了文件
        out = env.renders / "tester" / "片头" / "2026-12-26_101500"
        out.mkdir(parents=True)
        frames = {f"{index:06d}.png": os.urandom(3000 + index) for index in (1, 2, 3)}
        for name, content in frames.items():
            (out / name).write_bytes(content)
        video = os.urandom(70_000)
        (out / "片头-1-3.mp4").write_bytes(video)

        partial = await render("fetch", ref, dest, "--json", "--server", env.server.url, env=run_env)
        assert partial.code == 0, partial.text
        data = partial.data
        assert (data["files"], data["downloaded"], data["skipped"]) == (4, 4, 0)
        assert data["dest"] == str(dest) and "任务还没有渲染完" in data["note"]
        got = dest / "2026-12-26_101500"
        assert {p.name: p.read_bytes() for p in got.glob("*.png")} == frames
        assert (got / "片头-1-3.mp4").read_bytes() == video
        assert data["videos"] == [str(got / "片头-1-3.mp4")]
        assert not list(dest.rglob("*.part"))

        # 再取一次：已经有的不重新下载，改过的那个重新下载
        (got / "000002.png").write_bytes(b"cut short")
        again = await render("fetch", ref, dest, "--json", "--server", env.server.url, env=run_env)
        assert (again.data["downloaded"], again.data["skipped"]) == (1, 3)
        assert (got / "000002.png").read_bytes() == frames["000002.png"]

        # 只要视频；用结果地址也可以；不给目录时放到 ./renders/<任务名>
        videos = await render(
            "fetch",
            submitted.data["results_url"],
            "--video-only",
            "--json",
            "--server",
            env.server.url,
            env=run_env,
            cwd=tmp_path,
        )
        assert videos.code == 0, videos.text
        assert videos.data["files"] == 1
        assert videos.data["dest"] == str((tmp_path / "renders" / "片头").resolve())
        assert (tmp_path / "renders" / "片头" / "2026-12-26_101500" / "片头-1-3.mp4").read_bytes() == video
    finally:
        await env.stop()


# ---------------------------------------------------------------- 连不上、没有机器、找不到地址


async def test_clear_messages_when_the_service_cannot_be_used(tmp_path: Path) -> None:
    blend = make_project(tmp_path / "proj")
    run_env = script_env(tmp_path)

    nobody = await render("submit", blend, "--frames", "1", "--server", "http://127.0.0.1:9", env=run_env)
    assert nobody.code == 1
    assert "连不上渲染服务 http://127.0.0.1:9" in nobody.err and "内网或 VPN" in nobody.err

    unset = await render("workers", env=run_env, script=_copied_skill(tmp_path) / "scripts" / "render.py")
    assert unset.code == 2 and "不知道渲染服务的地址" in unset.err and "BW_SERVER" in unset.err

    missing = await render(
        "submit", tmp_path / "nothing.blend", "--frames", "1", "--server", "http://127.0.0.1:9", env=run_env
    )
    assert missing.code == 2 and "找不到工程文件" in missing.err
    wrong = await render(
        "submit", blend.parent / "说明.txt", "--frames", "1", "--server", "http://127.0.0.1:9", env=run_env
    )
    assert wrong.code == 2 and "要给的是 .blend 工程文件" in wrong.err

    env = await Stack(tmp_path, allow="10.0.0.0/8").start()
    try:
        refused = await render("workers", "--server", env.server.url, env=run_env)
        assert refused.code == 1
        assert "渲染服务不放行这台机器" in refused.err and "BW_ALLOW" in refused.err
    finally:
        await env.stop()


async def test_no_worker_at_all_is_explained(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start(daemon=False)
    try:
        blend = make_project(tmp_path / "proj")
        run_env = script_env(tmp_path)
        result = await render("submit", blend, "--frames", "1", "--json", "--server", env.server.url, env=run_env)
        assert result.code == 1
        assert "现在没有可以接任务的 blender worker" in result.data["error"]
        assert "还没有 blender worker 连上渲染服务" in result.data["error"]
        assert f"{env.server.url}/_relay/" in result.data["error"]

        listing = await render("workers", "--json", "--server", env.server.url, env=run_env)
        assert listing.code == 0 and listing.data["workers"] == [] and listing.data["usable"] == 0
        assert "还没有 blender worker 连上来" in listing.err
    finally:
        await env.stop()


def _copied_skill(tmp_path: Path) -> Path:
    """Skill 装到别处之后的样子（里面没有 server.json）。"""
    target = tmp_path / "skills" / "blender-render"
    if not target.exists():
        shutil.copytree(ROOT / "skill" / "blender-render", target, ignore=shutil.ignore_patterns("server.json"))
    return target


async def test_server_address_comes_from_option_environment_or_the_skill_folder(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start()
    try:
        skill = _copied_skill(tmp_path)
        script = skill / "scripts" / "render.py"
        run_env = script_env(tmp_path)
        (skill / "server.json").write_text(json.dumps({"server": env.server.url + "/"}), encoding="utf-8")

        from_file = await render("workers", "--json", env=run_env, script=script)
        assert from_file.code == 0, from_file.text
        assert from_file.data["server"] == env.server.url and from_file.data["usable"] == 2
        assert from_file.data["need_choice"] is True

        # 环境变量比文件优先，--server 比环境变量优先
        from_env = await render("workers", env={**run_env, "BW_SERVER": "http://127.0.0.1:9"}, script=script)
        assert from_env.code == 1 and "连不上渲染服务 http://127.0.0.1:9" in from_env.err
        from_option = await render(
            "workers", "--server", env.server.url, env={**run_env, "BW_SERVER": "http://127.0.0.1:9"}, script=script
        )
        assert from_option.code == 0
        # 地址可以不写 http://
        bare = await render("workers", "--json", "--server", env.server.url.replace("http://", ""), env=run_env)
        assert bare.code == 0 and bare.data["server"] == env.server.url
    finally:
        await env.stop()


async def test_workers_command_lists_states_jobs_and_the_recommendation(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start(daemon=False)
    try:
        await env.start_daemon("render-a", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("render-b", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("render-c")
        await env.workers["render-c"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-c"))
        env.workers["render-a"].flamenco.add_job("a1", "片头", "active", done=5, total=10)
        await board_knows_blender(env)

        result = await render("workers", "--server", env.server.url, env=script_env(tmp_path))
        assert result.code == 0, result.text
        assert f"渲染服务 {env.server.url}：3 台 blender worker，2 台可以接任务。" in result.out
        lines = {line.split()[0]: line for line in result.out.splitlines() if line.startswith("  render-")}
        assert (
            "渲染中" in lines["render-a"]
            and "Blender 5.3.1 · Metal：Apple M2 Ultra · 1 个在渲染，0 个在排队" in lines["render-a"]
        )
        assert "空闲" in lines["render-b"] and "没有任务" in lines["render-b"] and "← 推荐" in lines["render-b"]
        assert "离线" in lines["render-c"] and "最后在线" in lines["render-c"]
        assert "      渲染中  片头  50%" in result.out
        assert "现在提交推荐 render-b" in result.out
    finally:
        await env.stop()


# ---------------------------------------------------------------- 从文件头读 Blender 版本


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("bw_render_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _zstd_frame(content: bytes) -> bytes:
    """最简单的 Zstandard 帧：内容原样放在一个块里（Blender 压缩保存的文件开头常常就是这样）。"""
    assert len(content) < 256
    block_header = (1 | (len(content) << 3)).to_bytes(3, "little")
    return b"\x28\xb5\x2f\xfd" + b"\x20" + bytes([len(content)]) + block_header + content


def test_blend_version_is_read_from_plain_and_compressed_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _load_script()
    cases = {
        "new.blend": (HEADER_5_3 + b"REND\x00\x00", "5.3"),
        "ten.blend": (b"BLENDER17-01v0510REND", "5.10"),
        "old.blend": (HEADER_4_2 + b"REND", "4.2"),
        "older.blend": (b"BLENDER_v293REND", "2.93"),
        "gzip.blend": (gzip.compress(b"BLENDER-v279RENDxxxxxxxx"), "2.79"),
        "zstd.blend": (_zstd_frame(HEADER_5_3 + b"REND" + b"\x00" * 40), "5.3"),
        "zstd-old.blend": (_zstd_frame(b"BLENDER-v405REND" + b"\x00" * 40), "4.5"),
        "garbage.blend": (os.urandom(200), ""),
        "empty.blend": (b"", ""),
        # 压缩后看不出文件头的：读不出来，交给本机的 Blender 去问
        "opaque.blend": (b"\x28\xb5\x2f\xfd" + bytes(range(60, 120)), ""),
    }
    for name, (content, _expected) in cases.items():
        (tmp_path / name).write_bytes(content)

    for name, (_content, expected) in cases.items():
        assert script.blend_version(str(tmp_path / name)) == expected, name
    assert script.blend_version(str(tmp_path / "missing.blend")) == ""

    # 这台机器上既没有能解 Zstandard 的 Python，也没有 zstd 命令时，仍然读得出常见的情况
    monkeypatch.setattr(script.shutil, "which", lambda _name: None)
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    assert script.blend_version(str(tmp_path / "zstd.blend")) == "5.3"
    assert script.blend_version(str(tmp_path / "zstd-old.blend")) == "4.5"
    assert script.blend_version(str(tmp_path / "opaque.blend")) == ""


def test_version_fit_matches_the_servers_rule() -> None:
    from app.board.service import version_fit as server_rule

    script = _load_script()
    for have, wanted in [
        ("5.3.1", "5.3"),
        ("5.3.1", "5.2"),
        ("4.2.3", "5.3"),
        ("", "5.3"),
        ("5.3.1", ""),
        ("5.10.0", "5.9"),
        ("5.9.0", "5.10"),
        ("garbage", "5.3"),
    ]:
        assert script.version_fit(have, wanted) == server_rule(have, wanted), (have, wanted)
    assert script.version_fit("5.10.0", "5.9") == "newer"


def test_small_helpers() -> None:
    script = _load_script()
    assert script.frames_from_scene({"frame_start": 1, "frame_end": 250, "frame_step": 1}) == "1-250"
    assert script.frames_from_scene({"frame_start": 7, "frame_end": 7}) == "7"
    assert script.frames_from_scene({"frame_start": 1, "frame_end": 10, "frame_step": 3}) == "1,4,7,10"
    assert script.count_frames("1-250") == 250 and script.count_frames("1,5,10-20") == 13
    assert script.safe_name("片头 v3 (final)!") == "片头_v3_final"
    assert script.safe_name("../../etc") == "etc" and script.safe_name("...") == "job"
    assert script.tidy_number(24.0) == 24 and script.tidy_number(23.976) == 23.976
    assert script.human_size(0) == "0 B" and script.human_size(1536) == "1.5 KB"
    assert script.split_ref("render-a/0f3c-01") == ("render-a", "0f3c-01")
    assert script.split_ref("0f3c-01", "render-b") == ("render-b", "0f3c-01")
