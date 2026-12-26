"""提交前检查：在把任务交给 blender worker 之前，找出会导致渲染出错的问题。

三种用法：
  1. 由 render.py 调用：render.py check 和 render.py submit 会自动用本机的 Blender 跑它。
  2. 命令行：
       /Applications/Blender.app/Contents/MacOS/Blender -b 你的文件.blend --python preflight.py
     有错误时退出码为 1。后面可以再跟：
       -- --project-dir <工程目录>   会被上传的目录，默认是 .blend 所在的目录
       -- --json                     最后多输出一行 PREFLIGHT_JSON {...}，给程序读
  3. 在 Blender 里：切到 Scripting 工作区，打开这个文件，点击“运行脚本”，结果显示在系统控制台
     （从终端启动 Blender 就能看到）。

这个文件可以从 server 下载：<server 地址>/_dl/preflight.py
"""

import json
import os
import sys

import bpy

errors = []
warnings = []
notes = []
scene_facts = {}


def script_args():
    """命令行里 -- 后面的参数。"""
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    options = {"json": "--json" in argv, "project_dir": ""}
    if "--project-dir" in argv and argv.index("--project-dir") + 1 < len(argv):
        options["project_dir"] = argv[argv.index("--project-dir") + 1]
    return options


def inside(path, folder):
    path = os.path.realpath(path)
    folder = os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def abspath(path, library=None):
    return os.path.normpath(bpy.path.abspath(path, library=library))


def check_saved():
    if not bpy.data.filepath:
        errors.append("文件还没有保存。先保存 .blend 文件。")
        return False
    if bpy.data.is_dirty:
        warnings.append("文件有未保存的修改。提交的是磁盘上的版本，请先保存。")
    return True


def iter_external_files():
    """产出 (类型, 名称, 原始路径, 所属 library)。"""
    for img in bpy.data.images:
        if img.source in {"FILE", "SEQUENCE", "MOVIE", "TILED"} and img.filepath and not img.packed_file:
            yield "贴图", img.name, img.filepath, img.library
    for lib in bpy.data.libraries:
        if lib.filepath:
            yield "关联库", lib.name, lib.filepath, lib.library
    for clip in bpy.data.movieclips:
        if clip.filepath:
            yield "视频片段", clip.name, clip.filepath, clip.library
    for snd in bpy.data.sounds:
        if snd.filepath and not snd.packed_file:
            yield "音频", snd.name, snd.filepath, snd.library
    for font in bpy.data.fonts:
        if font.filepath and font.filepath != "<builtin>" and not font.packed_file:
            yield "字体", font.name, font.filepath, font.library
    for vol in bpy.data.volumes:
        if vol.filepath and not vol.packed_file:
            yield "体积", vol.name, vol.filepath, vol.library
    for cache in bpy.data.cache_files:
        if cache.filepath:
            yield "缓存文件", cache.name, cache.filepath, cache.library


def path_exists(kind, raw, library):
    full = abspath(raw, library)
    if kind == "贴图" and "<UDIM>" in full:
        folder = os.path.dirname(full)
        prefix = os.path.basename(full).split("<UDIM>")[0]
        return os.path.isdir(folder) and any(n.startswith(prefix) for n in os.listdir(folder))
    return os.path.exists(full)


def check_external_files(project_dir):
    missing = []
    absolute = []
    outside = []
    for kind, name, raw, library in iter_external_files():
        if not path_exists(kind, raw, library):
            missing.append(f"{kind}“{name}”：{raw}")
        elif not inside(abspath(raw, library).split("<UDIM>")[0], project_dir):
            outside.append(f"{kind}“{name}”：{abspath(raw, library)}")
        elif not raw.startswith("//"):
            absolute.append(f"{kind}“{name}”：{raw}")
    if missing:
        errors.append("找不到以下外部文件（渲染出来会是紫色或缺失）：\n      " + "\n      ".join(missing))
    if outside:
        errors.append(
            f"以下文件不在工程目录 {project_dir} 里，不会被上传，blender worker 上会找不到它们。\n"
            "      把它们移到工程目录里（或者执行 文件 → 外部数据 → 打包资源 存进 .blend），再保存：\n      "
            + "\n      ".join(outside[:20])
            + (f"\n      ……共 {len(outside)} 个" if len(outside) > 20 else "")
        )
    if absolute:
        warnings.append(
            "以下文件用的是绝对路径。执行 文件 → 外部数据 → Make Paths Relative 后再保存：\n      "
            + "\n      ".join(absolute[:20])
            + (f"\n      ……共 {len(absolute)} 个" if len(absolute) > 20 else "")
        )


def cache_dir_ok(directory):
    full = abspath(directory)
    return os.path.isdir(full) and bool(os.listdir(full))


