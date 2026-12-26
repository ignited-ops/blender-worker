"""在 Blender 里用 Flamenco 官方插件提交当前打开的工程，并等它渲染完成。

和在界面里点“Submit to Flamenco”走的是同一段插件代码：连接 Manager、取任务类型、
把工程文件上传到 blender worker、提交任务。用来确认插件能经由 server 正常工作。

通常不直接运行，而是用 smoke/run.sh <地址> --addon（它会下载插件，并让 Blender 使用一个临时的配置目录）。

    Blender -b --factory-startup 工程.blend --python addon_submit.py -- <地址> <渲染结果目录> <成员名> <任务名>

<地址> 是一台 blender worker 的提交地址，形如 http://<server>/w/<名字>，也就是插件里 Manager URL 填的那个。
"""

import json
import sys
import time
import urllib.request

import addon_utils
import bpy

# server 是内网地址，不经过上网代理。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fail(message):
    print(f"失败：{message}", file=sys.stderr)
    sys.exit(1)


def get_json(url):
    with OPENER.open(url, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    args = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    if len(args) != 4:
        fail("参数应为：<地址> <渲染结果目录> <成员名> <任务名>")
    server, render_root, member, job_name = args
    server = server.rstrip("/")
    if not bpy.data.filepath:
        fail("要先打开一个已保存的 .blend 文件")

    try:
        module = addon_utils.enable("flamenco", default_set=True)
    except Exception as exc:  # 插件和这个版本的 Blender 不兼容时
        fail(f"Flamenco 插件启用失败：{exc}")
    if module is None:
        fail("找不到 Flamenco 插件，或者它启用失败（上面应该有 Blender 打印的原因）")
    version = ".".join(str(part) for part in module.bl_info.get("version", ()))
    print(f"Flamenco 插件 {version}，Blender {bpy.app.version_string}")

    prefs = bpy.context.preferences.addons["flamenco"].preferences
    prefs.manager_url = server
    window_manager = bpy.context.window_manager
    scene = bpy.context.scene

    # 1. 连接。对应界面上 Manager URL 旁边的刷新按钮。
    bpy.ops.flamenco.ping_manager()
    answer = window_manager.flamenco_status_ping
    if "found" not in answer:
        fail(f"插件连不上 {server}：{answer}")
    print(f"  已连接：{answer}")

    # 2. 选任务类型、填设置。对应“输出”属性里的 Flamenco 面板。
    try:
        scene.flamenco_job_type = "simple-blender-render"
    except TypeError:
        fail("Manager 没有提供 Simple Blender Render 这个任务类型")
    settings = scene.flamenco_job_settings
    settings.frames = "1-3"
    settings.chunk_size = 3
    settings.render_output_root = f"{render_root.rstrip('/')}/{member}"
    scene.flamenco_job_name = job_name

    # 3. 提交。脚本里调用时，这个操作会一直等到文件传完、任务建好才返回。
    result = bpy.ops.flamenco.submit_job(job_name=job_name)
    if "FINISHED" not in result:
        fail(f"插件没有完成提交：{sorted(result)}，{window_manager.flamenco_bat_status_txt}")

    jobs = get_json(f"{server}/api/v3/jobs").get("jobs") or []
    job_id = next((job["id"] for job in jobs if job.get("name") == job_name), "")
    if not job_id:
        fail(f"插件报告提交成功，但在 Flamenco 里找不到任务 {job_name}")
    print(f"任务已提交：{job_name}（{job_id}）")
    print(f"Flamenco 界面：{server}/app/jobs/{job_id}")

    # 4. 等它渲染完。
    deadline = time.time() + 1800
    last = None
    while time.time() < deadline:
        status = get_json(f"{server}/api/v3/jobs/{job_id}").get("status")
        if status != last:
            print(f"  状态：{status}")
            last = status
        if status == "completed":
            print(f"JOB_ID {job_id}")
            return
        if status in ("failed", "canceled", "cancel-requested"):
            fail(f"任务结束状态为 {status}。到 Flamenco 界面查看失败的子任务日志：{server}/app/jobs/{job_id}")
        time.sleep(3)
    fail(f"等了 30 分钟任务仍未完成（最后状态 {last}）")


try:
    main()
except SystemExit:
    raise
except Exception as exc:  # Blender 遇到脚本异常时仍以 0 退出，这里显式给出失败
    fail(f"{type(exc).__name__}: {exc}")
