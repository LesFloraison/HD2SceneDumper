# HD2 Scene Dumper

本机离线 HellForge 的任务场景生成与导出工具。已适配游戏 build 25480438、HellForge SDK 20 和 Unreal Engine 5.6.1。可以从开局参数独立生成初始静态地图，也可以落地后按 **F9** 采集实际对局。两条路径均能导出可编辑的 `Scene.umap` 及依赖资源。

**游戏内场景追踪**。从模组 0.4.0 起，双击 [StartOffline.cmd](StartOffline.cmd) 进入离线单人舰桥，左下角会显示当前阶段、生成步骤和本局数据。**F6** 翻页，**F5** 回看阶段，**Ctrl+F5** 回看生成步骤，**Shift+F5** 返回实时，**Ctrl+F6** 换边，**F7** 显隐。详见[面板与数据来源](docs/overlay.md)。

**F9 会同时记录光照和天气。** 模组还会尝试在本地保存一张游戏窗口参考图，可能包含面板、HUD、玩家名或聊天。需要干净的参考图时可先按 **F7** 隐藏面板。导入器在 UE 重建主光、天光、云雾、局部灯和调色，有合适的参考图时再做同机位校准。启动前设置 `HD2_SCENE_SKIP_REFERENCE=1` 可关闭截图和校准。已有安装请运行 `Setup.cmd` 更新模组和导入器。详见[现场光照还原](docs/rendering_alignment.md)。

要恢复随地形变化的天气雾和可识别的卫星环带，F9 导入还需要同版本静态配置和能关联到本局的开局记录。独立生成请在工作台填写「天空和时钟上下文」，或传入 `--context`。缺少时钟时只提供预览光照。

**表面风化**。F9 和独立生成共用星球材质替换、苔藓与沙尘覆盖、积污、地表和积雪处理。已导出的地图保留原材质，重新导入快照可生成新版本。调试开关、诊断字段及动态状态限制见 [Weathering](docs/weathering.md)。

## 新机安装