def check_simulations():
    for obj in bpy.data.objects:
        for mod in obj.modifiers:
            if mod.type == "FLUID" and mod.fluid_type == "DOMAIN":
                d = mod.domain_settings
                if not cache_dir_ok(d.cache_directory):
                    errors.append(f"物体“{obj.name}”的流体模拟没有烘焙，或缓存目录是空的：{d.cache_directory}")
                elif not d.cache_directory.startswith("//"):
                    warnings.append(
                        f"物体“{obj.name}”的流体缓存不在项目目录里：{d.cache_directory}。请把缓存放到 .blend 旁边。"
                    )
            elif mod.type in {"CLOTH", "SOFT_BODY", "DYNAMIC_PAINT"}:
                caches = []
                if mod.type == "DYNAMIC_PAINT":
                    if mod.canvas_settings:
                        caches = [s.point_cache for s in mod.canvas_settings.canvas_surfaces]
                else:
                    caches = [mod.point_cache]
                for pc in caches:
                    if pc is None:
                        continue
                    if not pc.is_baked:
                        errors.append(f"物体“{obj.name}”的 {mod.name} 模拟没有烘焙。")
                    elif not pc.use_disk_cache and not pc.use_external:
                        notes.append(f"物体“{obj.name}”的 {mod.name} 缓存保存在 .blend 内部，可以直接提交。")
        for ps in obj.particle_systems:
            st = ps.settings
            dynamic = st.type == "EMITTER" and st.physics_type != "NO"
            hair_dyn = st.type == "HAIR" and ps.use_hair_dynamics
            if (dynamic or hair_dyn) and not ps.point_cache.is_baked:
                errors.append(f"物体“{obj.name}”的粒子系统“{ps.name}”没有烘焙。")
    for scene in bpy.data.scenes:
        rb = scene.rigidbody_world
        if rb and rb.enabled and rb.collection and len(rb.collection.objects) > 0:
            if rb.point_cache and not rb.point_cache.is_baked:
                errors.append(f"场景“{scene.name}”的刚体模拟没有烘焙。")


def check_render_settings():
    scene = bpy.context.scene
    render = scene.render
    notes.append(
        f"渲染引擎 {render.engine}，分辨率 {render.resolution_x}×{render.resolution_y} @ {render.resolution_percentage}%，"
        f"帧范围 {scene.frame_start}-{scene.frame_end}"
    )
    scene_facts.update(
        {
            "scene": scene.name,
            "engine": render.engine,
            "frame_start": scene.frame_start,
            "frame_end": scene.frame_end,
            "frame_step": scene.frame_step,
            "fps": round(render.fps / (render.fps_base or 1.0), 3),
            "format": render.image_settings.file_format,
            "extension": render.file_extension,
            "resolution": f"{render.resolution_x}x{render.resolution_y}@{render.resolution_percentage}%",
        }
    )
    if render.engine == "CYCLES":
        if scene.cycles.device != "GPU":
            warnings.append(
                "Cycles 的渲染设备是 CPU。在 渲染属性 → 设备 里改成“GPU 计算”，否则 blender worker 会用 CPU 渲染。"
            )
    fmt = render.image_settings.file_format
    if fmt in {"FFMPEG", "AVI_JPEG", "AVI_RAW"}:
        warnings.append(
            "输出格式是视频。请改成 PNG 或 OpenEXR 等图片格式："
            "分组渲染需要图片序列，预览视频由 blender worker 自动合成。"
        )
    if scene.camera is None:
        errors.append("场景没有设置活动摄像机。")


def check_scripts():
    drivers_with_python = 0
    for collection in (bpy.data.objects, bpy.data.materials, bpy.data.node_groups, bpy.data.scenes, bpy.data.meshes):
        for datablock in collection:
            ad = getattr(datablock, "animation_data", None)
            if ad:
                drivers_with_python += sum(1 for d in ad.drivers if d.driver.type == "SCRIPTED")
    auto_texts = [t.name for t in bpy.data.texts if t.use_module]
    if auto_texts:
        notes.append("文件含有打开时自动运行的脚本：" + "、".join(auto_texts) + "。blender worker 会执行它们。")
    if drivers_with_python:
        notes.append(f"文件含有 {drivers_with_python} 个 Python 驱动器，blender worker 会执行它们。")


def main():
    options = script_args()
    project_dir = options["project_dir"] or os.path.dirname(bpy.data.filepath)
    print()
    print("=" * 60)
    print(f"提交前检查  Blender {bpy.app.version_string}")
    print(f"文件：{bpy.data.filepath or '（未保存）'}")
    print("=" * 60)
    if check_saved():
        if not inside(bpy.data.filepath, project_dir):
            errors.append(f".blend 文件不在工程目录 {project_dir} 里。")
        check_external_files(project_dir)
        check_simulations()
    check_render_settings()
    check_scripts()

    for title, items, mark in (
        ("错误（必须修复）", errors, "✗"),
        ("警告（建议修复）", warnings, "!"),
        ("信息", notes, "·"),
    ):
        if items:
            print(f"\n{title}")
            for item in items:
                print(f"  {mark} {item}")
    print()
    if errors:
        print(f"结果：{len(errors)} 个错误，{len(warnings)} 个警告。修复后再提交。")
    elif warnings:
        print(f"结果：没有错误，{len(warnings)} 个警告。")
    else:
        print("结果：全部通过，可以提交。")
    print("提醒：第一次提交先用 1-3 帧试渲。")
    print()
    if options["json"]:
        report = {
            "blender": bpy.app.version_string,
            "file": bpy.data.filepath,
            # 保存这个文件的 Blender 版本（主次版本）：用来挑 Blender 版本合适的 blender worker
            "file_version": "%d.%d" % tuple(bpy.data.version[:2]),
            "errors": errors,
            "warnings": warnings,
            "notes": notes,
            "scene": scene_facts,
        }
        print("PREFLIGHT_JSON " + json.dumps(report, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == "__main__":
    code = main()
    if bpy.app.background:
        sys.exit(code)
