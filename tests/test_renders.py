"""渲染结果的只读浏览和下载（由 blender worker 上的 daemon 提供，经隧道访问）。"""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from pathlib import Path

import pytest

from tests.conftest import Stack, wait_until


@pytest.fixture
def tree(stack: Stack) -> Path:
    root = stack.renders
    (root / "alice" / "shot 01").mkdir(parents=True)
    (root / "alice" / "shot 01" / "frame_0001.png").write_bytes(b"PNG" + bytes(range(256)) * 40)
    (root / "alice" / "shot 01" / "预览.mp4").write_bytes(b"video-bytes")
    (root / "alice" / "notes.txt").write_text("hello renders\n", encoding="utf-8")
    (root / "alice" / ".hidden").write_text("secret", encoding="utf-8")
    (root / ".DS_Store").write_bytes(b"junk")
    outside = stack.tmp_path / "outside.txt"
    outside.write_text("must not leak", encoding="utf-8")
    os.symlink(outside, root / "alice" / "leak.txt")
    os.symlink(stack.tmp_path, root / "alice" / "escape")
    os.symlink(root / "alice" / "notes.txt", root / "alice" / "inside-link.txt")
    return root


async def test_index_lists_visible_entries_only(stack: Stack, tree: Path) -> None:
    top = await stack.http.get("/_renders/")
    assert top.status_code == 200
    assert "alice/" in top.text and ".DS_Store" not in top.text

    page = await stack.http.get("/_renders/alice/")
    assert "shot 01/" in page.text and "notes.txt" in page.text and "inside-link.txt" in page.text
    assert ".hidden" not in page.text and "leak.txt" not in page.text and "escape" not in page.text
    assert "shot%2001/" in page.text  # 链接里的空格要转义
    assert "default" in page.text


async def test_directory_redirect_is_relative(stack: Stack, tree: Path) -> None:
    # 相对跳转：不管地址前面有没有 /w/<名字> 都不会跳错
    for base in ("", "/w/default"):
        response = await stack.http.get(f"{base}/_renders/alice", follow_redirects=False)
        assert response.status_code == 301
        assert response.headers["location"] == "alice/"
        followed = await stack.http.get(f"{base}/_renders/alice", follow_redirects=True)
        assert followed.status_code == 200 and "notes.txt" in followed.text
    bare = await stack.http.get("/_renders", follow_redirects=False)
    assert bare.status_code == 301 and bare.headers["location"] == "_renders/"


async def test_file_download_and_ranges(stack: Stack, tree: Path) -> None:
    data = (tree / "alice" / "shot 01" / "frame_0001.png").read_bytes()
    url = "/_renders/alice/shot%2001/frame_0001.png"

    full = await stack.http.get(url)
    assert full.status_code == 200
    assert full.content == data
    assert full.headers["content-type"] == "image/png"
    assert full.headers["accept-ranges"] == "bytes"
    assert "last-modified" in full.headers

    head = await stack.http.head(url)
    assert head.headers["content-length"] == str(len(data)) and head.content == b""

    middle = await stack.http.get(url, headers={"Range": "bytes=100-199"})
    assert middle.status_code == 206
    assert middle.content == data[100:200]
    assert middle.headers["content-range"] == f"bytes 100-199/{len(data)}"

    resume = await stack.http.get(url, headers={"Range": "bytes=5000-"})
    assert resume.status_code == 206 and resume.content == data[5000:]

    suffix = await stack.http.get(url, headers={"Range": "bytes=-10"})
    assert suffix.content == data[-10:]

    beyond = await stack.http.get(url, headers={"Range": f"bytes={len(data)}-"})
    assert beyond.status_code == 416
    assert beyond.headers["content-range"] == f"bytes */{len(data)}"

    named = await stack.http.get("/_renders/alice/shot%2001/%E9%A2%84%E8%A7%88.mp4?download")
    assert named.content == b"video-bytes"
    assert "filename*=UTF-8''%E9%A2%84%E8%A7%88.mp4" in named.headers["content-disposition"]

    assert (await stack.http.get("/_renders/alice/inside-link.txt")).text == "hello renders\n"


async def test_text_listing_for_scripts(stack: Stack, tree: Path) -> None:
    listing = await stack.http.get("/_renders/alice/?format=text")
    assert listing.status_code == 200
    lines = dict(reversed(line.split("\t", 1)) for line in listing.text.splitlines())
    assert set(lines) == {"inside-link.txt", "notes.txt", "shot 01/frame_0001.png", "shot 01/预览.mp4"}
    assert lines["notes.txt"] == "14"


async def test_zip_download(stack: Stack, tree: Path) -> None:
    response = await stack.http.get("/_renders/alice/?zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "alice.zip" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert names == {"inside-link.txt", "notes.txt", "shot 01/frame_0001.png", "shot 01/预览.mp4"}
        expected = hashlib.sha256((tree / "alice" / "shot 01" / "frame_0001.png").read_bytes()).hexdigest()
        assert hashlib.sha256(archive.read("shot 01/frame_0001.png")).hexdigest() == expected


async def test_nothing_outside_the_renders_directory_is_reachable(stack: Stack, tree: Path) -> None:
    for path in (
        "/_renders/alice/leak.txt",
        "/_renders/alice/escape/",
        "/_renders/alice/escape/outside.txt",
        "/_renders/alice/.hidden",
        "/_renders/.DS_Store",
        "/_renders/%2e%2e/outside.txt",
        "/_renders/alice/%2e%2e/%2e%2e/outside.txt",
        "/_renders/..%2foutside.txt",
        "/_renders/alice/..%5c..%5coutside.txt",
        "/_renders/missing.png",
    ):
        response = await stack.http.get(path)
        assert response.status_code == 404, path
        assert "must not leak" not in response.text


async def test_renders_are_read_only(stack: Stack, tree: Path) -> None:
    # 多试几轮，请求体有大有小：daemon 不等请求体读完就应答，这个应答不能因为时机不巧而丢掉
    for body in (b"x", b"y" * 200_000, b"z" * 2_000_000, b"x", b"x", b"x"):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            response = await stack.http.request(method, "/_renders/alice/notes.txt", content=body)
            assert response.status_code == 405, (method, len(body), response.text)
            assert response.headers["allow"] == "GET, HEAD"
    assert (tree / "alice" / "notes.txt").read_text(encoding="utf-8") == "hello renders\n"
    # 连接都还回去了，没有被这些请求弄坏
    await wait_until(lambda: stack.hub.stats("default")["idle"] == stack.hub.stats("default")["links"])
    assert (await stack.http.get("/_renders/alice/notes.txt")).text == "hello renders\n"


async def test_missing_renders_directory_is_a_plain_404(stack: Stack) -> None:
    stack.daemon.cfg.renders = str(stack.tmp_path / "does-not-exist")
    assert (await stack.http.get("/_renders/")).status_code == 404
