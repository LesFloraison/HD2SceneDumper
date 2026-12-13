# 从行动参数独立生成杜尔根地图

本页对应离线 build `25480438`、UE 5.6.1 和普通沙地任务 `region_sandy_mountain_islands`。目标局为 `20261213_020622_348`。输入、推算和核验分别由不同的入口负责。可以在退出游戏、没有历史记录和过程记录的情况下完成推算与 UE 导入。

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
* `--seed` 也接受完整 F3FB 或解码字段 JSON。`--density-tier` 是 0–3 的本地植被密度档，默认 2 与本机采集条件一致。它不属于 F3FB。更改该值会影响散布数量。
* `--context` 加载[领土、时钟与背景船槽位](standalone_sky.md)。省略时只生成固定天空单位和周期参数，UE 采用预览日照。`--forge-credits-chance` 取 0 到 100 的整数百分比，默认值 30 与本机启动配置相同。它影响[探索点奖励](standalone_config.md#补给点的奖励)。这两项都不会改变地形或道路。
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
6. [程序化散布](standalone_scatter.md)由最终三张图驱动，按 16 米格子生成 PCG 序列，选取物种及变换。[关卡与预制体](standalone_config.md#关卡实体)按活动层和独立随机流展开。先抽远景，随后依关卡顺序处理内嵌和外部预制体。[根部贴地](standalone_alignment.md)与嵌套顺序决定矩阵舍入。第 109 步按模型包围盒、任务半径和阶段随机流剔除外围单位。按静态标记补充已解析的附加物件。
7. 从静态标记、难度和成功的重试种子复算[采集物与补给点](standalone_config.md#补给点的奖励)，按 `LevelGenerationSettings+0x58` 放置一个原点地形投影辅助单位。[静态可见性和贴花](standalone_visibility.md)使用原始单位索引、关卡中的破坏状态、预制体局部编号和材质覆盖。目标局有 8,523 个直接单位、5,778 个预制体单位、322 个标记衍生物和 1 个主投影单位。
8. [天空](standalone_sky.md)使用行星名键选择太阳系模板和大气表，按领土格和战争秒数推进轨道，用大气透射率求日照。带样例上下文时共 18 个天空单位。背景船按 4 个预留槽位中第 0 个可见处理。[天气](standalone_weather.md)另用有效任务种子计算天气周期内的进度，混合雾和扬尘。生成的 `sky.json` 与采集的环境文件分开，UE 读取计算的光源方向、相对颜色、角直径、散射和高度雾。
9. `scene.json` 保留单位来源，`stamps.json` 保存地块，`terrain.json` 保存栅格和物种信息。`scatter.bin` 先写程序化实例，后写预置树，每项为小端 u64 资源 ID 和 12 个 float32。`independent.json` 保存实际描述串、重试序列、静态清单摘要、输出统计与九个场景交换文件的散列。导入器按 `(X,−Y,Z)×100` 换算 UE 厘米，写入独立目录并由第二个 UE 进程回读。

## 比较方法

历史 F9 在进入任务后约 16.393 秒。另取相同 F3FB 在进入任务后 2.5 秒的原生记录作为早期对照。该对照仍包含运行时对象。静态输入不含玩家操作、投放细节、物理模拟时刻和完整的当地日照上下文，两份对照的差异见[原生复测](scene_generation.md)。

```powershell
$early = 'build/generation/20261213_024126_407062/20261213_024229_057'
$history = 'captures/20261213_020622_348'
python -B verify_independent.py $out --seed $seed --control $early --history $history --ue --output "$out/verification.json"
python -B compare_generation.py $history $out --output "$out/raw-comparison.json"
python -B compare_imports.py $history $out --output "$out/ue-comparison.json"
python -B compare_imports.py $early $out --output "$out/early-ue-comparison.json"
python -B compare_visibility.py $history $out --output "$out/visibility-comparison.json"
```

核验器在生成结束后才打开对照。它核对控制输入、生成清单和栅格散列，逐项比较三张图、有序关卡、两段散布文件的全部字节，以及带有关卡号的单位根变换多重集合。`shared_roots` 统计在两份对照中完全相同的记录，保持重复计数。它不能证明对象一定静止。`--ue` 还检查两边已有的 UE 存盘回读证据与实际导入文件。发现不一致时报告照常写出，退出码为 1。不要把 `verified_import` 当成两张地图一致的判定。

`tests/check_independent.py` 提供无需本机历史记录的回归核对。它只读已生成目录，在[三组原生摘要](../tests/independent_controls.json)中按 F3FB 匹配对应的早期对照。核对三张栅格、完整 `scatter.bin`、有序地块和直接物件的资源计数。地块按每条 `<Q16f` 编码，将有符号零规范成正零。直接物件按 `(关卡号, 资源)` 排序后按 `<IQ` 编码。这项测试不检查物理移动后的单位根，也不检查渲染。摘要只用于测试，不参与生成。

## 三组实测

第二和第三组仅把样例的 `operation_seed` 改为 1343995090 和 1343995382。三组均由七项输入从头推算。表中栅格差异按高度、区域和材质顺序列出。地块要求资源、顺序和矩阵均一致。植被两段分别校验完整 SHA-256，包含顺序和填充字段。

|行动种子|尝试数|最终任务种子|对照目录|栅格不同像素|地块|程序化实例|静态树|
|---:|---:|---:|---|---|---:|---:|---:|
|1343994926|3|2777148064|`20261213_024229_057`|0 / 0 / 0|1,611|420,820|6,213|
|1343995090|1|2910943347|`20261213_112052_466`|0 / 0 / 0|1,641|398,183|6,848|
|1343995382|6|1773193401|`20261213_112430_519`|0 / 0 / 0|1,721|415,880|6,941|

目标局和历史 F9 对比，高度、分区、1,611 个地块、6,213 棵静态树完全一致。材质有 214 个像素不同，程序化实例精确重合 420,816 / 420,820。原生早期对照与 F9 也呈现同一组变化。8,523 个直接物件按所属关卡和资源统计完全匹配，8,459 个根变换逐位吻合，其余 64 个根变换在原生复测间也有变化。未关联关卡的对象含预制体、标记衍生物、动态对象、角色和特效，分开统计。

## UE 实测与同机位对照

最新的本机目录为 `build/independent/standalone-08`。本次从目标局开局两份请求推算七项输入，使用 `--context`，密度档 2，积分概率 30。重新准备的 `build/independent/static-08` 仅包含静态配置、原始关卡、组件表和 `inputs.json`。共 869 份资源全部通过散列核验。生成时未保留中间图。与上一版使用常规配置目录、保留中间图的 `standalone-07` 比较，两份 UE 导入的高度、权重、地块、441,739 个实例和 531 个贴花投影全部一致。新版修正了内嵌预制体的静态标识。生成目录与测试对照都被 Git 忽略。

* [独立地图](../UE/Content/Captures/Mission_standalone_08_133404_742066/Scene.umap) 已由独立 UE 进程回读。601 个网格资源、441,739 个实例，未映射资源、资源错误和快照检查问题均为零。用 `.\OpenLatest.ps1 -Capture build/independent/standalone-08` 在工程中打开。
* [原生早期 UE 作业对照](../build/independent/standalone-08/early-ue-comparison.json)中，高度、5 张 RGBA 权重图及材质槽、1,611 个地块、427,033 个散布实例全部相同。全部实例的精确交集为 441,389 / 441,794，普通物件及贴花总数仍有差异。
* [核验结果](../build/independent/standalone-08/verification.json) 中，历史 UE 作业有 442,091 个实例，精确交集 441,386 个，占历史实例的 99.8405%。按资源、部件、矩阵、辅助标记和隐藏状态计数。历史的 493 个贴花投影全部在独立的 531 个中。贴花盒的原始变换则是 535 个全部匹配。不同导入版本能绑定的材质数不同。
* [可见性结果](../build/independent/standalone-08/visibility-comparison.json) 中，忽略位姿后，8,373 个有网格的关卡单位的 57,174 条网格显隐状态全部匹配。若还要求逐个按位置与姿态配对，能配上 8,309 个关卡根。关卡号 0 的 6,010 个配对根中，6,001 个的全部网格显隐一致，漏隐藏 12 条。详见[掩码与贴花计算](standalone_visibility.md)。
* [同机位对照](../build/independent/standalone-08/Compare.html) 使用两张 UE 地图实际渲染的有光、无光各一对图。此次两种模式的 RGB 平均绝对误差分别为 3.303 / 255 和 2.260 / 255。日光方向与历史值相差约 0.000661°。两次预览均关闭视口高度雾，天光捕获和渲染器的帧间变化仍会影响屏幕像素。截图没有参与几何验证。

重新制作对照时，先运行前文带 `--ue` 的核验命令，再依次渲染。下方会替换指定作业中同名的诊断预览。比较器会检查日志中的地图路径、相机参数、显示模式和画幅，保留两张原图。移动目录时应同时保留两边的相对路径。

```powershell
foreach ($folder in @($history, $out)) {
    .\Preview.ps1 -Capture $folder -X 0 -Y 0 -Z 1100 -Pitch -90 -Yaw 0 -NoFog -Name IndependentLit
    .\Preview.ps1 -Capture $folder -X 0 -Y 0 -Z 1100 -Pitch -90 -Yaw 0 -NoFog -Unlit -Name IndependentUnlit
}
python -B compare_previews.py "$out/verification.json"
```

## 为什么仍有差异

`game.dll+0x146FAD5` 另取两枚 float32 投放坐标，在 `+0x146FAFB` 交付 F3FB 后，由 `+0x146FB2B` 调用 `+0x1350540` 传入局内 XY。历史会话的行动创建、任务开始、最大奖励请求均未保存这两个值。`/Account/ReportPosition` 记录战争、行星、领土、区域编号，也没有这个局内坐标。投放后另有物理阶段的局部地表事件。只有七项或完整 F3FB 无法唯一确定 16.393 秒后的快照。

相同 F3FB 的原生早期对照与延迟对照出现不同位置的局部材质变化。历史变化的 214 个像素中有 203 个新增槽 7 的焦痕权重，延迟对照的 64 个变化像素中有 61 个新增该权重。两组变化区域没有交集。保留原始生成结果，不以历史相机、落点猜测或差异图回填地表。额外的物理接触、角色、动画和特效也需要各自的初始状态和事件。`all_compared_records_exact` 和 `inputs_exact` 仍为 false。

这里只验证了该版本的沙地任务分支。尚未验证所有生态、任务类型、星球事件或其他密度档。场景运行后的局部变化、节点动画、全部可见性、物理碰撞与实时天气没有完整重建，整局严格比较仍有差异。
