# PSD 底图与可编辑数据

原始文件位于项目根目录 `地图.psd`。转换脚本只读源文件，不另存、合并或修改 PSD。

本次源文件实际为 **10240 × 10240、RGB、8 bit、3 通道**，含 `sRGB IEC61966-2.1` ICC 配置。共 **273 个实际图层**：4 个组、7 个像素图层、130 个形状图层、132 个文字图层。132 个文字层均在有效可见状态，其中 **130 个含非空文字**；`psd-574` 和 `psd-779` 是空文本图层，不能当作建筑标签。四个组为 `內城`、`外城`、`中城`、`域外`。

## 重建资源

在项目根目录执行（Windows PowerShell）：

```powershell
python -m pip install --target map-site/.python-deps -r map-site/scripts/requirements-map.txt
python map-site/scripts/convert_map.py
```

默认选择项目根目录内修改时间最新的 `.psd`；也可显式指定：

```powershell
python map-site/scripts/convert_map.py --source "地图.psd"
python map-site/scripts/convert_map.py --inspect-only
python map-site/scripts/convert_map.py --verify-only
```

脚本通过文件路径定位项目，支持从其他工作目录调用。依赖安装在本项目私有 `.python-deps/` 内。`psd-tools` 用于读取结构与文字；Pillow 直接读取 **Photoshop 保存的内嵌 merged composite**。脚本不调用重新合成图层的 `psd.composite()`，避免平台字体、图层效果和混合算法差异。

转换会先验证输入为 8 位 RGB，再写出以下资源：

| 输出 | 用途 |
| --- | --- |
| `data/psd-layers.json` | 所有图层及文字层的原始名称、文字、图层 ID、组路径、像素 bbox、有效可见性 |
| `data/map.json` | 地图尺寸、瓦片格式、层级、每级行列、源文件指纹与渲染说明 |
| `public/tiles/{level}/{x}_{y}.png` | 512 像素、无边缘重叠、无损 PNG 分级瓦片 |
| `public/map-preview.png` | 2048 × 2048 概览，用于首次显示或原图对照 |
| `sources/psd-source.json` | 源文件大小、时间、SHA-256、转换软件版本 |
| `sources/map-source.icc` | 源 PSD 内嵌 ICC 原字节 |
| `sources/map-pixel-verification.json` | 原生分辨率逐像素验证结果 |
| `sources/independent-decoder-verification.json` | 本次使用 Pillow 与 psd-tools 两个解码器读取合成图的全图对照证据 |
| `sources/resource-structure-verification.json` | 本次全部瓦片尺寸、文件完整性及图层 ID 唯一性检查证据 |

当前瓦片层级为 0–14，共 548 张 PNG，总大小约 8.65 MB。14 级为 10240 × 10240 的原生像素，20 × 20、共 400 张。13 级为 5120 × 5120，以此减半，低级尺寸向上取整。每一级都直接从原合成图采样，避免多次缩图的累积模糊。低级使用 Lanczos；**最高级没有缩放与有损压缩**。每张 PNG 保留原 sRGB 配置。

转换结束前，脚本会重新打开全部 400 张最高级瓦片，与其原 PSD 对应像素逐项比较；还会重新计算 PSD SHA-256，确认源文件未变。本次验证为 400 张通过、0 像素差异。`--verify-only` 可独立重做这一验证。

本次另用 psd-tools 的 `topil(apply_icc=False)` 读取内嵌合成图，与 Pillow PSD 解码结果全图比较，同样为 0 像素差异。全部 548 张 PNG 的尺寸及可解码性也已通过独立检查。这两份额外验收证据记录本次转换，不由普通转换命令自动更新；应根据其 `sourceSha256` 判断是否对应当前源文件。

## 图层位置与建筑热点

所有坐标以 PSD 文档像素为单位，左上为 `(0, 0)`。`bbox` 为 `[left, top, right, bottom]`。文字层坐标是标签的位置，不自动等同于建筑的完整轮廓。建筑匹配需要同时核对名称、所属组、邻近形状层与原图；无法确定的条目应留为待校准，不能填入推测坐标。

`id` 使用 PSD `layerId`，如 `psd-314`；可用于建筑数据的定位证据。图层顺序、组路径和原始文字一并保留，避免依赖简繁转换或模糊名称匹配。`effectiveVisible` 同时考虑父组可见性以及零不透明度。

## 哪些内容由谁维护

- **底图**保留原 PSD 的道路、河流、建筑示意形状及已有名称。网站使用原图已有名称时不重复绘制同名标注。
- **建筑 JSON**维护稳定业务 ID、介绍、图片、区域、坐标、定位证据、显示状态等。这些内容与 PNG、PSD 和渲染代码分开；改介绍、图片、热点、显示状态无需重新生成底图。
- **网站覆盖层**可绘制新增标注、游戏进度、建筑状态、可点击热点等。新增且原图没有的名称可由覆盖层显示；原图已有名称应将额外名称显示关闭。
- **底图本身的视觉变化**（例如永久移除或移动已画在 PSD 内的建筑/名称、改河道）需要修改源 PSD 后重新运行转换。隐藏某个热点不会擦除 PSD 上原有的文字或建筑。转换流程不会把将来可变的建筑介绍与状态再烘焙进底图。

浏览器只需加载当前视野及当前缩放级别的少量瓦片，不应同时解码全部 10240 × 10240 的合成图。原生分辨率以上的放大只能放大现有像素，不能增加 PSD 原本没有的细节。

重新转换时建议关闭本地预览服务器，待转换和像素验证完成后再启动；更新后的地图清单应与同次生成的瓦片一起发布，避免进行中读取到混合版本。
