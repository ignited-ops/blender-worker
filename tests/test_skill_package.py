"""Skill 怎么到 agent 手里：server 提供下载包和一行安装命令，装好之后不用再配置。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path

from tests.conftest import ROOT, Stack
from tests.test_skill_render import _load_script, make_project, render, script_env

SKILL = ROOT / "skill" / "blender-render"


async def run_installer(script: str, env: dict[str, str]) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    out, _ = await asyncio.wait_for(process.communicate(), 60)
    return process.returncode or 0, out.decode("utf-8")


async def test_skill_archive_contains_the_skill_and_the_server_address(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        response = await env.http.get("/_dl/blender-render.zip")
        assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
        assert 'filename="blender-render.zip"' in response.headers["content-disposition"]
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        assert sorted(archive.namelist()) == [
            "blender-render/SKILL.md",
            "blender-render/scripts/preflight.py",
            "blender-render/scripts/render.py",
            "blender-render/server.json",
        ]
        assert archive.testzip() is None
        # 包里的文件就是仓库里的文件
        for name in ("SKILL.md", "scripts/render.py", "scripts/preflight.py"):
            assert archive.read(f"blender-render/{name}") == (SKILL / name).read_bytes()
        assert json.loads(archive.read("blender-render/server.json")) == {"server": env.server.url}
        mode = archive.getinfo("blender-render/scripts/render.py").external_attr >> 16
        assert mode & stat.S_IXUSR

        # 两个脚本也可以单独下载
        for name in ("render.py", "preflight.py"):
            single = await env.http.get(f"/_dl/{name}")
            assert single.status_code == 200 and single.content == (SKILL / "scripts" / name).read_bytes()
        # 包里没有口令
        assert env.settings.token.encode() not in response.content
        for name in archive.namelist():
            assert env.settings.token.encode() not in archive.read(name)
    finally:
        await env.stop()


async def test_archive_uses_the_public_address_when_one_is_configured(tmp_path: Path) -> None:
    env = await Stack(tmp_path, public_url="https://render.example.internal/").start(daemon=False)
    try:
        archive = zipfile.ZipFile(io.BytesIO((await env.http.get("/_dl/blender-render.zip")).content))
        assert json.loads(archive.read("blender-render/server.json")) == {"server": "https://render.example.internal"}
        installer = (await env.http.get("/_dl/install-skill.sh")).text
        assert "SERVER=https://render.example.internal\n" in installer
    finally:
        await env.stop()


async def test_downloads_are_reachable_from_outside_the_allowed_networks(tmp_path: Path) -> None:
    # blender worker 和 agent 所在的网段未必在放行名单里；这些文件都是公开的脚本
    env = await Stack(tmp_path, allow="10.0.0.0/8").start(daemon=False)
    try:
        for name in ("blender-render.zip", "install-skill.sh", "install.sh", "bw_daemon.py", "render.py"):
            assert (await env.http.get(f"/_dl/{name}")).status_code == 200, name
        assert (await env.http.get("/_dl/server.json")).status_code == 404
        assert (await env.http.get("/_dl/submit.py")).status_code == 404  # 已经换成 Skill 里的 render.py
        assert (await env.http.get("/_dl/..%2Fapp%2Fapp.py")).status_code in (403, 404)
    finally:
        await env.stop()


async def test_one_line_install_gives_a_working_skill(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a",)).start()
    try:
        installer = (await env.http.get("/_dl/install-skill.sh")).text
        run_env = script_env(tmp_path)
        home = Path(run_env["HOME"])

        # 不指定目录：装到 ~/.claude/skills
        code, out = await run_installer(installer, run_env)
        assert code == 0, out
        installed = home / ".claude" / "skills" / "blender-render"
        assert f"已安装到 {installed}" in out and f"渲染服务：{env.server.url}" in out
        assert sorted(p.relative_to(installed).as_posix() for p in installed.rglob("*") if p.is_file()) == [
            "SKILL.md",
            "scripts/preflight.py",
            "scripts/render.py",
            "server.json",
        ]
        script = installed / "scripts" / "render.py"
        assert os.access(script, os.X_OK)

        # 装好就能用，不用再告诉它 server 在哪里
        listing = await render("workers", "--json", env=run_env, script=script)
        assert listing.code == 0, listing.text
        assert listing.data["server"] == env.server.url
        assert [w["name"] for w in listing.data["workers"]] == ["render-a"]
        blend = make_project(tmp_path / "proj")
        submitted = await render("submit", blend, "--frames", "1-2", "--json", env=run_env, script=script)
        assert submitted.code == 0, submitted.text
        assert submitted.data["worker"] == "render-a" and len(env.first.flamenco.submitted) == 1

        # 再运行一次就是升级：改坏的文件恢复原样，旧版本留下的多余文件被清掉
        script.write_text("print('old version')\n", encoding="utf-8")
        (installed / "scripts" / "submit.py").write_text("# 旧版本留下的\n", encoding="utf-8")
        code, out = await run_installer(installer, run_env)
        assert code == 0, out
        assert script.read_bytes() == (SKILL / "scripts" / "render.py").read_bytes()
        assert not (installed / "scripts" / "submit.py").exists()

        # 别的 agent 用别的目录
        other = tmp_path / "other agent" / "skills"
        code, out = await run_installer(installer, {**run_env, "BW_SKILLS_DIR": str(other)})
        assert code == 0, out
        assert (other / "blender-render" / "SKILL.md").is_file()
        assert json.loads((other / "blender-render" / "server.json").read_text(encoding="utf-8")) == {
            "server": env.server.url
        }
    finally:
        await env.stop()


async def test_installer_fails_cleanly_when_the_server_is_unreachable(tmp_path: Path) -> None:
    env = await Stack(tmp_path).start(daemon=False)
    try:
        installer = (await env.http.get("/_dl/install-skill.sh")).text
    finally:
        await env.stop()
    run_env = script_env(tmp_path)
    existing = Path(run_env["HOME"]) / ".claude" / "skills" / "blender-render"
    existing.mkdir(parents=True)
    (existing / "SKILL.md").write_text("已经装好的版本\n", encoding="utf-8")

    code, out = await run_installer(installer, run_env)
    assert code == 1
    assert "下载失败" in out and "内网或 VPN" in out
    # 下载不到新版本时，原来装好的不动
    assert (existing / "SKILL.md").read_text(encoding="utf-8") == "已经装好的版本\n"


def test_skill_tells_the_agent_to_submit_instead_of_rendering_locally() -> None:
    """装了 Skill 的 agent 遇到渲染请求，应该把工程提交给渲染机，而不是在本机用 Blender 命令行渲染。"""
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    front, _, body = text.removeprefix("---\n").partition("\n---\n")
    description = dict(line.split(": ", 1) for line in front.splitlines())["description"]
    # agent 决定用不用这个 Skill 时只看得到 description，而且可能只看到开头的一段，所以这条规则要写在最前面
    assert "不要在本机" in description[:80]
    # 正文里写明不该用哪些办法，以及什么时候可以例外
    assert "不要在本机渲染" in body and "blender -b" in body and "bpy.ops.render" in body
    assert "用户明确要求在本机渲染" in body


def test_skill_instructions_match_what_the_script_accepts() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    front, _, body = text.removeprefix("---\n").partition("\n---\n")
    fields = dict(line.split(": ", 1) for line in front.splitlines())
    assert fields["name"] == "blender-render"
    assert "渲染" in fields["description"] and len(fields["description"]) < 400

    parser = _load_script().build_parser()
    subcommands = next(action for action in parser._actions if action.dest == "command").choices
    # 说明里出现的每个子命令和选项，脚本都认识
    used = set(re.findall(r"render\.py (\w+)", body))
    assert used == {"submit", "status", "fetch", "workers", "check"} and used <= set(subcommands)
    known = {option for sub in subcommands.values() for action in sub._actions for option in action.option_strings}
    mentioned = set(re.findall(r"(--[a-z][a-z-]+)", body))
    assert mentioned and mentioned <= known, mentioned - known
    # 退出码的含义写在说明里，和脚本一致
    script = _load_script()
    assert (script.EXIT_FAIL, script.EXIT_USAGE, script.EXIT_CHOOSE) == (1, 2, 3)
    for code in ("**0**", "**1**", "**2**", "**3**"):
        assert code in body
    # 约定的用词
    assert "Mac Studio" not in text and "MacBook" not in text