**先运行 [Setup.cmd](Setup.cmd)，安装完成后用 [SceneStudio.cmd](SceneStudio.cmd) 打开工作台。** 首次打开工作台时若没有本机配置，也会进入安装向导。接手项目的 agent 可直接看[命令行部署](#命令行部署)和[首次验收](#首次验收)。

### 准备清单

| 准备项 | 要求 |
|---|---|
| Windows x64 | Windows PowerShell 5.1，Edge 或 Chrome。工作目录需要可写，建议放在本地 SSD。 |
| HellForge 0.5 Beta 与完整游戏 | 核对 `app/engine.json` 的 build 为 `25480438`，`app/sdk/hellforge_mod.h` 的 SDK 为 20。保留 `app/cli`、`game/data` 等原始目录结构。 |
| UE 5.6.1 | 支持指定源码引擎根目录。先按该引擎的流程构建 Win64 Development Editor 和 ShaderCompileWorker。安装器会编译本项目的 Editor 模块。 |
| Visual Studio 2022 | 安装 C++ 游戏开发或对应构建工具，含 MSVC x64、Windows SDK、`vswhere.exe`。地形工具使用 D3D11 硬件，UE 打开和渲染地图使用 DX12、SM6。 |
| [Python x64](https://www.python.org/downloads/windows/) | 3.11 起，推荐 3.13。安装时启用 PATH 或 Python Launcher。需要 NumPy ≥ 1.25、Pillow ≥ 10，安装器会检查并补齐。 |
| [Filediver CLI](https://github.com/xypwn/filediver/releases) | 使用 v0.7.74 Windows x64 命令行版，保留同包的 `ffmpeg.exe`。可将目录放到 `tools/filediver-cli/`，也可以在向导中指定路径。 |
| 独立生成静态包 | 完整安装需要下文的 ZIP 或已校验的 `build/independent-config/`。只做 F9 采集和 UE 导入可跳过。 |

**定制引擎**请选含 `Engine` 子目录的根目录，如 `E:\UE56-Custom`。先确认 `Engine\Binaries\Win64` 下有 `UnrealEditor.exe` 和 `UnrealEditor-Cmd.exe`。首次部署或切换引擎时重新编译，避免复制其他机器的 `UE/Binaries` 和 `UE/Intermediate`。同为 5.6.1 也可能有不同的 BuildId。工作台会按配置的路径启动 UE，双击 `.uproject` 可能打开另一套关联引擎。

### 从已有电脑迁移静态数据

在新电脑上克隆或拉取含 `Setup.cmd` 的完整项目。Git 中没有游戏资源和本机设置。若已拿到 `HD2SceneStudio-25480438-static.zip`，将它放到**新项目根目录**，无需手动解压。若没有，在能正常独立生成的旧电脑上获取本版代码，进入仓库根目录运行以下命令。输出文件已存在时请换一个新文件名。

```powershell
python -B studio_bundle.py check
python -B studio_bundle.py pack --output .\HD2SceneStudio-25480438-static.zip
```

打包工具只收录 875 项生成数据和最多 6 项界面名称数据。它校验 19 张生成表、847 个原始关卡和 3 张组件表的 SHA-256，另核对任务和生态规则。安装时会检查 ZIP 与现有文件是否冲突，跳过内容相同的文件，遇到冲突会停止。只在自己的同版本离线环境间迁移，勿提交静态包、游戏资源、日志和历史地图。没有可用旧环境时，先做仅采集安装，再参考[静态表与关卡](docs/standalone_layout.md#本机复算)和[行动与群系规则](docs/standalone_scene.md#配置与验证范围)准备同版本的原始导出。

### 双击安装

1. 退出游戏和 HellForge 会话，关闭本项目的 UE 编辑器和工作台。双击 `Setup.cmd`，选择 **1 完整安装** 或 **2 仅 F9 采集及 UE 导入**。
2. 核对 HellForge、UE、Filediver 和静态包路径。可拖入目录或文件，按回车接受建议值。预检通过后确认安装。安装器优先复用已有 Python 依赖。缺包时会在 `build/studio-venv` 创建或复用项目环境，并通过 pip 安装 [requirements.txt](requirements.txt)。这一步需要可用的包源。
3. 等待 F9 模组及原生测试、完整模式下的四个 GPU 工具、`SceneDumperEditor` 构建完成。安装器将模组部署到 `HellForge\mods\hd2-scene-dumper` 并启用，写入当前项目的 `captures` 路径，最后保存本机 `settings.json`。同一份 HellForge 在不同项目间切换时，F9 会写到最后一次部署的项目。
4. 安装成功后双击 `SceneStudio.cmd`，点右上角齿轮查看「环境与日志」。仅采集模式可忽略独立生成静态数据和 GPU 工具提示。以后补齐静态包，重新运行完整安装即可。

### 命令行部署

在仓库根目录用 PowerShell 执行。路径替换为目标机实际值。`-Preflight` 检查新机条件，`-CheckOnly` 核对已保存的安装，两者都不会安装依赖、编译、启用模组或启动游戏和 UE。**已安装环境先执行 `.\Setup.cmd -CheckOnly`，通过后即可直接使用。**

```powershell
$install = @{
    HellForge  = 'D:\Games\HellForge'
    Engine     = 'E:\UE56-Custom'
    Filediver  = 'D:\Tools\filediver-cli\filediver.exe'
    StaticPack = "$PWD\HD2SceneStudio-25480438-static.zip"
}
.\Install.ps1 @install -Preflight
# 预检通过后执行安装，再检查安装结果
.\Install.ps1 @install
.\Install.ps1 -CheckOnly
```

- 如果本机 PowerShell 策略限制直接调用 `.ps1`，可用 `.\Setup.cmd -Preflight -HellForge "D:\Games\HellForge" -Engine "E:\UE56-Custom" -Filediver "D:\Tools\filediver-cli"`。它接收相同参数，去掉 `-Preflight` 即执行安装。安装或检查失败会返回非零退出码。
- 仅采集时移除 `StaticPack` 参数，预检、安装和检查均加 `-CaptureOnly`。标准包放在仓库根或 `build/deployment` 时可省略 `-StaticPack`。已有完整配置时优先复用，显式传包可检查并补齐缺失文件。
- `-Python 'C:\...\python.exe'` 可指定 64 位解释器。离线环境可提前装好依赖并加 `-NoPip`，缺包时直接报错。`-SkipBuild` 只适用于已经针对当前引擎编译好模组、UE 导入器及所需 GPU 工具的工作区。
- 安装后读取 `settings.json` 的 `python` 路径运行其他脚本。下文示例中的 `python` 均指这个解释器。配置含绝对路径，换电脑时用安装器重新生成。

### 首次验收

1. **独立生成**。打开工作台，依次选择「独立生成」→「载入示例」→「仅生成原始场景文件」→「开始生成」。应看到德尔根、D8、任务种子 `596813972`。此步无需启动游戏或 UE。也可让 agent 用下面的命令生成并对照项目基准。
2. **UE 联调**。用同一示例选择「生成场景并导入 UE、保存及回读」，完成后打开独立地图。尤其要在定制引擎中查看材质和着色器日志。回读通过只验证保存的地图与导入作业相符。
3. **F9 采集**。点「启动离线游戏」，进入任务并落地后按 **F9**。看到 `Mission scene saved` 后，在「采集记录」核对本局时间、地形图和导入状态。仅采集安装从这步开始。
4. **同局验证**。完整安装下选中本局，打开「源头数据」，再点「生成并验证」。工具使用日志中的原始 F3FB 和本局植被密度，另建地图并比较。任务中心的「有差异」表示对比已完成。快照缺失或落地后发生的场景变化也会影响结果。详见[工作台使用指南](docs/scene_studio.md)。

```powershell
$py = (Get-Content .\settings.json -Raw -Encoding UTF8 | ConvertFrom-Json).python
$out = "build/independent/first-run-$(Get-Date -Format yyyyMMdd-HHmmss)"
& $py -B generate_independent.py --seed examples/seeds/20261213_020622_348.json --output $out
if ($LASTEXITCODE -eq 0) { & $py -B tests/check_independent.py $out }
```

## 从行动输入正向生成

[独立场景生成器](docs/standalone_scene.md)从[七项行动输入](examples/seeds/20261213_020622_348.json)和本地静态资源计算布局、地形、物件与植被并导入 UE。生成阶段不启动游戏，不调用游戏生成器，也不读历史场景或过程记录。**仍依赖同版本 HD2 的静态表和原始资产**。首次安装见[新机安装](#新机安装)，资源范围见[配置与验证范围](docs/standalone_scene.md#配置与验证范围)。使用新的输出目录。

```powershell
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

若保留了行动和行星参数，可让本机离线 HD2 重新生成关卡并导入 UE。以下命令从[七项输入](examples/seeds/20261213_020622_348.json)生成 Durgen 样例，无需历史场景文件。请先退出游戏，确保已完成[新机安装](#新机安装)。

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
- `report.json` 记录最新一次转换。正常情况下状态从 `queued`、`decoding`、`checking`、`importing`，经过可选的 `matching_reference`，再由 `verifying` 进入 `verified_import`。可以用 `./OpenLatest.ps1 -Check -Wait` 只看状态。失败时查看 `export.log`、`conversion.log` 和这次转换子目录中的 `import.log`、`verify.log`。
- `check.json` 对照原始快照和转换输入，检查实例矩阵、骨骼烘焙、地形权重、散布范围与高度。可用 `python check_capture.py .\captures\<时间戳>` 重做。第二个 UE 进程从已保存地图回读实例矩阵、原始网格的顶点、法线、UV0、三角形、材质槽和绑定、子关卡锚点、Landscape 高度、混合图、地表纹理数组、隐藏行及相机和环境参数。每个正式转换子目录另有自己版本的报告。
- 地图导入和回读使用 `-nullrhi -NoShaderCompile`。另有可用的 `Game.png` 和镜头数据时，校准会启动离屏 UE 编辑器，使用 GPU 编译着色器和试渲。查看 `lighting.reference` 了解是否应用。用下面的 `Preview.ps1` 可单独核查存盘后的画面，脚本会拒绝黑屏、着色器编译失败和报告错误的视口。
- `verified_import` 只说明已准备的数据完成了存盘与回读。请同时看 `missing_capture_data`、`snapshot_check_issues`、`unmapped`、`asset_errors`、`unresolved_layers`、`unverified_layers`、`materials_without_albedo`、`approximated_materials` 以及 `uv_repairs`。材质统计按可见网格材质槽计数。未绑定底色贴图的槽也可能使用原始常量色。

### 在编辑器中生成检查图

如需从特定视角检查已生成的地图，可用下面的命令单独启动一个不显示窗口的 UE 编辑器。它会等待着色器编译，读取实际透视视口并退出。坐标使用 UE 轴向、单位为米，角度使用度。图片保存于这次转换的子目录，不会重新保存地图。示例位置对应本次测试的机场区域。

```powershell
.\Preview.ps1 -Capture .\captures\20261212_172732_520 -X -186 -Y -371 -Z 110 -Pitch -27 -Yaw 36 -Name Airport
.\Preview.ps1 -Capture .\captures\20261212_172732_520 -CapturedView -Name Camera
.\Preview.ps1 -Capture .\captures\20261212_193633_479 -CapturedView -Name Camera
.\Preview.ps1 -Capture .\captures\20261212_193633_479 -X 0 -Y 0 -Z 2090 -Pitch -90 -Yaw 0 -NoFog -Name OverviewClear
```

有后备缓冲宽高比时，`-CapturedView` 会按该比例在编辑器视口内居中取景。`-NoFog` 会在检查视口中关闭高度雾和贴地雾后期，保留存盘地图。本机样例见 [沿海任务检查报告](captures/20261212_193633_479/Mission_20261212_193633_479_202957_539822/Validation.md) 和 [终结族苔原任务检查报告](captures/20261212_212823_395/Mission_20261212_212823_395_223052_319200/Validation.md)。

## 光能族 Icy Glaciers 本机样例

打开 [同机位对照](captures/20261212_232744_197/Mission_20261212_232744_197_013233_566362/Compare.html) 可切换游戏原图、修复前后 UE 画面、平台和全图。另见 [核查记录](captures/20261212_232744_197/Mission_20261212_232744_197_013233_566362/Validation.md)。本机验证素材和生成的 UE 内容不随 Git 分发。

用 `python -B tools/check_camera.py <转换子目录>` 复算截图差异。将游戏原图、同机位旧版和新版 UE 预览分别命名为 `Game.png`、`BeforeCamera.png` 和 `Camera.png`。可选的 `CameraRegions.json` 用归一化的左、上、右、下坐标指定矩形区域，默认使用整帧。结果写在 `CameraCheck.json`，包含三张图的 SHA-256 和每个区域的 RGB 平均绝对差。这个数只反映当前画面，不能用于推断整张地图的还原比例。

- 地表雪层读取当局 Snow Control 和 Snow Resources，区分扰动雪、新雪、风吹雪和压实雪。第 9 层位移图缺失时使用 128/255 中性高度，保留其他层的真实高度混合。查看 `terrain_blend.neutral_height_layers` 和 `source_displacement_textures`。雪丛用各自的 PNRB 切片和闪烁图。
- 冰川岩石按实际覆盖材质、朝向、凹陷和环境雪层重建。版本匹配的区域表或经过关卡锚点校验的映射可用于估算 512² 区域权重，见 `terrain_weathering.masks.zone`。原 GPU 贴图、运行时印迹及每次绘制的着色器选择未采集。平台使用独立的覆盖色和法线图。上面的历史样例采用冰川日光校准。重新导入时使用各群系共用的光照映射，原始环境值保留在 `environment`。
- 光能族五层材质、平台灯发光图和两类额外贴花均按识别到的材质及贴图启用。护盾、天气片和遮罩等效果载体若直接显示会变成不透明几何，现保留在 `Hidden helpers`。未重建实际动态特效和实例随机相位。
- 缺少完整水面高度图时，若区域锚点、水位与排水范围都通过核对，可用 `boundary_connected_preview` 重建与地图边界相连的水面，排除内陆洼地。独立水池仍使用现场网格。索引 `water.evidence.arctic_boundary` 记录推断依据。
- `check.json` 仍报告双精度双线性采样偏差。超过 1 毫米的点只有在游戏单精度算法重放的高度和上方向都逐项相等时才排除误报。散布实例保留现场坐标，不贴合 UE 三角面重新摆放。

## 关卡内容与已知差异

- **地形**。游戏坐标按 `(X, -Y, Z) × 100` 转成 UE 厘米。原始 16 位网格保留全部高度采样，正边为满足 Landscape 分块而补齐，并用可见性遮罩裁去。地形总宽 2048 米。UE 三角剖分、远景 LOD 与散布回调使用的双线性高度存在局部差异，实例保留采集坐标。
- **地表**。每个纹素解出最多三路材质及权重，按槽合并为无损 RGBA 掩码，用实际装载的 projector 表寻找底色、NAR 和位移贴图。按原分辨率和贴图用途建立 Texture2DArray。对已核实的着色器，使用每米 0.1875 次平铺并翻转 V。若所有活动层均有相应资源，则用权重最高的三层、材质高度、随机旋转和原始锐化参数重建混合过渡。缺少必要资源时保留权重混合。查看 `terrain_arrays`、`terrain_blend` 和 `terrain_shading` 确认分支。原游戏的细分位移、同权层选择、远景过滤、逐帧调色仍有差异。两条北极冰面绑定只有小地图替代图。
- **POI 与物件**。导入主世界中具有网格和有效姿态的单位，按资源、部件姿态和显隐集合生成 Instanced Static Mesh。使用世界矩阵并保留非均匀缩放。子关卡原点列在 `Stamp origins`，只用作定位。原始记录中 `unit.level` 对应 `stamps.json` 的 `world_index + 1`，0 表示没有关联。未重建游戏逻辑或全部碰撞。
- **姿态与显隐**。部件名称、材质槽、几何和节点证据相符时，先消去磁盘绑定姿态，再应用现场世界姿态。无法确定时保留根矩阵。对有完整权重和姿态证据的单实例蒙皮部件，按现场骨骼静态烘焙并在世界坐标复核。没有完整布料模拟或运行时动画。明确读到掩码 0 且映射唯一的部件另放在 `Hidden by mission`，缺失的字节不当作 0。辅助标记、投影盒、特效载体和已识别的重复展示模型保留在 `Hidden helpers`。可在大纲中检查隐藏内容。掩码不提供最终 GPU 绘制、LOD 或所有破坏状态的证明。分别查看 `rigid_parts`、`skin_baking`、`masked_instances` 和 `preview_hidden_parts`。
- **网格属性**。保留源顶点色和至多四套 UV。岩石保留 UV0，UE 通道 1 至 3 供局部三平面投影使用，额外的原始 UV 从通道 4 起依次存放。切线方向经正交化，副切线符号根据模型和 UV 导数推算。缺失的切线按 UV 或稳定正交轴补齐。有冲突的顶点选取面积和 UV 条件更好的相邻三角形。缺少可靠符号依据时取 +1，统计见 `tangents`。
- **植被与散布**。按快照中的区域、地形、分布规则和物种，用该版本的原生单元格回调重算程序化实例，另读静态树。输出为静态网格实例，包含草、灌木、树和小石块。SpeedTree 和可破坏植被按星球替换后的父着色器解码法线、粗糙度和透光强度，按材质分组应用[星球调色与高度渐变](docs/asset_grading.md)。透光叶片使用 UE 双面植被材质。报告中的 `foliage_grading` 记录识别和调色的可见材质槽。未读取渲染器逐帧剔除、风动、踩踏、破坏和全部静态占位交互。检查种类计数时留意 `missing_species` 和 `saturated_cells`。
- **模型材质**。保留能识别的 PBR 贴图、透明裁剪和部分固定自发光。部分 LUT、围栏、墙面等为近似。岩石根据任务投影器选择星球材质参数和三层纹理数组，在模型局部空间重建三平面投影、遮罩混合、法线、粗糙度和遮蔽。远山另混合地表和细节。已识别的殖民建筑饰面和平台按各自的材质表、表面数据和世界坐标投影。部分着色器变体、污渍和分级处理尚有差异。报告中的 `unresolved_rocks`、`short_rock_arrays` 或 `rock_array_fallbacks` 会标出缺失或回退。
- **贴花**。转换子目录的 `decals.json` 列出子关卡及嵌套预制件中的材质覆盖项。先按位置、旋转、缩放匹配。对叠放或随地面倾斜的盒子，另用现场单位标识、原始记录和空间位置交叉核对。使用现场姿态，原始投影盒保留在辅助物件中。按图集参数截取有效区域，能解析且有可见覆盖的底色和透明度另建为 `Decals` 下的投影贴花。原始模型局部 Y 是深度方向，局部 X、−Z 映射到贴图 U、V。遇到轻微剪切时，只有投影盒八角最大偏差不超过 1 毫米才允许近似正交化。查看 `decals.projected_in_ue`、`projection_corner_errors_mm`、`rejected_poses` 和 `missing_or_empty_materials`。运行时材质替换、角度及深度淡化、视差、表面反射和法线仍未核实。
- **建筑色表**。已支持殖民地饰面、道具及部分建筑主体的两层表面数据和八行参数。主体的 32 列调色板保留在地图中。无法核实实例选列时，预览在每行内取线性平均色，数量见 `averaged_palette_slots`。部分二次 UV 贴花、污渍及天气变化仍缺失。
- **水域**。查看 `water.method`。有局部水面高度图时按原始取样生成分区网格，保留无水区域（`captured_height_grid`）。缺图时可用已核实的沿海水位（`flat_coastal_preview`）。若存在更高的局部水位，只有区域、现场、缓存和远景水位一致，低地连通，没有更低的有效区域水位，且已知排水范围都高于水面时，才单独生成区域基础水面（`regional_base_preview`）。独立水塘使用现场网格和高度，也可单独生成水材质（`pond_only_preview`）。水色与透明度近似换算为吸收和散射参数，波纹为静态贴图。
- **环境与镜头**。主光和可见太阳盘分别核验。主光来自其他天体或已有自发光太阳球时关闭 UE 额外日盘。光照、天气和材质调色的依据与局限见[现场光照还原](docs/rendering_alignment.md)。Captured view 保留最近渲染姿态。唯一透视相机只差至多 5 毫米和 0.1° 时，可借用其垂直视野。排除了远处正交相机时报告标记为 `nearby_unique_perspective`。后备缓冲宽高比与游戏最终屏幕裁切是否一致尚未核实。

## 构建与维护

| 问题 | 处理方法 |
|---|---|
| 新机没有静态包 | 在旧环境运行 `studio_bundle.py pack`，或先选仅采集安装。用 `python -B studio_bundle.py install --archive <ZIP路径> --dry-run` 只检查压缩包和目标目录。 |
| UE 报模块版本不匹配 | 关闭本工程，核对两份 `UnrealEditor.modules` 中的 BuildId，用 `.\Install.ps1 -Engine 'E:\UE56-Custom'` 切换并保存引擎路径。只重编当前配置的导入器可用 `.\BuildUE.ps1`。 |
| 模组没有采集到本项目 | 对照 HellForge 中的 `mods/hd2-scene-dumper/outputs.txt` 与本机 `captures` 绝对路径，确认模组已启用。退出游戏后重新运行安装向导。 |
| 提示缺少 GPU 工具 | 完整安装会构建四个工具。单独重建可用 `.\generation_material_build.ps1`。 |
| 依赖或路径异常 | 从 `settings.json` 确认实际解释器和三项外部路径。先用 `.\Setup.cmd -CheckOnly` 看修复提示，改完配置后重启工作台。 |

下列命令用于开发和回归。单元测试可单独运行。`smoke.py` 会启动 UE 命令行编辑器，日常检查安装只需 `.\Setup.cmd -CheckOnly`。

```powershell
$py = (Get-Content .\settings.json -Raw -Encoding UTF8 | ConvertFrom-Json).python
& $py -B -m unittest discover -s tests -v
& $py -B smoke.py
& $py -B tests/ground_arrays.py
.\Preview.ps1 -Capture .cache/ground-arrays -Test -CapturedView
```

最后两条命令为本机 20 层地表回归测试，依赖留存的转换输入。原生采集代码在 `mod/`，外部监听在 `watch.py`，资源转换、场景生成和核查由 `export_scene.py` 等脚本处理。UE 导入器在 `UE/Source/SceneDumper/ImportSceneCommandlet.cpp`。游戏版本不匹配时模组会拒绝初始化。仅用于本机提供的离线资源。

岩石配置表 `rock_params.json` 和 `rock_overrides.json` 已随项目提供。开发者可在本机用 `python -B tools/generate_rock_tables.py --check` 重新核对。该开发工具另需本机相邻分析目录，日常导出无需重新生成表。

多个生态共用投影器时，F9 快照可能需要用植被物种区分岩石贴图。导出器优先使用 `settings.json` 指定的 `scatter_rules` 文件，相对路径以项目根目录为准。未指定时先查 `build/independent-config/all_biomes_scatter_rules.json`，文件不存在再查旧的 `HF_analysis/out` 目录。无法确定生态时，查看 `export.log` 的候选列表和 `report.json` 的 `unresolved_rocks`。补齐规则表后可重新转换原始快照，已有 UE 地图会保留。

要停用时，退出离线游戏，在 HellForge 的模组界面关闭 HD2 Scene Dumper。若有独立监听器，执行 `./StartOffline.ps1 -Stop`。已有快照和地图不会被删除。
