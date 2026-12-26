"""生成冒烟测试用的小场景：一个带外部贴图的立方体，3 帧，64×64，Cycles。

用法：blender -b --factory-startup --python smoke/make_scene.py -- <输出目录> [CPU|GPU]

贴图是一个外部文件，用来验证“带贴图的工程能完整传到 blender worker”。
"""

import os
import sys

import bpy

argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
out_dir = os.path.abspath(argv[0] if argv else "smoke-scene")
device = (argv[1] if len(argv) > 1 else "GPU").upper()
os.makedirs(os.path.join(out_dir, "textures"), exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

# 外部贴图：4×4 的棋盘格。
img = bpy.data.images.new("checker", 4, 4)
pixels = []
for y in range(4):
    for x in range(4):
        on = (x + y) % 2 == 0
        pixels += [1.0, 0.45, 0.1, 1.0] if on else [0.1, 0.3, 0.9, 1.0]
img.pixels = pixels
img.filepath_raw = os.path.join(out_dir, "textures", "checker.png")
img.file_format = "PNG"
img.save()

bpy.ops.mesh.primitive_cube_add(size=2)
cube = bpy.context.active_object
mat = bpy.data.materials.new("checker")
mat.use_nodes = True
nodes, links = mat.node_tree.nodes, mat.node_tree.links
tex = nodes.new("ShaderNodeTexImage")
tex.image = img
tex.interpolation = "Closest"
bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
cube.data.materials.append(mat)

# 旋转动画，让三帧各不相同。
cube.rotation_euler = (0.4, 0.0, 0.0)
cube.keyframe_insert("rotation_euler", frame=1)
cube.rotation_euler = (0.4, 0.0, 1.2)
cube.keyframe_insert("rotation_euler", frame=3)

bpy.ops.object.light_add(type="SUN", location=(3, -3, 5))
bpy.context.active_object.data.energy = 4
bpy.ops.object.camera_add(location=(5, -5, 4), rotation=(1.1, 0, 0.785))
scene.camera = bpy.context.active_object

world = bpy.data.worlds.new("world")
world.color = (0.05, 0.05, 0.05)
scene.world = world

scene.frame_start, scene.frame_end = 1, 3
scene.render.fps = 24
scene.render.resolution_x = scene.render.resolution_y = 64
scene.render.resolution_percentage = 100
scene.render.engine = "CYCLES"
scene.cycles.samples = 8
scene.cycles.use_denoising = False
scene.cycles.device = "GPU" if device == "GPU" else "CPU"
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = "//output/frame_####"

blend = os.path.join(out_dir, "smoke.blend")
bpy.ops.wm.save_as_mainfile(filepath=blend)
bpy.ops.file.make_paths_relative()
bpy.ops.wm.save_mainfile()
print(f"SMOKE_SCENE {blend}")
