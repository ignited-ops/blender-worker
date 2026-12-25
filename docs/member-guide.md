# 成员指南

你只需要在自己的 MacBook 上装好 Blender。不需要安装 FFmpeg 或 Flamenco。

下文的 `<中转地址>` 向管理员索取，形如 `http://render-relay.example.internal:8080`。

## 一次性配置

1. 确认 Blender 的主次版本和 Mac Studio 一致。可以运行自检自动比较：

```bash
scripts/doctor.sh member <中转地址>
```

2. 连接公司内网或 VPN，用浏览器打开 `<中转地址>`，应当能看到 Flamenco 面板。
3. 点击面板右上角的链接，下载 Flamenco 的 Blender 插件。
4. 在 Blender 里打开“编辑 → 偏好设置 → 插件”，选择从磁盘安装，选中刚下载的文件并启用。
5. 在插件设置的 Manager URL 里填 `<中转地址>`，点击检查按钮，显示已连接即可。

## 提交渲染

### 提交前检查

1. 保存 `.blend` 文件。
2. 执行“文件 → 外部数据 → Report Missing Files”，确认没有丢失的贴图或素材。
3. 执行“文件 → 外部数据 → Make Paths Relative”，再保存一次。
4. 布料、流体、粒子等模拟先烘焙，缓存和项目放在一起。
5. 使用 Cycles 时，把渲染设备设为“GPU 计算”。
6. 输出格式用 PNG 或 OpenEXR 等图片格式，不要直接输出视频。预览视频由 Mac Studio 自动合成。

以上各项可以用脚本一次检查完：

```bash
/Applications/Blender.app/Contents/MacOS/Blender -b 你的文件.blend --python blender/preflight.py
```

### 提交

1. 在“输出”属性里找到 Flamenco 面板，点击 Fetch Job Types。
2. 任务类型选择 Simple Blender Render。
3. 填写设置：

| 设置 | 怎么填 |
|---|---|
| Frames | 要渲染的帧范围，例如 `1-240`。第一次提交先用 `1-3` 试渲 |
| Chunk Size | 每组渲染多少帧，建议先用 10 |
| Render Output Root | `/Users/Shared/flamenco/renders/你的名字`。这是 Mac Studio 上的路径，不要填自己的桌面 |
| Priority | 一般保持默认，急活再调高，并提前和其他人说一声 |

4. 点击 Submit to Flamenco，等待文件上传完成。
5. 上传完成后就可以合上 MacBook。

进度、日志和最近渲染的画面都可以在 `<中转地址>` 的面板上查看。需要停止时，在面板上取消自己的任务。

首次提交一个项目时要上传全部素材，会比较慢。之后再提交同一个项目，只上传改过的文件。

## 取回成片

渲染结果保存在 Mac Studio 上，不会自动传回 MacBook。

**用浏览器**：打开 `<中转地址>/_renders/`，进入自己的目录，点击文件下载，或者点“打包下载当前目录”。

**用脚本**：适合文件多或网络不稳定的时候，中断后重新运行会从断点继续。

只取视频：

```bash
scripts/fetch-renders.sh <中转地址> 你的名字 ~/Desktop/renders --video-only
```

取全部文件，包括图片序列：

```bash
scripts/fetch-renders.sh <中转地址> 你的名字 ~/Desktop/renders
```

取回后检查首帧、中间帧和末帧，确认贴图、材质和物体位置都正确。

自动合成的视频用于预览。交付有画质或格式要求时，请取回图片序列重新编码。

Mac Studio 的空间是共用的，渲染结果默认保留 30 天后自动清理，重要成片请及时取回并另行归档。

## 常见问题

| 现象 | 先检查什么 |
|---|---|
| 打不开面板 | 是否连着内网或 VPN；运行 `scripts/doctor.sh member <中转地址>` |
| 页面显示“渲染机当前没有连接到中转服务器” | Mac Studio 关机或离线，联系管理员 |
| 任务一直排队 | 前面是否有其他任务；面板里的 Worker 是否在线 |
| 贴图丢失或变成紫色 | 重新做一遍提交前检查，再次提交 |
| 渲染特别慢 | 场景是否设为“GPU 计算” |
| 没有生成预览视频 | 输出格式是否为图片格式 |
| 找不到渲染结果 | Render Output Root 是否填了 `/Users/Shared/flamenco/renders/你的名字` |

仍然无法解决时，把任务名称、面板上的日志和截图发给管理员。

## 注意

成员之间能看到并操作彼此的任务，请只取消自己的任务。Mac Studio 会执行 `.blend` 文件里自带的脚本，不要提交来源不明的文件。
