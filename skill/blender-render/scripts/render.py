#!/usr/bin/env python3
"""把 Blender 工程交给渲染服务上的 blender worker 渲染，查进度，取回结果。

给 AI agent 和命令行用。只用 Python 标准库（3.8 及以上），不需要安装任何东西。

    render.py workers                     有哪些 blender worker、各自在做什么、现在提交推荐哪一台
    render.py check  <工程.blend>         提交前检查工程（本机装了 Blender 时），并报告帧范围
    render.py submit <工程.blend>         上传工程并提交渲染任务
    render.py status [<任务>]             不带任务：所有 blender worker 上的任务进度；带任务：这一个的进度
    render.py fetch  <任务> [目录]        把渲染结果取回本机

<任务> 是提交时给出的编号，形如 render-a/0f3c9a1e-...（blender worker 的名字 / Flamenco 的任务编号）。

渲染服务的地址按这个顺序找：--server、环境变量 BW_SERVER、Skill 目录里的 server.json。
每个命令都可以加 --json：标准输出只有一段 JSON，过程中的说明改写到标准错误。

退出码：0 成功；1 失败；2 用法不对；
        3 有多台 blender worker 可以接任务，需要先选一台（加 --worker <名字> 重新运行，或用 --worker auto）。
"""

import argparse
import fnmatch
import getpass
import glob
import gzip
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.3.0"

EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_CHOOSE = 3

# 这些状态的 blender worker 可以接新任务
USABLE_STATES = ("idle", "rendering", "waiting")
FINISHED_OK = ("completed",)
FINISHED_BAD = ("failed", "canceled")
STATUS_TEXT = {
    "under-construction": "准备中",
    "queued": "排队中",
    "requeueing": "重新排队",
    "active": "渲染中",
    "pause-requested": "正在暂停",
    "paused": "已暂停",
    "cancel-requested": "正在取消",
    "canceled": "已取消",
    "completed": "已完成",
    "failed": "失败",
}
FIT_TEXT = {"same": "和工程文件一致", "newer": "比工程文件新", "older": "比工程文件旧", "unknown": "版本未知"}
VIDEO_FORMATS = ("FFMPEG", "AVI_JPEG", "AVI_RAW")
VIDEO_SUFFIXES = (".mp4", ".mov", ".mkv", ".webm")
EXTENSIONS = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "JPEG2000": ".jp2",
    "OPEN_EXR": ".exr",
    "OPEN_EXR_MULTILAYER": ".exr",
    "TIFF": ".tif",
    "TARGA": ".tga",
    "TARGA_RAW": ".tga",
    "BMP": ".bmp",
    "HDR": ".hdr",
    "DPX": ".dpx",
    "CINEON": ".cin",
    "WEBP": ".webp",
}
BACKUP_RE = re.compile(r"\.blend\d+$")
FRAMES_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")

# 工程目录超过这个规模时先停下来确认：多半是 .blend 放在了桌面、下载目录这类地方
MAX_FILES = 2000
MAX_BYTES = 10 * 1024**3
BLOCK = 1 << 20


def _poll_seconds():
    # 等任务结束时隔多久查一次。平时不用改；自动化测试里调小
    try:
        return max(0.05, float(os.environ.get("BW_POLL_SECONDS", "5")))
    except ValueError:
        return 5.0


