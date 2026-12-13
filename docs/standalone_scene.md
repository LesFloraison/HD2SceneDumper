# 从行动参数独立生成 HD2 的 UE 地图

适用离线 build `25480438` 和 UE 5.6.1。输入、推算和核验分别由不同的入口负责。准备好同版本资源后，可以在退出游戏、没有历史记录和过程记录的情况下完成推算与 UE 导入。以下用杜尔根 `20261213_020622_348` 演示。

## 配置与验证范围

[生成入口](../generate_independent.py)接受原始 F3FB 或可推导 F3FB 的行动参数。它使用本仓库的 Python、NumPy、C++ 与 HLSL 实现生成逻辑。静态配置和资产仍需来自用户本机。Filediver 按需读取原始关卡、预制体、模型、地形图层、材质和贴图，所以只有代码与行动种子无法重建场景。生成时不需要游戏进程、原版生成器或历史地图。仅将采集记录用于生成后的对照。

在[准备静态表与关卡](standalone_layout.md#本机复算)后，从已有的本版本静态导出补充行动规则和全生态散布表。本机路径示例如下。

```powershell
python -B prepare_mission_rules.py --source .cache/gen
python -B generation_scatter_tables.py ../HF_analysis/out/all_biomes_scatter_rules.json --prepare-config build/independent-config
```

* 行动投影包含 25 个行动配置、162 个任务、152 个目标、11 档难度及 9 条公司标签记录，其中包括禁用的条目。详见[静态行动表](generation_seed.md#静态行动表)。缺少投影时只能使用旧样例规则。
* [散布表](standalone_scatter.md)含 28 个生态的 118 个预设。星球表有 438 条记录。能解析配置、能生成一局、与 HD2 逐项匹配是三种不同的验证。上述统计只表示数据覆盖。
* 默认入口覆盖终结族、机器人和光能族的普通及闪击任务（种类 1、6）、[歼灭与防守](standalone_layout.md#歼灭与防守任务)（种类 2）及[部分特殊星球任务](standalone_layout.md#特殊星球任务)（种类 3、7、8）。可生成自然地貌、殖民地和[蜂巢](standalone_layout.md#蜂巢地图)（地图类型 0、1、3）。[难度 11](standalone_layout.md#实验性难度-11) 与类型 2 的超大城市、工厂仍在实验。实时战役覆盖及特殊地形分支尚不完整。
* 要对齐静态地图，需使用同一构建、星球及领土分支、行动配置、任务序号、难度、有效效果列表和本地密度等设置。日照、天气、补给另需对应环境输入。静态物件展开、物理、可见性、部分着色器与运行时事件仍有差异。UE 回读只验证导入过程。

### 生态覆盖与资源缺口

本版本的 28 套生态表中，有 23 套可由星球、地域变体和正权重模式引用，均至少有一局独立生成至原始场景文件。其中 `cyberstan`、`superearth` 仅用于类型 2。`forest`、`rift`、`rocky`、`savanna` 和 `snowy_forest` 未出现在正权重组合中。按星球、地域序号、地图类型和阵营去重，438 条行星记录涉及的 9,852 组分区散布规则全部可解析。其中类型 0、1、3 合计 7,545 组，类型 2 另有 2,307 组。此检查不判断行动是否在当前战役开放。

```powershell
python -B tests/check_biome_coverage.py --output build/generalization/biomes.json
python -B tests/check_tree_resources.py --output build/generalization/trees.json
```

第一条命令后可追加多个生成目录，逐个核对产物散列、重算地域选择，按生态列出已提供的样本。报告中的 `untested` 表示本次未提供样本的可达生态。第二条命令从本机资源库检查 1,921 个原始关卡和 620 个外部预制体。算上替换链，267 种静态树都能找到，266 种程序化植被中有 264 种能找到。另有 6 个关卡含缺失的预制体引用。单个样本无法证明同一生态的所有地图都正确。

* `primordial_blue` 和 `swamp` 实测分别有 31,245 和 127,838 个散布实例找不到原始树模型。`magma` 样本缺一个单位模型。相应 ID、变换和缺失统计保留在本机输出里，详见[资源清单](standalone_config.md)和[植被表](standalone_scatter.md)。
* `rift_active` 样本有 1,682 个关卡、885,242 条程序化植被和 13,419 棵有效静态树。另有 1,049 条作者缩放为零的树，完成预制体选择后单独计数。部分远景仍使用不透明 GLB 近似投影，清单标明 `vista_projection`。

### 超大城市和工厂（实验）

地图类型 2 需显式传入 `--experimental-structured`。可以使用原始行动参数、完整 F3FB 或下面两份测试配方。命令从头计算路网、建筑、地形和单位。保留 `--intermediates` 可查看按顺序记录的地块和中间高度图。

```powershell
python -B generate_independent.py --seed examples/structured/superearth.json --experimental-structured --output build/independent/city --intermediates --ue
python -B generate_independent.py --seed examples/structured/cyberstan_blitz.json --experimental-structured --output build/independent/factory --ue
python -B tests/check_structured_layouts.py --workers 3 --output build/generalization/urban-layouts.json
```

[布局检查](../tests/check_structured_layouts.py)按本版静态表筛选启用且能匹配正权重、无需额外效果的类型 2 模式的任务，直接给定任务 ID，每项运行一组输入。33 项均成功生成有序关卡，并通过建筑中心不重复、坐标范围及关卡矩阵有限值检查。其中共享城市 26 项，冰原工厂 7 项。按阵营分为终结族 9、机器人 15、光能族 9，按任务分为普通 22、歼灭或防守 6、闪击 4、特殊 1。此检查不要求每项都导出完整场景或获得原生对照。

下表三例均从静态配置开始，生成清单未报告缺失模型或物种。混合工厂对应[布局示例](standalone_layout.md#超大城市与工厂的分区和地点)的第四行。关卡数包含任务地点和远景。道路模型另计，超级地球样例生成 1,604 个道路相关单位。工厂没有这一步。

|测试输入|关卡|道路地块|建筑地块|墙体地块|自然地块|程序化植被|静态树|
|---|---:|---:|---:|---:|---:|---:|---:|
|[超级地球](../examples/structured/superearth.json)|1,280|254|1,010|0|0|393,593|3,845|
|[赛博斯坦闪击](../examples/structured/cyberstan_blitz.json)|634|52|570|0|0|364,723|0|
|沙地混合工厂|801|35|331|99|319|152,629|1,055|

其中两张地图已经 UE 保存、重新加载和回读。两份报告中未映射单位和资产错误均为零。`verified=true` 表示回读符合导入作业。`full_fidelity_verified=false` 表示没有证明与游戏完全一致。

|本机地图|关卡原点|网格资源|实例|地表权重图|近似材质记录|导入报告|
|---|---:|---:|---:|---:|---:|---|
|[超级地球](../UE/Content/Captures/Mission_mega03_183417_732744/Scene.umap)|1,280|564|414,502|6|548|[mega03](../build/generalization/mega03/report.json)|
|[赛博斯坦闪击](../UE/Content/Captures/Mission_cyber03_185103_187267/Scene.umap)|634|338|377,929|3|270|[cyber03](../build/generalization/cyber03/report.json)|

可执行 `.\OpenLatest.ps1 -Capture build/generalization/mega03` 或 `.\OpenLatest.ps1 -Capture build/generalization/cyber03` 打开地图。赛博斯坦使用投影后的两份二进制配置，第一轮即接受布局。高度、区域、材质、关卡、场景、地形元数据、天空、水面及植被共九份原始输出与调整重试公式前的同配方结果逐文件 SHA-256 一致。混合工厂只生成了原始输出。

目前没有上述三局的原版初始地图可供比对。`independent.json`、`terrain.json` 及 UE 报告中的 `structured_limitations` 记录未验证的摆放、道路、墙体、着色和预制体选择等项目。特殊护送路线需要额外的道路拓宽处理，遇到该分支会明确报错。只需检查单次路网时可使用 `generate_layout.py --structured-roads`，输出标记为 `structured_roads`，不包含完整关卡。

### 跨地域对照

杜尔根和两组留出种子有原生初始状态摘要，三张栅格、完整植被、有序关卡和直接物件资源计数全部匹配。下表六局只有落地后 F9，全部有序关卡的资源与姿态、分区图和静态树均匹配。每张图有 16,777,216 个采样点。程序化植被按完整记录的多重集合取交集，保留重复项。

| 行动输入 | 有序关卡 | 高度差点数 | 材质差点数 | 静态树 | 程序化植被交集 / 独立生成 / F9 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Matar Bay 普通](../examples/seeds/20261212_172732_520.json) | 1,030 | 0 | 174 | 515 | 923,779 / 923,794 / 923,795 |
| [Matar Bay 殖民地闪击](../examples/seeds/20261212_193633_479.json) | 748 | 0 | 251 | 574 | 891,949 / 891,965 / 891,963 |
| [Crucible 普通](../examples/seeds/20261212_212823_395.json) | 1,173 | 0 | 100 | 1,998 | 533,174 / 533,179 / 533,182 |
| [Crucible 歼灭](../examples/seeds/20261212_231025_223.json) | 224 | 68 | 169 | 633 | 826,946 / 826,959 / 826,963 |
| [New Stockholm 光能族殖民地](../examples/seeds/20261212_232744_197.json) | 1,140 | 0 | 240 | 498 | 381,274 / 381,274 / 381,277 |
| [Julheim 普通](../examples/seeds/20261213_015401_222.json) | 1,119 | 0 | 192 | 114 | 89,401 / 89,407 / 89,415 |

Crucible 歼灭任务的高度差异集中在 9×10 范围内，最大差 0.1984 米。Julheim 的 UE 第 10、11 层着色尚未核验。仅凭 F9 无法判断局部差异是在初始生成时还是在后续地表变化时产生。两种沙地地域 `region_sandy_mix` 和 `region_sandy_surrounding_mountains` 已完成独立生成，缺少同局初始对照。

New Stockholm 逐位匹配未绑定动态根碰撞的 8,324 个直接单位和 6,717 个预制体单位。独立选择的 62 个样本均匹配，全部 112 个衍生标记中有 81 个根变换与 F9 精确一致。该局、Matar Bay 殖民地闪击和 Crucible 普通任务的 UE 回读分别通过 397,870、905,159 和 549,956 个实例。三份报告的 `verified` 均为真，但 `full_fidelity_verified` 均为假。回读检查对象是导入作业，游戏画面的光照、材质、碰撞和运行时状态需分别验证。

将上表六局与杜尔根一局合并，七局共 7,045 个关卡的资源、顺序和姿态匹配。按资源 ID 和 float32 根矩阵逐项配对，配额生成的可采集样本匹配 407/407。连同其他道具、拾取物和附件，衍生标记只匹配 1,115/1,279。更新后的 Matar Bay 殖民地闪击、Crucible 普通及歼灭标记只核对了原始输出，前述三局中的后两份 UE 地图仍是标记调整前的版本。

只有落地后记录时，先独立生成，再运行下列对照。完整记录有差异时退出码为 1，报告会保留各部分的结果。加入 `--ue` 需两边都已完成 UE 导入和回读。

```powershell
$id = '20261212_232744_197'
$dir = 'build/generalization/new-stockholm'
python -B generate_independent.py --seed "examples/seeds/$id.json" --output $dir
python -B verify_independent.py $dir --seed "examples/seeds/$id.json" --history "captures/$id" --physics-settings settings.json --output "$dir/verification.json"
```

另外用静态配置构造五组种类 2 的输入，均已生成地形、关卡、单位和植被。机器人冰地与光能族岩浆地貌的显式范围任务分别生成 284、194 个关卡。终结族沼地、机器人沙地与光能族岩浆地貌的防守任务分别生成 149、242、204 个关卡，输入见[防守任务测试](../tests/test_generation_horde.py)。这五组的生成清单均未报告缺失模型或物种，未核验游戏原图和 UE 导入。

## 本机复算

本机已备好静态表。使用 `settings.json` 中的本机 Filediver、游戏资源库和 UE，Python 安装见[项目说明](../README.md)。从仓库根目录运行，`--output` 必须是新目录。

```powershell
.\generation_material_build.ps1
$seed = 'examples/seeds/20261213_020622_348.json'
$context = 'examples/contexts/20261213_020622_348.json'
$out = 'build/independent/durgen'
python -B generate_independent.py --seed $seed --context $context --output $out --intermediates --ue
python -B tests/check_independent.py $out
.\OpenLatest.ps1 -Check -Capture $out
.\OpenLatest.ps1 -Capture $out
```

编译需要 MSVC x64、Windows SDK 和支持 D3D11 的显卡。四个辅助程序从本仓库的 C++ 和 HLSL 源码构建。重建 UE 插件使用 `.\BuildUE.ps1`。跨 GPU、驱动或算术库的最后一位舍入尚未验证。

* 去掉 `--ue` 只输出原始文件。`--prepare-only` 创建导入作业但不加载 UE。`--intermediates` 另存三轮布局及两个中间 R32 高度场，推算不读取这些文件。
* 可用 `--requests CREATE START` [直接读取两份开局请求](generation_seed.md#从后端的两份请求开始)，或用 `--seed` 指定精简行动输入。`--seed` 也接受完整 F3FB 或解码字段 JSON。`--density-tier` 是 0–3 的本地植被密度档，默认 2 与本机采集条件一致。它不属于 F3FB。更改该值会影响散布数量。
* `--context` 加载[领土、时钟与背景船槽位](standalone_sky.md)。可提供会话经过毫秒数，或用[逐帧时钟](standalone_clock.md)保留双精度的天空起点和观察时间。省略时只生成固定天空单位和周期参数，UE 采用预览日照。`--forge-credits-chance` 取 0 到 100 的整数百分比，默认值 30 与本机启动配置相同。它影响[探索点奖励](standalone_config.md#补给点的奖励)。这两项都不会改变地形或道路。
* 首次准备静态资源见[准备步骤](standalone_layout.md#本机复算)。本机用 `generate_scene.py --tables-only` 从离线飞船读取尚未重定位的资源表，随后退出，没有启动任务。`prepare_generation.py` 复制 19 张场景和天气配置表，另用 Filediver 提取 847 个未放置的原始关卡，记录 SHA-256。另外三张组件表放在 `visibility/`。生成前有 `inputs.json` 时自动检查清单和各文件 SHA-256，缺失或变化会报错。手工准备的无清单配置在报告中标记为 `static_inputs=null`。配置目录可用 `--config` 指定。若已有这些解包资源，即可跳过该步骤。
* 运行时使用项目实现及版本规则、上述静态表和本机游戏安装中的原始模型、贴图、关卡及预制体。文件解包由 Filediver 完成。独立生成器不启动 HellForge，不运行游戏生成代码或原版着色器，不读取轨迹、目标坐标、历史地形或采集实例。游戏资产和导出的地图保存在本机，未纳入 Git。

## 最初的输入

[字段逐项解析](generation_seed.md)列出每个字段的宽度、顺序、来源、用途、原生内存偏移和证据，包括含义尚未确定的字段。本机样例可直接[从创建行动和开始任务的请求](generation_seed.md#从后端的两份请求开始)推到这七项，不需要 F3FB 日志。

|精简输入|格式|目标局|作用|
|---|---|---:|---|
|`operation_seed`|有符号整数按低 32 位解释|1343994926|初始化行动的伪随机流|
|`mission_index`|0–2 整数|2|取行动中对应的任务|
|`difficulty`|整数，在 F3FB 中为 u8|8|控制可用任务、配额、空间约束与图层|
|`operation_settings_id`|u32|2807074392|定位行动配置，抽取对应任务类型和任务 ID|
|`planet_settings`|u32|572242261|定位行星静态配置、名称、本地环境与地域表|
|`flag_c5`|u8，0 或 1|0|从领土图选择地域引用。本局领土 178 的原始格子 `+0x78` 亦为零|
|`effect_ids`|有序 u32 数组，最多 8 项|`[]`|当前生效的战争效果会参与条件筛选|

目标局从这七项计算出 75 字节的 F3FB。版本标识后按大端字段写为十六进制，每个数组都带 u8 条数。运行时还需与该版本配套的静态表，单一行动种子不能决定所有输入。

```text
f3fb2392a89415d0f65a03085e221bb9550b2bbb282ac9bfda01e7a328ac010889d445330eb04e4a0eb04e4aab4f05c9c46443b2b454d9caf1969b14f981c2c70302010800000300000000
```

## 正向计算过程

1. [行动与任务](../generation_seed.py)先按行动配置、难度和任务序号选择任务，再抽取含重复项的有序目标，写入描述串。通过[原始 LDLD 表](standalone_config.md)确定行星、地域 49、模式 0、宽度 2,048 米和间距。任务种子 `2392a894` 两次在护送寻路阶段失败，经 `5ef27d97` 重试至 `a587eaa0`。程序自行检查路线并决定重试。
2. [布局](standalone_layout.md)的阶段流各自用种子和步骤名散列初始化 MMIX。两张[沃罗诺伊图](standalone_voronoi.md)提供路区、近邻和细网格。放置目标、据点、撤离点、探索点、卫星地点和边界。按足迹避碰并连接道路，合并区域，确定路径和分区。第 43 步生成 1,557 个地形地块，合并 53 个任务地点和一个远景，得到 1,611 个有序的资源 ID 与 4×4 单精度行向量矩阵。
3. [地形](../generation_terrain.py)按角点高度与标志建立三角扇及细分网格，生成 4,096² 浮点高度场，再缩小至 1,024² 供地块拟合。按地块形状、噪声和区域条件平整表面，按 54、53、51 的顺序修正水面交界。第 94 步得到放置物件的 `placement.f32`，每个值为米。
4. 环境标签筛选 1,608 个有效地形单元。按四叉树分块和细节层级投影其原始纹理，叠加时保留地形单位自身 Z 偏移，得到 `local.f32`。远景预制体选择和中心网格投影推得平面编码值 32,439，按全局设置在 620–680 米过渡。Catmull–Rom 采样后得到 `height.u16`，解码为 `1000*h/65535−500` 米。`zone.u32` 由网格归属、区域混合及地块密度覆盖得到。三张最终图的首行均在 +Y 侧，原始栅格为小端。
5. [道路距离和区域笔刷](standalone_material_weights.md)使用合成远景前的浮点高度、坡度、凸度和道路距离。先生成八张 RGBA8 权重图，再按四个 2,048² 视口[投影原始地块材质](standalone_material_patch.md)，量化并打包成 `material.u32`。局部投影精度、提交顺序和边界退化三角形的背面剔除都会改变少量像素。
6. [程序化散布](standalone_scatter.md)由最终三张图驱动，按 16 米格子生成 PCG 序列，选取物种及变换。[关卡与预制体](standalone_config.md#关卡实体)按活动层和独立随机流展开。先抽远景，随后依关卡顺序处理内嵌和外部预制体。[根部贴地](standalone_alignment.md)与嵌套顺序决定矩阵舍入。第 109 步按模型包围盒、任务半径和阶段随机流剔除外围单位。在最终高度场和[石质凸体](standalone_collision.md)上求交，按静态标记补充附加物件。
7. 从静态标记、难度和成功的重试种子复算[采集物与补给点](standalone_config.md#补给点的奖励)，按[道具配额与覆盖表](standalone_props.md)计算补充模型和子节点，再按 `LevelGenerationSettings+0x58` 放置一个原点地形投影辅助单位。[静态可见性和贴花](standalone_visibility.md)使用原始单位索引、关卡中的破坏状态、预制体局部编号和材质覆盖。目标局有 8,523 个直接单位、5,778 个预制体单位、338 个标记衍生物和 1 个主投影单位。
8. [天空](standalone_sky.md)使用行星名键选择太阳系模板和大气表，按领土格和战争秒数推进轨道，用大气透射率求日照。带样例上下文时共 18 个天空单位。背景船按 4 个预留槽位中第 0 个可见处理。[天气](standalone_weather.md)另用有效任务种子计算天气周期内的进度，混合雾和扬尘。生成的 `sky.json` 与采集的环境文件分开，UE 读取计算的光源方向、相对颜色、角直径、散射和高度雾。
9. `scene.json` 保留单位来源，`stamps.json` 保存地块，`terrain.json` 保存栅格和物种信息。`scatter.bin` 先写程序化实例，后写预置树，每项为小端 u64 资源 ID 和 12 个 float32。`independent.json` 保存实际描述串、重试序列、静态清单摘要、输出统计与九个场景交换文件的散列。导入器按 `(X,−Y,Z)×100` 换算 UE 厘米，写入独立目录并由第二个 UE 进程回读。

### 超大城市的道路模型（实验）

部分类型 2 地图的生成配方包含第 168 步。[道路模型生成](../generation_city_models.py)使用路网、路口高程、分区的道路模板和已有地块的足迹，计算路沿、四种标线、街灯及信号灯的位置。工厂配方跳过这一步。`scene.json` 中的 `city_model` 标识用途，弯路沿的 `curb_corners` 保存四个平面控制点。道路布局可单独计算，展开灯杆预制体、获取模型信息和转换材质仍要读取本机 HD2 的静态资源。

[生成场景导入](../city_road_import.py)按原始材质的顶点程序计算双边三次 Hermite 曲线。路沿和标线沿道路分别以 4 米和 14 米重复纹理，标线用原始颜色贴图的 Alpha 通道按 0.5 裁剪。每个适用的道路资源合成一个世界坐标网格。作业的 `road_source_units` 记录源单位编号，报告的 `imported_units` 计源单位，`imported_instances` 计实际导入的实例。街灯和信号灯按普通单位导入。遇到共用资源、分组显隐或未知材质覆盖时保留原始实例，原因记入 `city_road_meshes.skipped`。

在本机 `3428204c` 配方中，1,369 个路沿及标线单位合并为 6 个网格，包含 368 段弯路沿。首次检查按单位逐一比较矩阵，误报合并网格的数量不符。修订后的检查器对同一作业复核源单位编号、源记录散列、几何、顶点属性和合并网格的单位矩阵。复核通过，未改动已保存的地图和 UE 回读数据。报告保留 `initial_snapshot_check_issues` 和 `snapshot_rechecked_after_import`。尚无同局原生道路对照，短路段筛选、灯具边界和灯杆预制体的随机顺序待核实，标线未叠加地表破损遮罩。

## 比较方法

历史 F9 在进入任务后约 16.393 秒。另取相同 F3FB 在进入任务后 2.5 秒的原生记录作为早期对照。该对照仍包含运行时对象。静态输入不含玩家操作、投放细节、物理模拟时刻和完整的当地日照上下文，两份对照的差异见[原生复测](scene_generation.md)。

```powershell
$early = 'build/generation/20261213_024126_407062/20261213_024229_057'
$history = 'captures/20261213_020622_348'
$repeat = 'build/generation/20261213_024800_954662/20261213_024912_780'
python -B verify_independent.py $out --seed $seed --control $early --history $history --repeat $repeat --physics-settings settings.json --ue --output "$out/verification.json"
python -B compare_generation.py $history $out --output "$out/raw-comparison.json"
python -B compare_imports.py $history $out --output "$out/ue-comparison.json"
python -B compare_imports.py $early $out --output "$out/early-ue-comparison.json"
python -B compare_visibility.py $history $out --output "$out/visibility-comparison.json"
```

核验器在生成结束后才打开对照。它核对控制输入、生成清单和栅格散列，逐项比较三张图、有序关卡、两段散布文件的全部字节，以及带有关卡号的单位根变换多重集合。`shared_roots` 统计在两份对照中完全相同的记录，保持重复计数。它不能证明对象一定静止。`contact_heights` 只在模型、水平位置与基矩阵全相同且唯一配对时计算高度误差。`--repeat` 核对相同输入、延迟及投放位置的独立原生复测。`--physics-settings` 读取[原始物理主体及模型关节绑定](standalone_physics.md)。`--ue` 还检查两边已有的 UE 存盘回读证据与实际导入文件。发现不一致时报告照常写出，退出码为 1。不要把 `verified_import` 当成两张地图一致的判定。

合批后的道路使用单位矩阵，顶点文件已经包含各段的平移、朝向及形变。`compare_imports.py` 对这类资源另行重算 `.mesh` 和 `.attributes` 的 SHA-256，先按各自作业中的 `road_sha256` 校验文件，再比较两份作业。顶点顺序变化也会造成差异。此检查不覆盖普通模型的顶点、材质图或最终画面。

`tests/check_independent.py` 提供无需本机历史记录的回归核对。它只读已生成目录，在[三组原生摘要](../tests/independent_controls.json)中按 F3FB 匹配对应的早期对照。核对三张栅格、完整 `scatter.bin`、有序地块和直接物件的资源计数。地块按每条 `<Q16f` 编码，将有符号零规范成正零。直接物件按 `(关卡号, 资源)` 排序后按 `<IQ` 编码。加 `--physics-settings settings.json` 还核对关卡及预制体模型中未绑定动态根碰撞的 43,614 条姿态记录。测试不检查物理移动后的单位根或屏幕渲染。摘要只用于测试，不参与生成。

## 三组实测

第二和第三组仅把样例的 `operation_seed` 改为 1343995090 和 1343995382。三组均由七项输入从头推算。表中栅格差异按高度、区域和材质顺序列出。地块要求资源、顺序和矩阵均一致。植被两段分别校验完整 SHA-256，包含顺序和填充字段。

|行动种子|尝试数|最终任务种子|对照目录|栅格不同像素|地块|程序化实例|静态树|
|---:|---:|---:|---|---|---:|---:|---:|
|1343994926|3|2777148064|`20261213_024229_057`|0 / 0 / 0|1,611|420,820|6,213|
|1343995090|1|2910943347|`20261213_112052_466`|0 / 0 / 0|1,641|398,183|6,848|
|1343995382|6|1773193401|`20261213_112430_519`|0 / 0 / 0|1,721|415,880|6,941|

目标局和历史 F9 对比，高度、分区、1,611 个地块、6,213 棵静态树完全一致。材质有 214 个像素不同，程序化实例精确重合 420,816 / 420,820。原生早期对照与 F9 也呈现同一组变化。8,523 个直接物件按所属关卡和资源统计完全匹配，8,459 个根变换逐位吻合，其余 64 个根变换在原生复测间也有变化。未关联关卡的对象含预制体、标记衍生物、动态对象、角色和特效，分开统计。

## UE 实测与同机位对照

本节对照使用本机目录 `build/independent/standalone-11`。程序用 `--requests` 从目标局开局的两份请求和冻结战争数据推算七项输入，得到完整 F3FB。密度档 2，积分概率 30，背景槽位 0，天空和观察时刻使用日志经过毫秒数。`build/independent/static-08` 的 869 份资源全部通过散列核验。生成时没有保留中间图。两份留出场景为 `holdout-r9`、`convoy-test-r9`。场景和对照文件仅保存在本机。

* [独立地图](../UE/Content/Captures/Mission_standalone_11_142623_354518/Scene.umap) 由独立 UE 进程回读。609 个网格资源、441,755 个实例、531 个贴花投影。未映射资源、资源错误和快照检查问题均为零。导入与回读日志均为 0 错误、0 警告。用 `.\OpenLatest.ps1 -Capture build/independent/standalone-11` 打开。
* [原生早期 UE 作业对照](../build/independent/standalone-11/early-ue-comparison.json)中，高度、5 张 RGBA 权重图及材质槽、1,611 个有序地块、427,033 个散布实例全部相同。全部实例的精确交集为 441,570 / 441,794。
* [原 F9 与独立结果](../build/independent/standalone-11/verification.json)按资源、部件、矩阵、辅助标记和隐藏状态比较实例。精确交集为 441,567 / 442,091，占历史实例的 99.8815%。按多重集合计，历史侧有 524 个实例未配对，生成侧有 188 个未配对。原始单位根按另一口径比较，历史与早期对照共同的 14,491 个根中有 14,480 个完全一致。其余为 8 个贴地高度差和 3 个运行时视图对象。
* [同版导入核验](../build/independent/standalone-11/same-importer/verification.json)将 F9 的 12 个原始数据文件复制到 `build/independent/history-control-09`，逐文件核对 SHA-256 后用当前导入器另建 [F9 地图](../UE/Content/Captures/Mission_history_control_09_140234_001896/Scene.umap)。原始实例交集不变。旧版导入的 493 个投影、重导的 516 个投影都在独立的 531 个投影中。原始贴花盒 535 个全部匹配。差异来源见[贴花覆盖表](standalone_visibility.md#预制体贴花)。
* [可见性结果](../build/independent/standalone-11/visibility-comparison.json)按位置和朝向容差配对后，8,309 个直接关卡根和 6,028 个其他根的 98,498 条网格显隐均吻合。三组共 300,808 条配对网格，13,864 条隐藏，显隐零误差。未配对根单列。

下面的比较都使用 1,526 × 1,037 的 UE 视口，禁用高度雾。表中为 RGB 各通道绝对差的平均值，取值范围 0 到 255。日光方向与历史值相差约 0.000661°。天光捕获和渲染器的帧间变化也会影响像素，截图不参与几何验证。

|对照|有光|无光|
|---|---:|---:|
|[同版导入，俯瞰](../build/independent/standalone-11/same-importer/Compare.html)|0.225|0.00385|
|[同版导入，近景](../build/independent/standalone-11/same-importer/CompareClose.html)|0.466|0.000254|
|[原 F9 作业，俯瞰](../build/independent/standalone-11/Compare.html)|3.356|2.929|

近景的无光画面仍有 48 个像素不同，最大单通道差值为 41。原 F9 作业与重导之间的画面变化说明比较时需要同时报告导入版本。

重新制作同版对照时，用已有的重导目录作历史侧，另存报告和视口。下方会替换指定作业中同名的诊断预览。比较器检查日志中的地图路径、相机参数、显示模式和画幅。移动目录时应保留两边的相对路径。

```powershell
$copy = 'build/independent/history-control-09'
New-Item -ItemType Directory -Path "$out/same-importer" -Force | Out-Null
python -B verify_independent.py $out --seed $seed --control $early --history $copy --repeat $repeat --ue --output "$out/same-importer/verification.json"
foreach ($folder in @($copy, $out)) {
    .\Preview.ps1 -Capture $folder -X 0 -Y 0 -Z 1100 -Pitch -90 -Yaw 0 -NoFog -Name IndependentLit
    .\Preview.ps1 -Capture $folder -X 0 -Y 0 -Z 1100 -Pitch -90 -Yaw 0 -NoFog -Unlit -Name IndependentUnlit
    .\Preview.ps1 -Capture $folder -X 168 -Y 92 -Z 54 -Pitch -27 -Yaw 46 -NoFog -Name CloseLit
    .\Preview.ps1 -Capture $folder -X 168 -Y 92 -Z 54 -Pitch -27 -Yaw 46 -NoFog -Unlit -Name CloseUnlit
}
python -B compare_previews.py "$out/same-importer/verification.json" --close
```

## 为什么仍有差异

`game.dll+0x146FAD5` 另取两枚 float32 投放坐标，在 `+0x146FAFB` 交付 F3FB 后，由 `+0x146FB2B` 调用 `+0x1350540` 传入局内 XY。历史会话的行动创建、任务开始、最大奖励请求均未保存这两个值。`/Account/ReportPosition` 记录战争、行星、领土、区域编号，也没有这个局内坐标。投放后另有物理阶段的局部地表事件。只有七项或完整 F3FB 无法唯一确定 16.393 秒后的快照。

相同 F3FB 的原生早期对照与延迟对照出现不同位置的局部材质变化。历史变化的 214 个像素中有 203 个新增槽 7 的焦痕权重，延迟对照的 64 个变化像素中有 61 个新增该权重。两组变化区域没有交集。保留原始生成结果，不以历史相机、落点猜测或差异图回填地表。额外的物理接触、角色、动画和特效也需要各自的初始状态和事件。`all_compared_records_exact` 和 `inputs_exact` 仍为 false。

本节的逐项统计只针对该版本的沙地任务。尚未验证所有生态、任务类型、星球事件或其他密度档。场景运行后的局部变化、节点动画、全部可见性、物理碰撞与实时天气没有完整重建，整局严格比较仍有差异。
