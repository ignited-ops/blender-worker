"""把给 AI agent 用的 Skill 打包成可以下载的样子。

Skill 本身在仓库的 skill/blender-render/ 目录里：一份说明（SKILL.md）加一个只用 Python 标准库的脚本。
下载时往包里多放一个 server.json，写上这台 server 的地址，装好之后不用再配置。
"""

from __future__ import annotations

import io
import json
import shlex
import zipfile
from pathlib import Path

SKILL_NAME = "blender-render"
SKILL_DIR = Path(__file__).resolve().parents[2] / "skill" / SKILL_NAME


def skill_files() -> list[tuple[str, Path]]:
    """包里有哪些文件：（包内路径，磁盘上的位置）。"""
    files = []
    for path in sorted(SKILL_DIR.rglob("*")):
        relative = path.relative_to(SKILL_DIR)
        if not path.is_file() or any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
            continue
        if relative.as_posix() == "server.json":
            continue
        files.append((f"{SKILL_NAME}/{relative.as_posix()}", path))
    return files


def skill_archive(server_url: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in skill_files():
            info = zipfile.ZipInfo.from_file(path, name)
            # 脚本要能直接执行
            info.external_attr = (0o755 if path.suffix == ".py" else 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
        config = json.dumps({"server": server_url}, ensure_ascii=False, indent=2) + "\n"
        archive.writestr(f"{SKILL_NAME}/server.json", config)
    return buffer.getvalue()


def skill_installer(server_url: str) -> str:
    """一段 shell 脚本：下载上面那个包，解压到 agent 的 Skill 目录。重复运行就是升级。"""
    return f"""#!/usr/bin/env bash
# 把 {SKILL_NAME} 这个 Skill 装到本机，装好后 AI agent 就能把 Blender 工程提交到渲染服务。
# 默认装到 ~/.claude/skills；别的 agent 用别的目录时，用 BW_SKILLS_DIR 指定。重复运行就是升级。
set -euo pipefail

SERVER={shlex.quote(server_url)}
DEST="${{BW_SKILLS_DIR:-$HOME/.claude/skills}}"

command -v python3 >/dev/null 2>&1 || {{ echo "需要 python3，但这台机器上没有找到。" >&2; exit 1; }}

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# 渲染服务是内网地址，不经过上网代理
if ! curl -fsSL --noproxy '*' "$SERVER/_dl/{SKILL_NAME}.zip" -o "$tmp/skill.zip"; then
  echo "从 $SERVER 下载失败。确认这台机器连着内网或 VPN。" >&2
  exit 1
fi
python3 -m zipfile -e "$tmp/skill.zip" "$tmp/out"
[ -f "$tmp/out/{SKILL_NAME}/SKILL.md" ] || {{ echo "下载到的内容不对，没有安装。" >&2; exit 1; }}

mkdir -p "$DEST"
rm -rf "$DEST/{SKILL_NAME}"
mv "$tmp/out/{SKILL_NAME}" "$DEST/{SKILL_NAME}"
chmod +x "$DEST/{SKILL_NAME}/scripts/render.py"

echo "已安装到 $DEST/{SKILL_NAME}"
echo "渲染服务：$SERVER"
echo "现在可以直接对 agent 说：把这个 Blender 工程渲染一下。它会把工程提交给渲染机，不在本机渲染。"
echo "也可以自己运行：python3 \"$DEST/{SKILL_NAME}/scripts/render.py\" workers"
"""