class Fail(Exception):
    """做不下去了。message 给人看；data 在 --json 时一并输出。"""

    def __init__(self, message, code=EXIT_FAIL, data=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.data = data or {}


class Out:
    json_mode = False


def say(text=""):
    """过程中的说明。要 JSON 时写到标准错误，标准输出只留最后那一段 JSON。"""
    print(text, file=sys.stderr if Out.json_mode else sys.stdout, flush=True)


def human_size(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%d %s" % (size, unit)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024
    return "%.1f GB" % size


# ---------------------------------------------------------------- 访问渲染服务


def _opener():
    # 渲染服务是内网地址，不经过上网代理
    handlers = [urllib.request.ProxyHandler({})]
    context = None
    if os.environ.get("BW_TLS_INSECURE") == "1":
        context = ssl._create_unverified_context()
    elif os.environ.get("BW_CA_FILE"):
        context = ssl.create_default_context(cafile=os.environ["BW_CA_FILE"])

    class Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(http.client.HTTPConnection, req, blocksize=BLOCK)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            extra = {"context": context} if context is not None else {}
            return self.do_open(http.client.HTTPSConnection, req, blocksize=BLOCK, **extra)

    return urllib.request.build_opener(*handlers, Http(), Https())


OPENER = None


def call(method, url, body=None, headers=None, timeout=60, raw=False):
    """发一个请求，返回（状态码，内容）。内容是 JSON 时已经解析，否则是文本；连不上时状态码是 0，内容是原因。

    raw=True 时不读内容，返回（状态码，响应对象），由调用方自己读（下载大文件用）。
    """
    global OPENER
    if OPENER is None:
        OPENER = _opener()
    data = None
    hdrs = {"User-Agent": "blender-render-skill/" + VERSION, "Accept": "application/json, */*"}
    hdrs.update(headers or {})
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif body is not None:
        data = body
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        resp = OPENER.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        resp = exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        return 0, str(getattr(exc, "reason", exc) or exc.__class__.__name__)
    code = resp.getcode()
    if raw and code == 200:
        return code, resp
    try:
        content = resp.read()
    except (OSError, http.client.HTTPException) as exc:
        return 0, str(exc)
    finally:
        resp.close()
    text = content.decode("utf-8", "replace")
    if "json" in (resp.headers.get("Content-Type") or "") and content:
        try:
            return code, json.loads(text)
        except ValueError:
            pass
    return code, text


def brief(data):
    """把出错时的内容压成一句话。"""
    if isinstance(data, dict):
        data = data.get("message") or data.get("error") or json.dumps(data, ensure_ascii=False)
    return " ".join(str(data).split())[:300]


def skill_dir():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resolve_server(args):
    """渲染服务的地址，以及地址里带的 blender worker 名字（没有带时是空串）。"""
    url = getattr(args, "server", "") or os.environ.get("BW_SERVER", "")
    if not url:
        try:
            with open(os.path.join(skill_dir(), "server.json"), "r", encoding="utf-8") as fh:
                url = str(json.load(fh).get("server") or "")
        except (OSError, ValueError, AttributeError):
            url = ""
    url = url.strip().rstrip("/")
    if not url:
        raise Fail(
            "不知道渲染服务的地址。用 --server <地址> 指定，或设置环境变量 BW_SERVER。"
            "地址向部署渲染服务的人要，形如 http://render.example.internal",
            EXIT_USAGE,
        )
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    worker = ""
    if "/w/" in url:
        url, _, rest = url.partition("/w/")
        worker = urllib.parse.unquote(rest.split("/")[0])
    return url.rstrip("/"), worker


def load_board(server, blender=""):
    url = server + "/api/board/v1/board"
    if blender:
        url += "?blender=" + urllib.parse.quote(blender)
    status, data = call("GET", url, timeout=40)
    if status == 0:
        raise Fail("连不上渲染服务 %s：%s。确认这台机器连着公司内网或 VPN，地址没有写错。" % (server, data))
    if status == 403:
        raise Fail("渲染服务不放行这台机器：%s。请部署渲染服务的人把你的网段加进 BW_ALLOW。" % brief(data))
    if status != 200 or not isinstance(data, dict) or "workers" not in data:
        raise Fail("渲染服务 %s 没有按预期回答（HTTP %s）：%s" % (server, status, brief(data)))
    return data


def worker_line(view, with_fit=False):
    """一台 blender worker 的一行说明。"""
    facts = []
    if view.get("blender_version"):
        fit = FIT_TEXT.get(view.get("fit") or "", "") if with_fit else ""
        facts.append("Blender %s%s" % (view["blender_version"], "（%s）" % fit if fit else ""))
    elif with_fit and view.get("fit") == "unknown":
        facts.append("Blender 版本未知")
    if view.get("render_device"):
        facts.append(view["render_device"])
    counts = view.get("counts")
    if counts:
        if counts["running"] or counts["queue"]:
            facts.append("%d 个在渲染，%d 个在排队" % (counts["running"], counts["queue"]))
        else:
            facts.append("没有任务")
    if view.get("message"):
        facts.append(view["message"])
    if not view.get("online") and view.get("last_seen"):
        facts.append("最后在线 %s" % view["last_seen"])
    mark = "  ← 推荐" if view.get("recommended") else ""
    return "  %-18s %-6s %s%s" % (
        view["slug"],
        view.get("state_text") or view.get("state") or "",
        " · ".join(facts),
        mark,
    )


def brief_worker(view):
    """--json 里一台 blender worker 的样子。"""
    counts = view.get("counts") or {}
    return {
        "name": view["slug"],
        "display_name": view.get("name") or view["slug"],
        "state": view.get("state"),
        "state_text": view.get("state_text"),
        "usable": view.get("state") in USABLE_STATES,
        "message": view.get("message") or "",
        "blender_version": view.get("blender_version") or "",
        "blender_fit": view.get("fit") or "",
        "render_device": view.get("render_device") or "",
        "running": counts.get("running"),
        "queued": counts.get("queue"),
        "recommended": bool(view.get("recommended")),
        "submit_url": (view.get("urls") or {}).get("submit", ""),
    }


def find_worker(board, wanted):
    wanted = wanted.strip()
    for view in board["workers"]:
        if view["slug"] == wanted:
            return view
    matches = [v for v in board["workers"] if (v.get("name") or "").lower() == wanted.lower()]
    if len(matches) == 1:
        return matches[0]
    names = "、".join(v["slug"] for v in board["workers"]) or "（一台也没有）"
    raise Fail("没有叫 %s 的 blender worker。现在有：%s" % (wanted, names))


def choose_worker(board, wanted):
    """决定用哪一台。wanted 是用户指定的名字、auto，或空串（没有指定）。"""
    usable = [v for v in board["workers"] if v.get("state") in USABLE_STATES]
    if wanted and wanted != "auto":
        view = find_worker(board, wanted)
        if view not in usable:
            why = view.get("message") or view.get("state_text") or "不可用"
            others = "、".join(v["slug"] for v in usable)
            raise Fail(
                "%s 现在不能接任务：%s。%s"
                % (view["slug"], why, "可以改用：" + others if others else "现在没有别的 blender worker 可用。")
            )
        return view, "按指定使用 %s。" % view["slug"]
    if not usable:
        lines = [worker_line(v) for v in board["workers"]]
        if board.get("settling") and not lines:
            hint = "渲染服务刚启动，各台 blender worker 正在重新连上来，过十几秒再试。"
        elif not lines:
            hint = "还没有 blender worker 连上渲染服务。请管渲染机的人在上面运行安装脚本：%s/_relay/" % board.get(
                "server_url", ""
            )
        else:
            hint = "请管渲染机的人看一下：%s/_relay/" % board.get("server_url", "")
        raise Fail("现在没有可以接任务的 blender worker。\n" + "\n".join(lines + [hint]))
    if len(usable) == 1:
        return usable[0], "现在只有 %s 能接任务，就用它。" % usable[0]["slug"]
    recommended = board.get("recommended") or {}
    if wanted == "auto":
        view = next((v for v in usable if v["slug"] == recommended.get("slug")), usable[0])
        return view, "自动选了 %s：%s。" % (view["slug"], recommended.get("reason") or "它最合适")
    lines = ["有 %d 台 blender worker 可以接这个任务，需要先选一台：" % len(usable)]
    lines += [worker_line(v, with_fit=True) for v in usable]
    if recommended:
        lines.append("推荐 %s：%s。" % (recommended.get("slug"), recommended.get("reason")))
    lines.append("请问用户用哪一台，然后加上 --worker <名字> 重新运行；用户说都可以时用 --worker auto。")
    raise Fail(
        "\n".join(lines),
        EXIT_CHOOSE,
        {
            "need_choice": True,
            "workers": [brief_worker(v) for v in usable],
            "recommended": (
                {"name": recommended.get("slug"), "reason": recommended.get("reason")} if recommended else None
            ),
        },
    )


# ---------------------------------------------------------------- 工程文件


HEADER_NEW = re.compile(rb"BLENDER(\d\d)-(\d\d)[vV](\d{4})")  # 5.0 起：BLENDER17-01v0503
HEADER_OLD = re.compile(rb"BLENDER[_-][vV](\d)(\d\d)")  # 4.x 及更早：BLENDER-v402


def _zstd_head(path, raw):
    """Zstandard 压缩的 .blend 开头的几十个字节。标准库 3.14 才能解，所以多试几种办法。"""
    try:
        from compression import zstd  # Python 3.14 及以上

        with zstd.open(path, "rb") as fh:
            return fh.read(64)
    except Exception:
        pass
    try:
        import zstandard  # 装了这个包的话

        with open(path, "rb") as fh:
            return zstandard.ZstdDecompressor().stream_reader(fh).read(64)
    except Exception:
        pass
    tool = shutil.which("zstd")
    if tool:
        try:
            proc = subprocess.Popen([tool, "-dc", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                return proc.stdout.read(64)
            finally:
                proc.kill()
                proc.wait()
        except OSError:
            pass
    # 都不行时碰碰运气：文件开头这一小段常常是原样存放的，能直接看到
    found = HEADER_NEW.search(raw) or HEADER_OLD.search(raw)
    return raw[found.start() :] if found else b""


def blend_version(path):
    """从 .blend 的文件头读出保存它的 Blender 版本，例如 "5.3"。读不出来时返回空串。

    Blender 5 默认把文件压缩保存，压缩过的文件头不一定读得出来；
    读不出来时由 preflight.py 借本机的 Blender 来回答。
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
        if head[:2] == b"\x1f\x8b":  # 2.9x 及更早的压缩保存
            with gzip.open(path, "rb") as fh:
                head = fh.read(64)
        elif head[:4] == b"\x28\xb5\x2f\xfd":  # 3.0 起的压缩保存
            head = _zstd_head(path, head)
    except (OSError, EOFError, ValueError):
        return ""
    new = HEADER_NEW.match(head)
    if new:
        digits = new.group(3)
        return "%d.%d" % (int(digits[:2]), int(digits[2:]))
    old = HEADER_OLD.match(head)
    if old:
        return "%d.%d" % (int(old.group(1)), int(old.group(2)))
    return ""


def version_fit(have, wanted):
    """blender worker 上的 Blender（have）和工程文件的版本（wanted）相比。和 server 上的算法一致。"""

    def pair(text):
        found = re.match(r"\s*(\d+)\.(\d+)", text or "")
        return (int(found.group(1)), int(found.group(2))) if found else None

    want, got = pair(wanted), pair(have)
    if want is None:
        return ""
    if got is None:
        return "unknown"
    if got == want:
        return "same"
    return "newer" if got > want else "older"


def find_blender(explicit=""):
    """本机的 Blender。找不到时返回空串。环境变量 BLENDER_BIN=none 表示这台机器不用 Blender 做检查。"""
    if explicit:
        if not (os.path.isfile(explicit) and os.access(explicit, os.X_OK)):
            raise Fail("--blender 指向的不是可以运行的程序：%s" % explicit, EXIT_USAGE)
        return explicit
    if os.environ.get("BLENDER_BIN", "").lower() == "none":
        return ""
    candidates = [os.environ.get("BLENDER_BIN", "")]
    if sys.platform == "darwin":
        candidates += [
            "/Applications/Blender.app/Contents/MacOS/Blender",
            os.path.expanduser("~/Applications/Blender.app/Contents/MacOS/Blender"),
        ]
    elif sys.platform == "win32":
        candidates += sorted(glob.glob(r"C:\Program Files\Blender Foundation\Blender*\blender.exe"), reverse=True)
    candidates.append(shutil.which("blender") or "")
    for item in candidates:
        if item and os.path.isfile(item) and os.access(item, os.X_OK):
            return item
    return ""


def _preflight_cache(blend, project_dir):
    key = hashlib.sha1((os.path.realpath(blend) + "\n" + os.path.realpath(project_dir)).encode("utf-8")).hexdigest()
    return os.path.join(tempfile.gettempdir(), "blender-render-preflight-%s.json" % key[:20])


def _project_stamp(project_dir, patterns):
    """工程目录现在的样子：每个文件的路径、大小和修改时间合成的一个指纹。任何一个文件变了它就变。"""
    digest = hashlib.sha1()
    for rel, full, size in scan(project_dir, patterns):
        try:
            changed = os.stat(full).st_mtime_ns
        except OSError:
            changed = 0
        digest.update(("%s\t%d\t%d\n" % (rel, size, changed)).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def run_preflight(blender, blend, project_dir, timeout=900, reuse=False, patterns=()):
    """用本机的 Blender 打开工程做检查。返回检查报告；检查脚本不在时返回 None。

    reuse=True 时，几分钟内检查过、没有错误、工程目录里的文件也都没再改动的，直接用上次的结果：
    选完 blender worker 重新运行 submit 时不用再等一遍。
    """
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "preflight.py")
    if not os.path.isfile(script):
        return None
    stamp = _project_stamp(project_dir, patterns)
    cache = _preflight_cache(blend, project_dir)
    if reuse:
        try:
            with open(cache, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            if (
                saved.get("stamp") == stamp
                and time.time() - saved.get("at", 0) < 600
                and not saved["report"].get("errors")
            ):
                saved["report"]["reused"] = True
                return saved["report"]
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    command = [blender, "-b", blend, "--python", script, "--", "--json", "--project-dir", project_dir]
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Fail(
            "本机的 Blender 打开这个工程超过了 %d 秒，检查没有做完。可以加 --no-check 跳过检查。" % timeout
        ) from None
    except OSError as exc:
        raise Fail("运行本机的 Blender 失败：%s" % exc) from None
    text = done.stdout.decode("utf-8", "replace")
    report = None
    for line in text.splitlines():
        if line.startswith("PREFLIGHT_JSON "):
            try:
                report = json.loads(line[len("PREFLIGHT_JSON ") :])
            except ValueError:
                pass
            break
    if not isinstance(report, dict):
        tail = "\n".join(text.strip().splitlines()[-8:])
        raise Fail("本机的 Blender 没有完成检查。可以加 --no-check 跳过检查。它最后输出的是：\n" + tail)
    opened = report.get("file") or ""
    if not opened or not os.path.exists(opened) or not os.path.samefile(opened, blend):
        raise Fail(
            "本机的 Blender（%s）打不开这个工程文件，它可能是更新版本的 Blender 保存的。"
            "可以加 --no-check 跳过检查，再用 --frames 指定帧范围。" % report.get("blender", "?")
        )
    try:
        handle = os.open(cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            json.dump({"stamp": stamp, "at": time.time(), "report": report}, fh, ensure_ascii=False)
    except OSError:
        pass
    return report


def excluded(rel, patterns):
    parts = rel.split("/")
    for pattern in patterns:
        if fnmatch.fnmatch(rel, pattern) or any(fnmatch.fnmatch(part, pattern) for part in parts):
            return True
    return False


def scan(project_dir, patterns=()):
    """工程目录里会被上传的文件：[(相对路径, 完整路径, 大小)]。隐藏文件和 Blender 的备份文件不传。"""
    files = []
    for root, dirs, names in os.walk(project_dir):
        rel_root = os.path.relpath(root, project_dir).replace(os.sep, "/")
        rel_root = "" if rel_root == "." else rel_root + "/"
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d != "__pycache__" and not excluded(rel_root + d, patterns)
        )
        for name in sorted(names):
            if name.startswith(".") or BACKUP_RE.search(name):
                continue
            full = os.path.join(root, name)
            rel = rel_root + name
            if excluded(rel, patterns) or not os.path.isfile(full):
                continue
            files.append((rel, full, os.path.getsize(full)))
    return files


def biggest_entries(files, limit=6):
    """工程目录下第一层的各项各占多少，从大到小。"""
    sizes = {}
    for rel, _full, size in files:
        top = rel.split("/")[0] + ("/" if "/" in rel else "")
        sizes[top] = sizes.get(top, 0) + size
    ranked = sorted(sizes.items(), key=lambda item: -item[1])[:limit]
    return ["    %-40s %s" % (name, human_size(size)) for name, size in ranked]


def check_upload_size(project_dir, files, assume_yes):
    total = sum(size for _rel, _full, size in files)
    home = os.path.realpath(os.path.expanduser("~"))
    here = os.path.realpath(project_dir)
    shared = [home] + [os.path.join(home, name) for name in ("Desktop", "Downloads", "Documents")]
    reasons = []
    if here in [os.path.realpath(p) for p in shared] or here == os.path.realpath(os.sep):
        reasons.append("%s 不像是一个单独的工程目录" % project_dir)
    if len(files) > MAX_FILES:
        reasons.append("里面有 %d 个文件" % len(files))
    if total > MAX_BYTES:
        reasons.append("一共 %s" % human_size(total))
    if reasons and not assume_yes:
        raise Fail(
            "没有上传：%s。整个工程目录都会传到 blender worker 上，最大的几项是：\n%s\n"
            "先和用户确认。确实要传就加 --yes；否则把 .blend 和它用到的文件放进单独的目录，"
            "或者用 --project-dir 指定目录、用 --exclude 排除不需要的部分。"
            % ("，".join(reasons), "\n".join(biggest_entries(files))),
            data={"need_confirm": True, "files": len(files), "bytes": total},
        )
    return total


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(BLOCK), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Upload:
    """上传时读文件用：隔几秒报告一次进度。"""

    def __init__(self, fh, size, label):
        self.fh = fh
        self.size = size
        self.label = label
        self.sent = 0
        self.told = time.time()

    def read(self, amount=-1):
        data = self.fh.read(amount)
        self.sent += len(data)
        if time.time() - self.told >= 5 and self.size:
            self.told = time.time()
            say("    %s  %d%%" % (self.label, self.sent * 100 // self.size))
        return data


def safe_name(text):
    return re.sub(r"[^\w.-]+", "_", text, flags=re.UNICODE).strip("._") or "job"


def tidy_number(value):
    """24.0 → 24；23.976 保持原样。"""
    number = float(value)
    return int(number) if number.is_integer() else number


def frames_from_scene(scene):
    start, end = int(scene.get("frame_start", 1)), int(scene.get("frame_end", 1))
    step = int(scene.get("frame_step", 1) or 1)
    if step > 1:
        return ",".join(str(frame) for frame in range(start, end + 1, step))
    return "%d-%d" % (start, end) if end > start else str(start)


def count_frames(frames):
    total = 0
    for piece in frames.split(","):
        first, _, last = piece.partition("-")
        total += max(0, int(last or first) - int(first)) + 1
    return total


# ---------------------------------------------------------------- 任务


def split_ref(ref, default_worker=""):
    """<blender worker 的名字>/<任务编号> → 两段。"""
    ref = ref.strip().strip("/")
    slug, _, job_id = ref.rpartition("/")
    slug = slug or default_worker
    if not slug or not JOB_ID_RE.match(job_id):
        raise Fail("任务编号要写成 <blender worker 的名字>/<任务编号>，就是提交时给出的那一串：%s" % ref, EXIT_USAGE)
    return slug, job_id


def load_job(server, slug, job_id):
    url = "%s/api/board/v1/workers/%s/jobs/%s" % (server, urllib.parse.quote(slug, safe=""), job_id)
    status, data = call("GET", url, timeout=40)
    if status == 200 and isinstance(data, dict) and "job" in data:
        return data["job"]
    if status == 0:
        raise Fail("连不上渲染服务 %s：%s" % (server, data))
    raise Fail("查不到任务 %s/%s（HTTP %s）：%s" % (slug, job_id, status, brief(data)), data={"http_status": status})


def failed_task_logs(server, slug, job_id, limit=2, lines=15):
    """失败的子任务和它们日志的最后几行，帮助判断原因。查不到就返回空。"""
    base = "%s/w/%s/api/v3" % (server, urllib.parse.quote(slug, safe=""))
    status, data = call("GET", "%s/jobs/%s/tasks" % (base, job_id), timeout=30)
    if status != 200 or not isinstance(data, dict):
        return []
    found = []
    for task in data.get("tasks") or []:
        if task.get("status") != "failed" or len(found) >= limit:
            continue
        status, log = call("GET", "%s/tasks/%s/logtail" % (base, task.get("id")), timeout=30)
        tail = "\n".join(str(log).strip().splitlines()[-lines:]) if status == 200 else ""
        found.append({"name": task.get("name") or "", "log": tail})
    return found


def describe_job(slug, job):
    status = job.get("status") or ""
    done, total = job.get("steps_completed") or 0, job.get("steps_total") or 0
    percent = int(round(float(job.get("progress") or 0) * 100))
    lines = ["%s（%s/%s）" % (job.get("name") or "任务", slug, job.get("id"))]
    progress = "%d%%" % percent + ("（%d/%d）" % (done, total) if total else "")
    lines.append("  状态：%s  %s" % (STATUS_TEXT.get(status, status), progress))
    if job.get("activity"):
        lines.append("  活动：%s" % job["activity"])
    facts = [
        text
        for text in (
            "提交人 %s" % job["submitter"] if job.get("submitter") else "",
            "帧 %s" % job["frames"] if job.get("frames") else "",
        )
        if text
    ]
    if facts:
        lines.append("  " + "，".join(facts))
    if job.get("results_url"):
        lines.append("  结果：%s" % job["results_url"])
    lines.append("  Flamenco 界面：%s" % job.get("flamenco_url", ""))
    return lines


def job_result(slug, job, extra=None):
    status = job.get("status") or ""
    result = {
        "ok": status not in FINISHED_BAD,
        "job": "%s/%s" % (slug, job.get("id")),
        "worker": slug,
        "name": job.get("name"),
        "status": status,
        "status_text": STATUS_TEXT.get(status, status),
        "finished": status in FINISHED_OK + FINISHED_BAD,
        "progress": job.get("progress"),
        "steps_completed": job.get("steps_completed"),
        "steps_total": job.get("steps_total"),
        "results_url": job.get("results_url") or "",
        "flamenco_url": job.get("flamenco_url") or "",
    }
    result.update(extra or {})
    return result


def wait_for_job(server, slug, job_id, timeout):
    """等任务结束，进度有变化时说一声。返回最后看到的任务。"""
    deadline = time.time() + timeout
    last = None
    trouble = ""
    job = None
    while True:
        try:
            job = load_job(server, slug, job_id)
            trouble = ""
        except Fail as exc:
            if exc.data.get("http_status") == 404:
                raise
            if exc.message != trouble:  # 中途连不上不算失败，接着等
                trouble = exc.message
                say("  暂时查不到进度，继续等：%s" % exc.message)
        if job is not None and not trouble:
            now = (job.get("status"), job.get("steps_completed"))
            if now != last:
                last = now
                done, total = job.get("steps_completed") or 0, job.get("steps_total") or 0
                say(
                    "  %s  %d%%%s"
                    % (
                        STATUS_TEXT.get(now[0], now[0]),
                        round(float(job.get("progress") or 0) * 100),
                        "（%d/%d）" % (done, total) if total else "",
                    )
                )
            if job.get("status") in FINISHED_OK + FINISHED_BAD:
                return job
        if time.time() >= deadline:
            raise Fail("等了 %d 秒任务还没有结束。它还在跑，稍后用 status 接着看。" % timeout, data={"timeout": True})
        time.sleep(_poll_seconds())


def report_finished(server, slug, job, result):
    """任务结束后的说明；失败时附上失败子任务的日志。返回退出码。"""
    status = job.get("status")
    if status in FINISHED_OK:
        say("渲染完成。结果：%s" % (job.get("results_url") or "（输出不在渲染结果目录里）"))
        say("取回本机：render.py fetch %s/%s <目录>" % (slug, job.get("id")))
        return 0
    say("任务没有成功：%s。" % STATUS_TEXT.get(status, status))
    logs = failed_task_logs(server, slug, job.get("id")) if status == "failed" else []
    for item in logs:
        say("  失败的子任务 %s，日志最后几行：" % item["name"])
        for line in item["log"].splitlines():
            say("    " + line)
    result["failed_tasks"] = logs
    say("完整的日志在 Flamenco 界面里：%s" % job.get("flamenco_url", ""))
    return EXIT_FAIL


# ---------------------------------------------------------------- 各个命令


def cmd_workers(args):
    server, _ = resolve_server(args)
    version = blend_version(args.blend) if args.blend else ""
    board = load_board(server, version)
    workers = board["workers"]
    usable = [v for v in workers if v.get("state") in USABLE_STATES]
    say("渲染服务 %s：%d 台 blender worker，%d 台可以接任务。" % (server, len(workers), len(usable)))
    if version:
        say("工程文件是 Blender %s 保存的。" % version)
    for view in workers:
        say(worker_line(view, with_fit=bool(version)))
        for job in view.get("jobs") or []:
            say(
                "      %s  %s  %d%%"
                % (STATUS_TEXT.get(job["status"], job["status"]), job["name"], round(job["progress"] * 100))
            )
    recommended = board.get("recommended")
    if recommended and len(usable) > 1:
        say("现在提交推荐 %s：%s。" % (recommended["slug"], recommended["reason"]))
    for problem in board.get("problems") or []:
        say("注意：%s" % problem)
    if not workers:
        say("还没有 blender worker 连上来。在渲染用的机器上运行安装脚本即可加入：%s/_relay/" % server)
    return 0, {
        "ok": True,
        "server": server,
        "board_url": server + "/_relay/",
        "blend_version": version,
        "workers": [brief_worker(v) for v in workers],
        "usable": len(usable),
        "need_choice": len(usable) > 1,
        "recommended": {"name": recommended["slug"], "reason": recommended["reason"]} if recommended else None,
    }


def locate_blend(args):
    blend = os.path.abspath(os.path.expanduser(args.blend))
    if not os.path.isfile(blend):
        raise Fail("找不到工程文件：%s" % blend, EXIT_USAGE)
    if not blend.lower().endswith(".blend"):
        raise Fail("要给的是 .blend 工程文件：%s" % blend, EXIT_USAGE)
    project_dir = os.path.abspath(os.path.expanduser(args.project_dir)) if args.project_dir else os.path.dirname(blend)
    if not os.path.isdir(project_dir):
        raise Fail("找不到工程目录：%s" % project_dir, EXIT_USAGE)
    rel = os.path.relpath(os.path.realpath(blend), os.path.realpath(project_dir)).replace(os.sep, "/")
    if rel.startswith("../") or rel == "..":
        raise Fail("工程文件 %s 不在工程目录 %s 里。" % (blend, project_dir), EXIT_USAGE)
    return blend, project_dir, rel


def print_report(report):
    for title, key, mark in (
        ("错误（必须修复）", "errors", "✗"),
        ("警告（建议修复）", "warnings", "!"),
        ("信息", "notes", "·"),
    ):
        items = report.get(key) or []
        if items:
            say("  " + title)
            for item in items:
                say("    %s %s" % (mark, item))


def cmd_check(args):
    blend, project_dir, _rel = locate_blend(args)
    version = blend_version(blend)
    files = scan(project_dir, args.exclude)
    total = sum(size for _r, _f, size in files)
    say("工程文件：%s" % blend)
    if version:
        say("保存它的 Blender 版本：%s" % version)
    say("工程目录：%s（%d 个文件，%s，提交时整个目录都会上传）" % (project_dir, len(files), human_size(total)))
    result = {
        "ok": True,
        "blend": blend,
        "blend_version": version,
        "project_dir": project_dir,
        "files": len(files),
        "bytes": total,
        "checked": False,
        "errors": [],
        "warnings": [],
        "notes": [],
        "scene": {},
    }
    blender = find_blender(args.blender)
    if not blender:
        say("本机没有找到 Blender，没有检查工程内容，也读不到帧范围：提交时要用 --frames 指定。")
        say("（Blender 装在别处时用 --blender 或环境变量 BLENDER_BIN 指出来。）")
        return 0, result
    report = run_preflight(blender, blend, project_dir)
    if report is None:
        say("检查脚本 preflight.py 不在 render.py 旁边，没有检查工程内容。")
        return 0, result
    if not version and report.get("file_version"):
        version = result["blend_version"] = report["file_version"]
        say("保存它的 Blender 版本（本机的 Blender 读出来的）：%s" % version)
    say("用本机的 Blender %s 检查过了：" % report.get("blender", "?"))
    print_report(report)
    scene = report.get("scene") or {}
    if scene:
        say(
            "帧范围 %s，%s fps，输出格式 %s。"
            % (frames_from_scene(scene), tidy_number(scene.get("fps") or 24), scene.get("format"))
        )
    errors = report.get("errors") or []
    say("结果：%s" % ("%d 个错误，修复后再提交。" % len(errors) if errors else "可以提交。"))
    result.update(
        {
            "ok": not errors,
            "checked": True,
            "errors": errors,
            "warnings": report.get("warnings") or [],
            "notes": report.get("notes") or [],
            "scene": scene,
            "frames": frames_from_scene(scene) if scene else "",
        }
    )
    return (EXIT_FAIL if errors else 0), result


def cmd_submit(args):
    server, worker_in_url = resolve_server(args)
    blend, project_dir, blend_rel = locate_blend(args)
    frames = (args.frames or "").replace(" ", "")
    if frames and not FRAMES_RE.match(frames):
        raise Fail("--frames 的写法不对：%s。例子：1-250，或 1,5,10-20" % args.frames, EXIT_USAGE)

    # 1. 先确认渲染服务连得上、有 blender worker 可用；指定了名字的，名字要对。免得白做后面的检查
    wanted = args.worker or worker_in_url
    version = blend_version(blend)
    board = load_board(server, version)
    if not any(v.get("state") in USABLE_STATES for v in board["workers"]) or (wanted and wanted != "auto"):
        choose_worker(board, wanted)

    # 2. 提交前检查（本机有 Blender 时）：找出会让渲染出错的问题，顺便读出帧范围、输出格式和文件的 Blender 版本
    fps, image_format, extension = args.fps, args.format, args.extension
    blender = "" if args.no_check else find_blender(args.blender)
    report = run_preflight(blender, blend, project_dir, reuse=True, patterns=args.exclude) if blender else None
    if report is not None:
        if report.get("reused"):
            say("工程刚刚检查过，没有再检查一遍。")
        else:
            say("用本机的 Blender %s 检查了工程：" % report.get("blender", "?"))
            print_report(report)
        errors = report.get("errors") or []
        if errors and not args.force:
            raise Fail(
                "工程有 %d 个会导致渲染出错的问题（见上），没有提交。修复后再试；确定没问题就加 --force。"
                % len(errors),
                data={"errors": errors},
            )
        scene = report.get("scene") or {}
        if scene:
            frames = frames or frames_from_scene(scene)
            fps = fps or scene.get("fps")
            if not image_format and scene.get("format") not in VIDEO_FORMATS:
                image_format = scene.get("format")
                extension = extension or scene.get("extension") or ""
        if not version and report.get("file_version"):
            version = report["file_version"]
            board = load_board(server, version)
    if not frames:
        raise Fail(
            "不知道要渲染哪些帧：本机没有找到 Blender，读不到工程的帧范围。"
            "问一下用户，然后用 --frames 指定，例如 --frames 1-250。",
            EXIT_USAGE,
        )
    image_format = image_format or "PNG"
    extension = extension or EXTENSIONS.get(image_format, ".png")
    fps = tidy_number(fps or 24)

    # 3. 选 blender worker。有多台可选又没有指定时，在这里停下来问用户，这时还什么都没有上传
    view, why = choose_worker(board, wanted)
    slug = view["slug"]
    say(why)
    fit = view.get("fit") or version_fit(view.get("blender_version"), version)
    if fit == "older" and not args.force:
        raise Fail(
            "%s 上的 Blender 是 %s，比工程文件的 %s 旧，很可能打不开或渲染出错。"
            "换一台版本一致的；一定要用这台就加 --force。" % (slug, view.get("blender_version"), version)
        )
    if fit == "newer":
        say(
            "注意：%s 上的 Blender 是 %s，比工程文件的 %s 新，渲染结果可能和本机不完全一样。"
            % (slug, view.get("blender_version"), version)
        )
    if not version:
        say(
            "注意：读不出工程文件是哪个版本的 Blender 保存的。%s 上是 Blender %s，请确认和你用的主次版本一致。"
            % (slug, view.get("blender_version") or "未知版本")
        )

    # 4. 上传工程目录（已经在 blender worker 上的文件不会重复传）
    files = scan(project_dir, args.exclude)
    total = check_upload_size(project_dir, files, args.yes)
    say("工程目录 %s：%d 个文件，%s。正在核对哪些需要上传……" % (project_dir, len(files), human_size(total)))
    base = "%s/w/%s" % (server, urllib.parse.quote(slug, safe=""))
    api = base + "/api/v3"
    status, health = call("GET", base + "/_worker/healthz", timeout=30)
    render_root = health.get("renders_dir") if status == 200 and isinstance(health, dict) else ""
    if not render_root:
        raise Fail("问不到 %s 的渲染结果目录（HTTP %s）：%s" % (slug, status, brief(health)))
    status, job_type = call("GET", api + "/jobs/type/simple-blender-render", timeout=30)
    if status != 200 or not isinstance(job_type, dict):
        raise Fail(
            "%s 上的 Flamenco 没有 simple-blender-render 这种任务（HTTP %s）：%s" % (slug, status, brief(job_type))
        )
    known = {item.get("key") for item in job_type.get("settings") or []}

    specs = []
    for rel, full, size in files:
        specs.append({"sha": sha256_of(full), "size": size, "path": rel, "_full": full})
    plain = [{"sha": s["sha"], "size": s["size"], "path": s["path"]} for s in specs]
    status, need = call("POST", api + "/shaman/checkout/requirements", {"files": plain}, timeout=120)
    if status != 200 or not isinstance(need, dict):
        raise Fail(
            "%s 上的 Flamenco 收不了文件（HTTP %s）：%s。请管渲染机的人确认 Shaman 是开着的。"
            % (slug, status, brief(need))
        )
    wanted = {item.get("sha") for item in need.get("files") or []}
    uploaded = 0
    for spec in specs:
        if spec["sha"] not in wanted:
            continue
        wanted.discard(spec["sha"])  # 内容相同的文件只传一次
        label = "%s（%s）" % (spec["path"], human_size(spec["size"]))
        say("  上传 " + label)
        with open(spec["_full"], "rb") as fh:
            status, body = call(
                "POST",
                "%s/shaman/files/%s/%d" % (api, spec["sha"], spec["size"]),
                Upload(fh, spec["size"], spec["path"]),
                {
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(spec["size"]),
                    "X-Shaman-Original-Filename": urllib.parse.quote(spec["path"]),
                },
                timeout=7200,
            )
        if status not in (200, 204, 208):
            raise Fail("上传 %s 失败（HTTP %s）：%s" % (spec["path"], status, brief(body)))
        uploaded += spec["size"]
    say("  上传了 %s，其余 %s 已经在 %s 上。" % (human_size(uploaded), human_size(total - uploaded), slug))

    stem = os.path.splitext(os.path.basename(blend))[0]
    job_name = safe_name(args.name) if args.name else "%s-%s" % (safe_name(stem), time.strftime("%Y%m%d-%H%M%S"))
    status, checkout = call(
        "POST", api + "/shaman/checkout/create", {"files": plain, "checkoutPath": job_name}, timeout=300
    )
    if status != 200 or not isinstance(checkout, dict) or not checkout.get("checkoutPath"):
        raise Fail("在 %s 上准备工程文件失败（HTTP %s）：%s" % (slug, status, brief(checkout)))

    # 5. 提交任务
    member = safe_name(args.member or os.environ.get("BW_MEMBER") or getpass.getuser())
    root = render_root.rstrip("/") + "/" + member
    settings = {
        "frames": frames,
        "chunk_size": args.chunk_size,
        "render_output_root": root,
        "add_path_components": 0,
        "render_output_path": "%s/%s/{timestamp}/######" % (root, job_name),
        "blendfile": "{jobs}/%s/%s" % (checkout["checkoutPath"], blend_rel),
        "fps": fps,
        "format": image_format,
        "image_file_extension": extension,
        "has_previews": False,
    }
    for key in sorted(set(settings) - known) if known else []:
        settings.pop(key)
    job = {
        "name": job_name,
        "type": "simple-blender-render",
        "priority": args.priority,
        "submitter_platform": {"darwin": "darwin", "win32": "windows"}.get(sys.platform, "linux"),
        "settings": settings,
        "metadata": {"user.name": member, "project": os.path.basename(project_dir)},
    }
    status, created = call("POST", api + "/jobs", job, timeout=120)
    if status != 200 or not isinstance(created, dict) or not created.get("id"):
        raise Fail("提交任务失败（HTTP %s）：%s" % (status, brief(created)))
    job_id = created["id"]
    ref = "%s/%s" % (slug, job_id)
    results_url = "%s/_renders/%s/%s/" % (base, urllib.parse.quote(member), urllib.parse.quote(job_name))
    say("已提交：%s" % job_name)
    say("  任务编号：%s" % ref)
    say("  blender worker：%s，帧 %s（共 %d 帧），输出 %s" % (slug, frames, count_frames(frames), image_format))
    say("  看板（所有任务的进度）：%s/_relay/" % server)
    say("  渲染结果（完成后）：%s" % results_url)
    result = {
        "ok": True,
        "job": ref,
        "worker": slug,
        "name": job_name,
        "frames": frames,
        "frame_count": count_frames(frames),
        "format": image_format,
        "status": "queued",
        "finished": False,
        "uploaded_bytes": uploaded,
        "board_url": server + "/_relay/",
        "results_url": results_url,
        "flamenco_url": "%s/app/jobs/%s" % (base, job_id),
    }
    if not args.wait:
        say("查进度：render.py status %s    取结果：render.py fetch %s <目录>" % (ref, ref))
        return 0, result
    say("等待渲染完成……")
    try:
        final = wait_for_job(server, slug, job_id, args.timeout)
    except Fail as exc:
        exc.data.update(result)
        raise
    result.update(job_result(slug, final))
    return report_finished(server, slug, final, result), result


def cmd_status(args):
    server, worker_in_url = resolve_server(args)
    if not args.job:
        board = load_board(server)
        say("渲染服务 %s" % server)
        jobs = []
        for view in board["workers"]:
            say(worker_line(view))
            for group, title in (("jobs", ""), ("recent", "最近结束：")):
                for job in view.get(group) or []:
                    done, total = job.get("steps_completed") or 0, job.get("steps_total") or 0
                    say(
                        "      %s%s  %s  %d%%%s  %s/%s"
                        % (
                            title,
                            STATUS_TEXT.get(job["status"], job["status"]),
                            job["name"],
                            round(job["progress"] * 100),
                            "（%d/%d）" % (done, total) if total else "",
                            view["slug"],
                            job["id"],
                        )
                    )
                    jobs.append(job_result(view["slug"], job, {"submitter": job.get("submitter") or ""}))
        if not board["workers"]:
            say("还没有 blender worker 连上来。")
        return 0, {
            "ok": True,
            "server": server,
            "board_url": server + "/_relay/",
            "workers": [brief_worker(v) for v in board["workers"]],
            "jobs": jobs,
        }

    slug, job_id = split_ref(args.job, worker_in_url)
    if args.wait:
        job = wait_for_job(server, slug, job_id, args.timeout)
    else:
        job = load_job(server, slug, job_id)
    for line in describe_job(slug, job):
        say(line)
    result = job_result(slug, job)
    if job.get("status") in FINISHED_OK + FINISHED_BAD:
        code = report_finished(server, slug, job, result)
        return (code if args.wait else 0), result
    return 0, result


def cmd_fetch(args):
    server, worker_in_url = resolve_server(args)
    note = ""
    if args.job.startswith(("http://", "https://")):
        results_url = args.job.rstrip("/") + "/"
        name = urllib.parse.unquote(results_url.rstrip("/").rsplit("/", 1)[-1]) or "renders"
    else:
        slug, job_id = split_ref(args.job, worker_in_url)
        job = load_job(server, slug, job_id)
        results_url = job.get("results_url") or ""
        name = job.get("name") or job_id
        if not results_url:
            raise Fail("这个任务的输出不在 %s 的渲染结果目录里，没法经渲染服务取回。" % slug)
        if job.get("status") not in FINISHED_OK:
            note = "任务还没有渲染完（%s，%d%%），先取回已经有的部分。" % (
                STATUS_TEXT.get(job.get("status"), job.get("status")),
                round(float(job.get("progress") or 0) * 100),
            )
            say(note)
    dest = os.path.abspath(os.path.expanduser(args.dest or os.path.join("renders", safe_name(name))))

    status, listing = call("GET", results_url + "?format=text", timeout=120)
    if status == 404:
        raise Fail("渲染结果目录还不存在：%s。任务可能还没有开始输出。" % results_url)
    if status != 200 or not isinstance(listing, str):
        raise Fail("读不到渲染结果的清单（HTTP %s）：%s" % (status, brief(listing)))
    wanted = []
    for line in listing.splitlines():
        size, _, rel = line.partition("\t")
        if not rel or not size.isdigit():
            continue
        if args.video_only and not rel.lower().endswith(VIDEO_SUFFIXES):
            continue
        target = os.path.normpath(os.path.join(dest, *rel.split("/")))
        if not target.startswith(dest + os.sep):  # 清单里的路径不能跑到目标目录外面
            continue
        wanted.append((rel, int(size), target))

    downloaded = skipped = received = 0
    for rel, size, target in wanted:
        if os.path.isfile(target) and os.path.getsize(target) == size:
            skipped += 1
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        say("  下载 %s（%s）" % (rel, human_size(size)))
        status, resp = call("GET", results_url + urllib.parse.quote(rel), timeout=600, raw=True)
        if status != 200:
            raise Fail("下载 %s 失败（HTTP %s）：%s" % (rel, status, brief(resp)))
        part = target + ".part"
        try:
            with resp, open(part, "wb") as fh:
                shutil.copyfileobj(resp, fh, BLOCK)
        except (OSError, http.client.HTTPException) as exc:
            raise Fail("下载 %s 中断了：%s。重新运行会接着取没取完的文件。" % (rel, exc)) from None
        if os.path.getsize(part) != size:
            os.remove(part)
            raise Fail("下载 %s 不完整。重新运行会接着取没取完的文件。" % rel)
        os.replace(part, target)
        downloaded += 1
        received += size
    kind = "视频" if args.video_only else "文件"
    if not wanted:
        say("渲染结果目录里还没有%s：%s" % (kind, results_url))
    else:
        say(
            "取回了 %d 个%s到 %s（新下载 %d 个，%s；已经有的 %d 个）。"
            % (len(wanted), kind, dest, downloaded, human_size(received), skipped)
        )
    videos = [target for rel, _size, target in wanted if rel.lower().endswith(VIDEO_SUFFIXES)]
    return 0, {
        "ok": True,
        "dest": dest,
        "results_url": results_url,
        "files": len(wanted),
        "downloaded": downloaded,
        "skipped": skipped,
        "bytes": received,
        "videos": videos,
        "note": note,
    }


# ---------------------------------------------------------------- 命令行


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--server", default="", help="渲染服务的地址。不给时用环境变量 BW_SERVER，再不行用 Skill 目录里的 server.json"
    )
    common.add_argument("--json", action="store_true", help="标准输出只输出一段 JSON")

    project = argparse.ArgumentParser(add_help=False)
    project.add_argument("blend", help=".blend 工程文件")
    project.add_argument("--project-dir", default="", help="工程目录，默认是 .blend 所在的目录。整个目录都会上传")
    project.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="模式",
        help="不上传的文件或子目录，可以写多次，例如 --exclude renders --exclude '*.mov'",
    )
    project.add_argument(
        "--blender", default="", help="本机的 Blender，用来做提交前检查。默认自动找，也可以用环境变量 BLENDER_BIN"
    )

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", metavar="命令")

    workers = commands.add_parser("workers", parents=[common], help="有哪些 blender worker，现在提交推荐哪一台")
    workers.add_argument("--blend", default="", help="要提交的 .blend：给了就按它的 Blender 版本来推荐")
    workers.set_defaults(run=cmd_workers)

    check = commands.add_parser("check", parents=[common, project], help="提交前检查工程，并报告帧范围")
    check.set_defaults(run=cmd_check)

    submit = commands.add_parser("submit", parents=[common, project], help="上传工程并提交渲染任务")
    submit.add_argument(
        "--worker", default="", help="用哪一台 blender worker：名字，或 auto（自动选最合适的）。只有一台可用时不用给"
    )
    submit.add_argument(
        "--frames", default="", help="帧范围，例如 1-250 或 1,5,10-20。不给时用工程里设的范围（需要本机有 Blender）"
    )
    submit.add_argument("--name", default="", help="任务名，默认是 .blend 的文件名加时间")
    submit.add_argument(
        "--member", default="", help="提交人，决定结果放在哪个子目录。默认是环境变量 BW_MEMBER，再不行用当前登录名"
    )
    submit.add_argument("--chunk-size", type=int, default=1, help="每个子任务渲染几帧，默认 1")
    submit.add_argument("--priority", type=int, default=50, help="优先级 0 到 100，越大越先渲染，默认 50")
    submit.add_argument("--format", default="", help="输出图片格式，例如 PNG、OPEN_EXR。不给时用工程里设的")
    submit.add_argument("--extension", default="", help="输出文件扩展名，默认按格式推断")
    submit.add_argument("--fps", type=float, default=0, help="预览视频的帧率。不给时用工程里设的")
    submit.add_argument("--wait", action="store_true", help="提交后一直等到渲染结束")
    submit.add_argument("--timeout", type=int, default=6 * 3600, help="--wait 最多等多少秒，默认 6 小时")
    submit.add_argument("--no-check", action="store_true", help="不用本机的 Blender 做提交前检查")
    submit.add_argument("--force", action="store_true", help="检查出错误、或 Blender 版本偏旧时仍然提交")
    submit.add_argument("--yes", action="store_true", help="工程目录很大时不再确认，直接上传")
    submit.set_defaults(run=cmd_submit)

    status = commands.add_parser("status", parents=[common], help="任务进度")
    status.add_argument("job", nargs="?", default="", help="任务编号（提交时给出的那一串）。不给时列出所有任务")
    status.add_argument("--wait", action="store_true", help="一直等到这个任务结束")
    status.add_argument("--timeout", type=int, default=6 * 3600, help="--wait 最多等多少秒，默认 6 小时")
    status.set_defaults(run=cmd_status)

    fetch = commands.add_parser("fetch", parents=[common], help="把渲染结果取回本机")
    fetch.add_argument("job", help="任务编号，或者渲染结果目录的地址（.../_renders/...）")
    fetch.add_argument("dest", nargs="?", default="", help="放在本机的哪个目录，默认 ./renders/<任务名>")
    fetch.add_argument("--video-only", action="store_true", help="只取预览视频，不取图片序列")
    fetch.set_defaults(run=cmd_fetch)
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        # 终端的编码显示不了某个字符时用转义代替，不要因此中断
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "run", None):
        parser.print_help()
        return EXIT_USAGE
    Out.json_mode = bool(getattr(args, "json", False))
    try:
        code, result = args.run(args)
    except Fail as exc:
        print(("失败：" if exc.code != EXIT_CHOOSE else "") + exc.message, file=sys.stderr, flush=True)
        if Out.json_mode:
            payload = {"ok": False, "error": exc.message}
            payload.update(exc.data)
            print(json.dumps(payload, ensure_ascii=False))
        return exc.code
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return EXIT_FAIL
    if Out.json_mode:
        print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
