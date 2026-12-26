"""提交前检查，用这台机器上真的 Blender 来跑。没装 Blender 的机器上这些测试会跳过。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import ROOT, Stack
from tests.test_skill_render import _load_script, render, script_env

BLENDER = next(
    (
        path
        for path in (
            os.environ.get("BLENDER_BIN", ""),
            "/Applications/Blender.app/Contents/MacOS/Blender",
            shutil.which("blender") or "",
        )
        if path and os.access(path, os.X_OK)
    ),
    "",
)
pytestmark = pytest.mark.skipif(not BLENDER, reason="这台机器没有装 Blender")


def _blender_version() -> str:
    out = subprocess.run([BLENDER, "--version"], capture_output=True, text=True, timeout=120).stdout
    line = next(line for line in out.splitlines() if line.startswith("Blender "))
    major, minor = line.split()[1].split(".")[:2]
    return f"{major}.{minor}"


@pytest.fixture(scope="module")
def scene_template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """用 Blender 生成一个小工程（带一张外部贴图，3 帧）。整个文件只生成一次，各个测试各拿一份副本。"""
    folder = tmp_path_factory.mktemp("scene")
    done = subprocess.run(
        [
            BLENDER,
            "-b",
            "--factory-startup",
            "--python",
            str(ROOT / "smoke" / "make_scene.py"),
            "--",
            str(folder),
            "CPU",
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "SMOKE_SCENE" in done.stdout, done.stdout[-2000:] + done.stderr[-2000:]
    return folder, _blender_version()


@pytest.fixture
def project(scene_template: tuple[Path, str], tmp_path: Path) -> Path:
    target = tmp_path / "工程 01"
    shutil.copytree(scene_template[0], target)
    return target


def blender_env(tmp_path: Path) -> dict[str, str]:
    env = script_env(tmp_path, BLENDER_BIN=BLENDER)
    # Blender 自己要用到这些
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    return env


async def test_real_check_passes_a_sound_project(
    project: Path, scene_template: tuple[Path, str], tmp_path: Path
) -> None:
    version = scene_template[1]
    result = await render("check", project / "smoke.blend", "--json", env=blender_env(tmp_path))
    assert result.code == 0, result.text
    data = result.data
    assert data["ok"] is True and data["checked"] is True and data["errors"] == []
    assert data["blend_version"] == version
    assert data["frames"] == "1-3"
    scene = data["scene"]
    assert (scene["frame_start"], scene["frame_end"], scene["frame_step"]) == (1, 3, 1)
    assert (scene["format"], scene["extension"], scene["fps"], scene["engine"]) == ("PNG", ".png", 24.0, "CYCLES")
    # 备份文件（.blend1）不算在要上传的文件里
    assert data["files"] == 2
    assert any("渲染设备是 CPU" in warning for warning in data["warnings"])
    assert f"用本机的 Blender {version}" in result.err


async def test_real_check_finds_missing_and_outside_files(project: Path, tmp_path: Path) -> None:
    blend = project / "smoke.blend"
    textures = project / "textures"

    # 贴图放到了工程目录外面（目录里只留一个链接）：不会被上传，要拦下来
    elsewhere = tmp_path / "别处" / "textures"
    elsewhere.parent.mkdir()
    shutil.move(str(textures), str(elsewhere))
    textures.symlink_to(elsewhere, target_is_directory=True)
    outside = await render("check", blend, "--json", env=blender_env(tmp_path))
    assert outside.code == 1, outside.text
    (error,) = outside.data["errors"]
    assert "不在工程目录" in error and "不会被上传" in error and "checker.png" in error
    assert "打包资源" in error

    # 贴图不见了
    textures.unlink()
    missing = await render("check", blend, env=blender_env(tmp_path))
    assert missing.code == 1
    assert "✗ 找不到以下外部文件" in missing.out and "贴图“checker”" in missing.out
    assert "1 个错误，修复后再提交" in missing.out


async def test_real_check_feeds_the_submission(project: Path, scene_template: tuple[Path, str], tmp_path: Path) -> None:
    env = await Stack(tmp_path).start()
    try:
        blend = project / "smoke.blend"
        result = await render("submit", blend, "--json", "--server", env.server.url, env=blender_env(tmp_path))
        assert result.code == 0, result.text
        assert result.data["frames"] == "1-3" and result.data["frame_count"] == 3
        settings = env.flamenco.submitted[0]["settings"]
        assert (settings["frames"], settings["format"], settings["image_file_extension"], settings["fps"]) == (
            "1-3",
            "PNG",
            ".png",
            24,
        )
        assert sorted(spec["path"] for spec in env.flamenco.checkouts[0]["files"]) == [
            "smoke.blend",
            "textures/checker.png",
        ]
        assert env.flamenco.submitted[0]["metadata"]["project"] == "工程 01"

        # 有问题的工程不会被提交
        (project / "textures" / "checker.png").unlink()
        blocked = await render("submit", blend, "--json", "--server", env.server.url, env=blender_env(tmp_path))
        assert blocked.code == 1 and len(env.flamenco.submitted) == 1
        assert any("找不到以下外部文件" in error for error in blocked.data["errors"])
    finally:
        await env.stop()


def test_version_of_a_file_saved_by_this_blender(
    scene_template: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, version = scene_template
    script = _load_script()
    blend = str(folder / "smoke.blend")
    with open(blend, "rb") as fh:
        compressed = fh.read(4) == b"\x28\xb5\x2f\xfd"

    found = script.blend_version(blend)
    # 这台机器解得了压缩时一定读得出来；解不了时要么读对，要么承认读不出来，不能读错
    can_decompress = sys.version_info >= (3, 14) or bool(shutil.which("zstd")) or not compressed
    assert found == version if can_decompress else found in ("", version)

    monkeypatch.setattr(script.shutil, "which", lambda _name: None)
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    assert script.blend_version(blend) in ("", version)
