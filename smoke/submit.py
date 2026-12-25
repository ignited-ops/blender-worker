#!/usr/bin/env python3
"""冒烟测试的提交端：像 Flamenco 的 Blender 插件一样，把工程文件经由中转服务器
上传（Shaman），提交一个 Simple Blender Render 任务，并等待完成。

用法：submit.py <中转服务器地址> <工程目录> [--blend smoke.blend] [--member smoke-test]
               [--render-root /Users/Shared/flamenco/renders] [--frames 1-3] [--timeout 900]

只用标准库，不需要安装依赖。
"""

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# 中转服务器是内网地址，不经过上网代理。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method, url, body=None, headers=None, timeout=60):
    data = None
    hdrs = dict(headers or {})
    if isinstance(body, (dict, list)):
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    elif body is not None:
        data = body
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw and "json" in resp.headers.get("Content-Type", "") else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        return e.code, raw


def die(msg):
    print(f"失败：{msg}", file=sys.stderr)
    sys.exit(1)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def collect(project_dir):
    files = []
    for root, dirs, names in os.walk(project_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "output"]
        for name in names:
            if name.startswith(".") or name.endswith(".blend1"):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, project_dir).replace(os.sep, "/")
            files.append({"sha": sha256(full), "size": os.path.getsize(full), "path": rel, "_full": full})
    return files


def spec(f):
    return {"sha": f["sha"], "size": f["size"], "path": f["path"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("relay")
    ap.add_argument("project_dir")
    ap.add_argument("--blend", default="smoke.blend")
    ap.add_argument("--member", default="smoke-test")
    ap.add_argument("--render-root", default="/Users/Shared/flamenco/renders")
    ap.add_argument("--frames", default="1-3")
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args()
    base = args.relay.rstrip("/")
    api = base + "/api/v3"

    code, ver = call("GET", api + "/version")
    if code != 200:
        die(f"访问不到 Flamenco（{code}）：{ver}")
    print(f"Flamenco {ver.get('version', '?')}")

    code, jt = call("GET", api + "/jobs/type/simple-blender-render")
    if code != 200:
        die(f"读取不到任务类型 simple-blender-render（{code}）")
    known = {s["key"] for s in jt.get("settings", [])}

    # 1. 上传工程文件（Shaman）。
    files = collect(args.project_dir)
    if not any(f["path"] == args.blend for f in files):
        die(f"{args.project_dir} 里没有 {args.blend}")
    code, need = call("POST", api + "/shaman/checkout/requirements", {"files": [spec(f) for f in files]})
    if code != 200:
        die(f"Shaman 不可用（{code}）：{need}。请确认 flamenco-manager.yaml 里 shaman.enabled 为 true。")
    wanted = {f["sha"] for f in (need.get("files") or [])}
    for f in files:
        if f["sha"] not in wanted:
            print(f"  已存在，跳过  {f['path']}")
            continue
        with open(f["_full"], "rb") as fh:
            code, body = call(
                "POST", f"{api}/shaman/files/{f['sha']}/{f['size']}", fh,
                {"Content-Type": "application/octet-stream", "Content-Length": str(f["size"]),
                 "X-Shaman-Original-Filename": urllib.parse.quote(f["path"])},
                timeout=600,
            )
        if code not in (200, 204, 208):
            die(f"上传 {f['path']} 失败（{code}）：{body}")
        print(f"  已上传  {f['path']} ({f['size']} 字节)")

    job_name = f"smoke-{time.strftime('%Y%m%d-%H%M%S')}"
    code, co = call("POST", api + "/shaman/checkout/create", {"files": [spec(f) for f in files], "checkoutPath": job_name})
    if code != 200:
        die(f"创建 checkout 失败（{code}）：{co}")
    checkout = co["checkoutPath"]

    # 2. 提交任务。
    root = args.render_root.rstrip("/") + "/" + args.member
    settings = {
        "frames": args.frames,
        "chunk_size": 2,
        "render_output_root": root,
        "add_path_components": 0,
        "render_output_path": f"{root}/{job_name}/{{timestamp}}/######",
        "blendfile": f"{{jobs}}/{checkout}/{args.blend}",
        "fps": 24,
        "format": "PNG",
        "image_file_extension": ".png",
        "has_previews": False,
    }
    unknown = sorted(set(settings) - known) if known else []
    if unknown:
        print(f"  注意：这个版本的任务类型没有这些设置，已忽略：{', '.join(unknown)}")
        for k in unknown:
            settings.pop(k)
    job = {
        "name": job_name,
        "type": "simple-blender-render",
        "priority": 50,
        "submitter_platform": "darwin",
        "settings": settings,
        "metadata": {"user.name": args.member, "project": "smoke test"},
    }
    code, created = call("POST", api + "/jobs", job)
    if code != 200:
        die(f"提交任务失败（{code}）：{created}")
    job_id = created["id"]
    print(f"任务已提交：{job_name}（{job_id}）")
    print(f"面板：{base}/app/jobs/{job_id}")

    # 3. 等待完成。
    deadline = time.time() + args.timeout
    last = None
    while time.time() < deadline:
        code, info = call("GET", f"{api}/jobs/{job_id}")
        status = info.get("status") if code == 200 else f"HTTP {code}"
        if status != last:
            print(f"  状态：{status}")
            last = status
        if status == "completed":
            print(f"RESULT_DIR {args.member}/{job_name}")
            return
        if status in ("failed", "canceled", "cancel-requested"):
            die(f"任务结束状态为 {status}。到面板查看失败任务的日志：{base}/app/jobs/{job_id}")
        time.sleep(3)
    die(f"等待 {args.timeout} 秒后任务仍未完成（最后状态 {last}）。")


if __name__ == "__main__":
    main()
