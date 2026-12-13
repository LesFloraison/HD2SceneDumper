# HD2 Scene Dumper

本机离线 HellForge 的任务场景生成与导出工具。已适配游戏 build 25480438、HellForge SDK 20 和 Unreal Engine 5.6.1。可以从开局参数独立生成初始静态地图，也可以落地后按 **F9** 采集实际对局。两条路径均能导出可编辑的 `Scene.umap` 及依赖资源。

## HD2 Scene Studio

双击仓库根目录的 [SceneStudio.cmd](SceneStudio.cmd) 打开本机图形界面。首次使用先点右上角的齿轮，检查「环境与日志」。

- 要[验证同一局](docs/scene_studio.md#做一次同局测试)，点「启动离线游戏」，落地后按 **F9**。在「采集记录」选中本局，查看「源头数据」，点「生成并验证」。完成后可在「验证结果」里对比两张地图并渲染同机位图片。
- 要[按参数生成](docs/scene_studio.md#不启动游戏直接生成一张地图)，进入「独立生成」，选择「载入示例」或自行配置，核对「开局预览」后生成。在「任务中心」查看进度、日志和生成历史。

## 从行动输入正向生成

[独立场景生成器](docs/standalone_scene.md)从[七项行动输入](examples/seeds/20261213_020622_348.json)和本地静态资源计算布局、地形、物件与植被并导入 UE。生成阶段不启动游戏，不调用游戏生成器，也不读历史场景或过程记录。**仍依赖同版本 HD2 的静态表和原始资产**。首次准备见[配置与验证范围](docs/standalone_scene.md#配置与验证范围)。使用新的输出目录。

```powershell
.\generation_material_build.ps1
python -B generate_independent.py --seed examples/seeds/20261213_020622_348.json --context examples/contexts/20261213_020622_348.json --output build/independent/durgen --ue
python -B tests/check_independent.py build/independent/durgen
```

[原始后端请求](docs/generation_seed.md#从后端的两份请求开始)和离线战争静态数据可直接推导本例的七项输入。`--context` 是可选的领土、时钟与背景船信息，决定[日照](docs/standalone_sky.md)和[天气](docs/standalone_weather.md)。本机可直接打开[俯瞰对照](build/independent/standalone-11/same-importer/Compare.html)和[近景对照](build/independent/standalone-11/same-importer/CompareClose.html)，或运行 `.\OpenLatest.ps1 -Capture build/independent/standalone-11` 查看独立 UE 地图。

本机构建的 438 条行星记录、25 个行动配置和 28 套生态散布表均可读取。23 种正权重可达生态各有至少一张独立生成的原始场景。82 种地域与地图类型组合各通过一次布局检查，覆盖自然地貌、殖民地、超大城市、工厂和蜂巢。测试涉及终结族、机器人和光能族。难度 11 的配额仍为实验值。详见[行星与行动的限制](docs/generation_seed.md#行星和行动的组合检查)、[布局范围](docs/standalone_layout.md)及[跨地域对照](docs/standalone_scene.md#跨地域对照)。

超大城市和工厂有独立的[实验入口](docs/standalone_scene.md#超大城市和工厂实验)。本机静态表中 33 个符合条件的启用任务各通过一组布局检查。[超级地球](UE/Content/Captures/Mission_mega03_183417_732744/Scene.umap)和[赛博斯坦闪击](UE/Content/Captures/Mission_cyber03_185103_187267/Scene.umap)均通过 UE 保存和回读，尚无同局 HD2 初始地图对照。下面的静态测试配方不依赖当前战役是否开放该任务。生成器会在清单里列出未核验或有缺失的步骤。

```powershell
python -B generate_independent.py --seed examples/structured/superearth.json --experimental-structured --output build/independent/superearth --ue
python -B generate_independent.py --seed examples/structured/cyberstan_blitz.json --experimental-structured --output build/independent/cyberstan --ue
```

杜尔根三局与初始对照的高度、区域、材质、完整植被和有序子关卡精确匹配。其中一局的 UE 地图回读 441,755 个实例，按网格、矩阵、辅助标记和隐藏状态精确匹配历史 F9 中的 441,567 / 442,091 个实例（99.8815%）。其他星球的同局对照采自落地后，局部地形、植被和动态根变换有差异。尚不能保证任意对局或画面完全一致。

### 原生对照模式

若保留了行动和行星参数，可让本机离线 HD2 重新生成关卡并导入 UE。以下命令从[七项输入](examples/seeds/20261213_020622_348.json)生成 Durgen 样例，无需历史场景文件。请先退出游戏，确保已完成下方的本机安装。

```powershell
python -B generate_scene.py --seed examples/seeds/20261213_020622_348.json
```

可追加 `--reference captures/20261213_020622_348` 对照原来的 F9 记录。结果写入 `build/generation/` 与独立的 UE 地图。参见[输入字段与推导](docs/generation_seed.md)和[生成算法、验证结果及局限](docs/scene_generation.md)。本机还可打开[两张 UE 地图的同视角对照](build/generation/20261213_024126_407062/Compare.html)。此对照模式调用本机原生生成器，落地后的动态状态和日照可能不同。

## 日常使用

1. 双击 **StartOffline.cmd**。它会先启动本工作区的导出监听器，然后用本机 HellForge CLI 离线启动游戏。若已有独立监听器，则复用它。程序不会设置开机自启。
2. 正常选择星球、任务和降落点。落地后使游戏窗口处于前台，关闭 F8 编辑器，按一次 **F9**。采集时游戏会短暂停顿。每按一次生成一个独立的时间戳目录。
3. 看到模组提示 `Mission scene saved` 即可继续游玩或退出游戏。若出现 `incomplete` 或 `without terrain`，快照仍会保存，请检查报告。采集期间不要连续按键。UE 转换会在游戏进程外继续。首次遇到一个资源时需要从本机游戏文件解码，之后会复用缓存。
4. 双击 **OpenLatest.cmd**。它会找到最近一次正式任务快照，等待其导入和回读检查结束，用本机 UE 5.6 直接打开该地图。首次打开会编译着色器，可能需要数分钟。地图实例量很大，建议在退出游戏之后再打开 UE。

直接双击 `UE/SceneDumper.uproject` 会进入空场景。要手动打开，请在内容浏览器中进入 `Content/Captures/Mission_…/Scene`。每次导出保留独立版本。迁移至其他工程时，在 UE 内容浏览器中对 Scene 使用“资产操作 → 迁移”并带上依赖，单独复制 umap 会丢失引用。此工程使用 DX12、SM6。本机 UE 5.6.1 在编译地表深度着色器时会在裁剪未使用插值量的步骤中报错，因此本工程在 `UE/Config/DefaultEngine.ini` 设置了 `r.Shaders.RemoveUnusedInterpolators=0`。迁移时请核对目标工程的编译日志。首次修改这个设置会触发着色器重编译。

### 使用已有的 HellForge 启动方式

若要从 HellForge 自己的界面启动，先在本目录的 PowerShell 中运行 `./StartOffline.ps1 -WatchOnly -Hidden`。独立监听会持续到注销、重启或执行 `./StartOffline.ps1 -Stop` 为止。停止时会先处理已排队的转换。常规的 StartOffline.cmd 新建的会话监听则会在游戏退出且转换全部完成后自动结束。

未运行监听器时按 F9 仍能保存原始快照。监听器只接手启动后新建的目录。可以用下面的命令转换已有快照，参数替换为实际目录。重复转换会创建新地图，不会覆盖已编辑过的关卡。

```powershell
python export_scene.py .\captures\20261212_172732_520
.\OpenLatest.ps1 -Capture .\captures\20261212_172732_520
```

## 如何检查一次导出

- `captures/watch.log` 记录监听、排队和转换结果。使用启动器时，`captures/hellforge.log` 记录离线 CLI 输出。
- `captures/<时间戳>/scene.json` 是最后发布的快照完成标记，包含会话、相机数据、单位、资源 ID 和原始世界矩阵。时间戳取本机时间。诊断快照的 `test_only` 为真，会跳过自动导入。
- 同目录的 `height.u16`、`material.u32`、`zone.u32`、`scatter.bin`、`terrain.json` 和 `stamps.json` 保存原始地形、混合编码、区域、散布和子关卡原点。
- `nodes.json`、`nodes.bin` 和 `meshes.bin` 记录节点姿态、网格绑定、原始可见性掩码与镜头信息。用 `python mod/read_nodes.py captures/<时间戳>` 可核对数量、有效字段和根姿态。早期快照没有这些表，读取结果为 `null`。采集模组 0.2.0 起会在 `scene.json` 写入 `mod_version`，校验父节点编号，并为部分缺少直接图指针的静态物件补充绑定。
- `environment.json` 和 `water.json` 记录可读的环境组件、水位与读取状态。成功取得局部水图时另有 `water_height.u16`。新版会在任务生成期间尝试预读，仅在同一世界、场景、配置和关卡签名匹配时复用。现场有效读数优先。
- `report.json` 记录最新一次转换。正常情况下状态从 `queued`、`decoding`、`checking`、`importing`、`verifying` 进入 `verified_import`。可以用 `./OpenLatest.ps1 -Check -Wait` 只看状态。失败时查看 `export.log`、`conversion.log` 和这次转换子目录中的 `import.log`、`verify.log`。
- `check.json` 对照原始快照和转换输入，检查实例矩阵、骨骼烘焙、地形权重、散布范围与高度。可用 `python check_capture.py .\captures\<时间戳>` 重做。第二个 UE 进程从已保存地图回读实例矩阵、原始网格的顶点、法线、UV0、三角形、材质槽和绑定、子关卡锚点、Landscape 高度、混合图、地表纹理数组、隐藏行及相机和环境参数。每个正式转换子目录另有自己版本的报告。
- 以上两次 UE 运行使用 `-nullrhi -NoShaderCompile`。渲染检查需要额外运行下面的 `Preview.ps1`。该脚本会拒绝黑屏、着色器编译失败和报告错误的视口。旧版导入器在 20 层地表上曾超过 SM6 的 64 个资源槽限制。用新版重新转换此类快照可以生成采用纹理数组的新地图。
- `verified_import` 只说明已准备的数据完成了存盘与回读。请同时看 `missing_capture_data`、`snapshot_check_issues`、`unmapped`、`asset_errors`、`unresolved_layers`、`unverified_layers`、`materials_without_albedo`、`approximated_materials` 以及 `uv_repairs`。材质统计按可见网格材质槽计数。未绑定底色贴图的槽也可能使用原始常量色。

### 在编辑器中生成检查图

如需从特定视角检查已生成的地图，可用下面的命令单独启动一个不显示窗口的 UE 编辑器。它会等待着色器编译，读取实际透视视口并退出。坐标使用 UE 轴向、单位为米，角度使用度。图片保存于这次转换的子目录，不会重新保存地图。示例位置对应本次测试的机场区域。

```powershell
.\Preview.ps1 -Capture .\captures\20261212_172732_520 -X -186 -Y -371 -Z 110 -Pitch -27 -Yaw 36 -Name Airport
.\Preview.ps1 -Capture .\captures\20261212_172732_520 -CapturedView -Name Camera
.\Preview.ps1 -Capture .\captures\20261212_193633_479 -CapturedView -Name Camera
.\Preview.ps1 -Capture .\captures\20261212_193633_479 -X 0 -Y 0 -Z 2090 -Pitch -90 -Yaw 0 -NoFog -Name OverviewClear
```

有后备缓冲宽高比时，`-CapturedView` 会按该比例在编辑器视口内居中取景。`-NoFog` 只关闭检查视口的高度雾。本机样例见 [沿海任务检查报告](captures/20261212_193633_479/Mission_20261212_193633_479_202957_539822/Validation.md) 和 [终结族苔原任务检查报告](captures/20261212_212823_395/Mission_20261212_212823_395_223052_319200/Validation.md)。

## 光能族 Icy Glaciers 本机样例

打开 [同机位对照](captures/20261212_232744_197/Mission_20261212_232744_197_013233_566362/Compare.html) 可切换游戏原图、修复前后 UE 画面、平台和全图。另见 [核查记录](captures/20261212_232744_197/Mission_20261212_232744_197_013233_566362/Validation.md)。本机验证素材和生成的 UE 内容不随 Git 分发。

用 `python -B tools/check_camera.py <转换子目录>` 复算截图差异。将游戏原图、同机位旧版和新版 UE 预览分别命名为 `Game.png`、`BeforeCamera.png` 和 `Camera.png`。可选的 `CameraRegions.json` 用归一化的左、上、右、下坐标指定矩形区域，默认使用整帧。结果写在 `CameraCheck.json`，包含三张图的 SHA-256 和每个区域的 RGB 平均绝对差。这个数只反映当前画面，不能用于推断整张地图的还原比例。

- 地表雪层读取当局 Snow Control 和 Snow Resources，区分扰动雪、新雪、风吹雪和压实雪。第 9 层位移图缺失时使用 128/255 中性高度，保留其他层的真实高度混合。查看 `terrain_blend.neutral_height_layers` 和 `source_displacement_textures`。雪丛用各自的 PNRB 切片和闪烁图。
- 冰川岩石按实际覆盖材质、朝向、凹陷和环境雪层重建。四区锚点与资源表都匹配时，按区域混合权重和雪量属性估计 512² 雪量图，见 `snow_zone`。原 GPU 贴图、运行时印迹及每次绘制的着色器选择未采集。平台使用独立的覆盖色和法线图。白天的环境光、大气、雾色和后期映射按同机位截图校准，见 `lighting.sky_colors_preview`，原始环境值保留在 `environment`。
- 光能族五层材质、平台灯发光图和两类额外贴花均按识别到的材质及贴图启用。护盾、天气片和遮罩等效果载体若直接显示会变成不透明几何，现保留在 `Hidden helpers`。未重建实际动态特效和实例随机相位。
- 缺少完整水面高度图时，若区域锚点、水位与排水范围都通过核对，可用 `boundary_connected_preview` 重建与地图边界相连的水面，排除内陆洼地。独立水池仍使用现场网格。索引 `water.evidence.arctic_boundary` 记录推断依据。
- `check.json` 仍报告双精度双线性采样偏差。超过 1 毫米的点只有在游戏单精度算法重放的高度和上方向都逐项相等时才排除误报。散布实例保留现场坐标，不贴合 UE 三角面重新摆放。

## 关卡内容与已知差异

- **地形**。游戏坐标按 `(X, -Y, Z) × 100` 转成 UE 厘米。原始 16 位网格保留全部高度采样，正边为满足 Landscape 分块而补齐，并用可见性遮罩裁去。地形总宽 2048 米。UE 三角剖分、远景 LOD 与散布回调使用的双线性高度存在局部差异，实例保留采集坐标。
- **地表**。每个纹素解出最多三路材质及权重，按槽合并为无损 RGBA 掩码，用实际装载的 projector 表寻找底色、NAR 和位移贴图。按原分辨率和贴图用途建立 Texture2DArray。对已核实的着色器，使用每米 0.1875 次平铺并翻转 V。若所有活动层均有相应资源，则用权重最高的三层、材质高度、随机旋转和原始锐化参数重建混合过渡。缺少必要资源时保留权重混合。查看 `terrain_arrays`、`terrain_blend` 和 `terrain_shading` 确认分支。原游戏的细分位移、同权层选择、远景过滤、逐帧调色仍有差异。两条北极冰面绑定只有小地图替代图。
- **POI 与物件**。导入主世界中具有网格和有效姿态的单位，按资源、部件姿态和显隐集合生成 Instanced Static Mesh。使用世界矩阵并保留非均匀缩放。子关卡原点列在 `Stamp origins`，只用作定位。原始记录中 `unit.level` 对应 `stamps.json` 的 `world_index + 1`，0 表示没有关联。未重建游戏逻辑或全部碰撞。
- **姿态与显隐**。部件名称、材质槽、几何和节点证据相符时，先消去磁盘绑定姿态，再应用现场世界姿态。无法确定时保留根矩阵。对有完整权重和姿态证据的单实例蒙皮部件，按现场骨骼静态烘焙并在世界坐标复核。没有完整布料模拟或运行时动画。明确读到掩码 0 且映射唯一的部件另放在 `Hidden by mission`，缺失的字节不当作 0。辅助标记、投影盒、特效载体和已识别的重复展示模型保留在 `Hidden helpers`。可在大纲中检查隐藏内容。掩码不提供最终 GPU 绘制、LOD 或所有破坏状态的证明。分别查看 `rigid_parts`、`skin_baking`、`masked_instances` 和 `preview_hidden_parts`。
- **网格属性**。保留源顶点色和至多四套 UV。岩石保留 UV0，UE 通道 1 至 3 供局部三平面投影使用，额外的原始 UV 从通道 4 起依次存放。切线方向经正交化，副切线符号根据模型和 UV 导数推算。缺失的切线按 UV 或稳定正交轴补齐。有冲突的顶点选取面积和 UV 条件更好的相邻三角形。缺少可靠符号依据时取 +1，统计见 `tangents`。
- **植被与散布**。按快照中的区域、地形、分布规则和物种，用该版本的原生单元格回调重算程序化实例，另读静态树。输出为静态网格实例，包含草、灌木、树和小石块。已识别的 SpeedTree 资源单独解码半八面体法线与次表面强度，透光叶片使用 UE 双面植被材质。未读取渲染器逐帧剔除、风动、踩踏、破坏和全部静态占位交互。检查种类计数时留意 `missing_species` 和 `saturated_cells`。
- **模型材质**。保留能识别的 PBR 贴图、透明裁剪和部分固定自发光。部分 LUT、围栏、墙面等为近似。岩石根据任务投影器选择星球材质参数和三层纹理数组，在模型局部空间重建三平面投影、遮罩混合、法线、粗糙度和遮蔽。远山另混合地表和细节。已识别的殖民建筑饰面和平台按各自的材质表、表面数据和世界坐标投影。部分着色器变体、污渍和分级处理尚有差异。报告中的 `unresolved_rocks`、`short_rock_arrays` 或 `rock_array_fallbacks` 会标出缺失或回退。
- **贴花**。转换子目录的 `decals.json` 列出子关卡及嵌套预制件中的材质覆盖项。先按位置、旋转、缩放匹配。对叠放或随地面倾斜的盒子，另用现场单位标识、原始记录和空间位置交叉核对。使用现场姿态，原始投影盒保留在辅助物件中。按图集参数截取有效区域，能解析且有可见覆盖的底色和透明度另建为 `Decals` 下的投影贴花。原始模型局部 Y 是深度方向，局部 X、−Z 映射到贴图 U、V。遇到轻微剪切时，只有投影盒八角最大偏差不超过 1 毫米才允许近似正交化。查看 `decals.projected_in_ue`、`projection_corner_errors_mm`、`rejected_poses` 和 `missing_or_empty_materials`。运行时材质替换、角度及深度淡化、视差、表面反射和法线仍未核实。
- **建筑色表**。已支持殖民地饰面、道具及部分建筑主体的两层表面数据和八行参数。主体的 32 列调色板保留在地图中。无法核实实例选列时，预览在每行内取线性平均色，数量见 `averaged_palette_slots`。部分二次 UV 贴花、污渍及天气变化仍缺失。
- **水域**。查看 `water.method`。有局部水面高度图时按原始取样生成分区网格，保留无水区域（`captured_height_grid`）。缺图时可用已核实的沿海水位（`flat_coastal_preview`）。若存在更高的局部水位，只有区域、现场、缓存和远景水位一致，低地连通，没有更低的有效区域水位，且已知排水范围都高于水面时，才单独生成区域基础水面（`regional_base_preview`）。独立水塘使用现场网格和高度，也可单独生成水材质（`pond_only_preview`）。水色与透明度近似换算为吸收和散射参数，波纹为静态贴图。
- **环境与镜头**。用现场主光和太阳几何交叉验证方向。两者分离时，另核对大气光、太阳方向、光晕轴的角平分关系。场景已有核实的自发光太阳球时关闭 UE 的额外日盘。证据足够时导入相对光色、太阳视直径、大气散射和动态雾层参数。绝对照度、雾的最终混合、云层、动态天气、湿润、粒子和后期仍未完整复现。Captured view 保留最近渲染姿态。唯一透视相机只差至多 5 毫米和 0.1° 时，可借用其垂直视野。排除了远处正交相机时报告标记为 `nearby_unique_perspective`。后备缓冲宽高比与游戏最终屏幕裁切是否一致尚未核实。

## 构建与维护

本机已经安装。重新构建前退出游戏并关闭此 UE 工程。需要本机 Visual Studio C++ x64 构建工具、UE 5.6、Python 3.10 或更新版本、NumPy、Pillow，以及 Filediver v0.7.74。路径在 `Install.ps1` 中提供本机默认值，也可通过 `-HellForge`、`-Filediver`、`-Engine`、`-Python` 指定。安装只部署本工具自己的模组目录，并写出本机 `settings.json`。不要在游戏运行时修改模组目录。

```powershell
python -m pip install -r requirements.txt
.\Install.ps1
python -m unittest discover -s tests -v
python smoke.py
python -B tests/ground_arrays.py
.\Preview.ps1 -Capture .cache/ground-arrays -Test -CapturedView
```

最后两条命令为本机 20 层地表回归测试，依赖留存的转换输入。原生采集代码在 `mod/`，外部监听在 `watch.py`，资源转换、场景生成和核查由 `export_scene.py` 等脚本处理。UE 导入器在 `UE/Source/SceneDumper/ImportSceneCommandlet.cpp`。游戏版本不匹配时模组会拒绝初始化。仅用于本机提供的离线资源。

岩石配置表 `rock_params.json` 和 `rock_overrides.json` 已随项目提供。开发者可在本机用 `python -B tools/generate_rock_tables.py --check` 重新核对。该开发工具另需本机相邻分析目录，日常导出无需重新生成表。

要停用时，退出离线游戏，在 HellForge 的模组界面关闭 HD2 Scene Dumper。若有独立监听器，执行 `./StartOffline.ps1 -Stop`。已有快照和地图不会被删除。
