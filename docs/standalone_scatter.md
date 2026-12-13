# Durgen 植被散布

本页记录 HD2 build 25480438 的 sandy/default 分支。历史关卡中有 420,820 条程序化散布和 6,213 条预置静态树。两者共用导出格式，生成路径不同。

* `generation_scatter.generate` 从前序高度、材质与区域栅格计算程序化部分，历史样本的 420,820 条记录及其顺序逐字节相同。
* `generation_scatter_static.expand` 从前序 stamp 及关卡资源展开静态树的合法分组。2,547 条在该图层的选择中固定出现。对剩余分支，已验证存在满足整组约束的选择，可以解释历史静态树的全部资源 ID、顺序、水平位置或支点以及缩放。尚未还原实际的分组随机状态和贴地算法，不能据此生成静态树尾段。

这些是**单阶段验证**。复核历史样本时用该样本中的栅格与 stamp 作为前序阶段的边界输入。要从初始关卡设置独立生成整局，仍需前序生成器提供同样的数据。散布代码没有运行游戏，也没有调用游戏模块或拿历史实例作为预测输入。

## 运行

以下命令在仓库根目录执行。第一条独立核对静态表，第二条核对程序化前缀和静态树分组覆盖。静态资源通过 `settings.json` 中的 Filediver 和本地游戏目录读取。`--levels` 允许复用已有的原始 level 主数据，缺少的文件由 Filediver 临时读取。

```powershell
python generation_scatter_tables.py build/independent-config/sandy.bin
$sample = "captures/20261213_020622_348"
python generation_scatter_check.py $sample --sandy build/independent-config/sandy.bin --reference $sample --stamps "$sample/stamps.json" --levels build/independent-config/levels
python -m unittest discover -s tests -p "test_generation_scatter*.py"
```

独立写出前缀时，输入目录仅需三个栅格文件。`--output` 要求目标文件尚不存在。省略 `--sandy` 会使用经核对的随库常量，无需游戏或另行采样。

```powershell
python generation_scatter_check.py build/my-rasters --output build/procedural.bin
```

从 Python 接入的示例

```python
from generation_scatter import generate
from generation_scatter_tables import from_binary
from pathlib import Path

rules = from_binary(Path("build/independent-config/sandy.bin").read_bytes())
records = generate(height, material, zone, radius_m=680, density_tier=2,
                   active_filter=3, zone_palette=(51, 53, 54), species_rules=rules)
```

## 配置表与输入布局

所有二进制数值均为小端。sandy 的星球标识为 `0x850b200c`，默认区域标识为 `0xf2760503`。游戏模块的 sandy 注册函数位于 RVA `0xcea920`。其中 `0xcedb7c..0xcef228` 的每组注册依次引用一个物种和一张材质区间表。`sandy.bin` 是该版本起始 RVA `0x2a42000`、长度 `0x4d000` 的配置数据片段。读取器只访问下列字段，忽略无关数据和指针。整段可能包含随进程变化的地址，应比较解析后的表。

| 数据 | 位置或格式 | 作用 |
| --- | --- | --- |
| 周期点阵 | RVA `0x2a425a8` 的 `u32, f32, f32` | 边长 32 格、间距 1 米、期望最小距离 1 格 |
| 物种 | RVA `0x2a443c0 + i * 0x2860` 开始的 `u64` | 26 种 SpeedTree 资源 ID，注册顺序决定输出顺序 |
| 区间表 | `generation_scatter_tables.RULE_RVAS[i]`，每物种 32 项 | 材质槽序号即项目索引，每项 20 字节 |
| 每项 | `u16 lo, u16 hi, f32 sMin, f32 sMax, u32 rot, u32 filter` | `hi > lo` 时启用，概率区间两端都包含。缩放范围、朝向模式 3 和过滤值在同物种内一致 |
| 高度 | `height.u16`，4096² 个 `u16` | 归一化到 0 至 1，再乘 1,000 米减 500 米 |
| 区域 | `zone.u32`，4096² 个 `u32` | 位 27、22、17 起各 5 位为三个调色板索引，位 12、7 起各 5 位为前两项权重，低 7 位是密度门限 |
| 材质 | `material.u32`，4096² 个 `u32` | 位 26、21、16 起各取 5 位材质槽。低两字节从高到低分别给出第二、第三项权重，第一项为 255 减二者 |

原始配置和先前的 `HF_analysis/out/all_biomes_scatter_rules.json` 均可通过 `generation_scatter_tables.py` 检查。两者与 `generation_scatter_rules.SANDY_DEFAULT` 的 26 个物种和 61 条有效区间逐项一致，缩放按 float32 位模式比较。关卡过滤值 3 接受通用值 0 和本过滤值，实际启用 17 种。调色板 ID 51、53、54 在本例都落入 default，其他调色板会报错。

## 程序化计算

1. 坐标单位为米，原点位于 2,048 米正方形中心。每轴 UV 为 `坐标 / 2048 + 0.5`。栅格第零行对应正 Y 方向。
2. 随机状态为 64 位。PCG XSH RR 先用旧状态计算输出，再执行 `state = state * 0x5851f42d4c957f2d + 1`，保留低 64 位。坐标种子取 `int64(x) OR (int64(y) << 32)` 的连续两次输出，先低字后高字。负 X 的符号扩展会覆盖高字，因此西半侧某些单元格的种子与 Y 无关。
3. 为 32×32 的每格生成两个浮点偏移，按行执行十轮原地松弛。遍历八邻格，对距离小于一格的点沿连线推开差距的一半，越界邻格按周期取样。每次更新立即生效。
4. 按 Y 再 X 遍历 16 米单元格。先按以索引乘 16 为中心的半宽 8 米包围盒裁剪，再把同一索引乘 16 作为枚举点的角点。保留半径 680 米圆内的点。点阵种子与单元格种子异或后产生四个随机字。
5. 第一个字的低 3 位与画质档 0、1、2、3 的门限 2、4、7、7 比较，低 5 位用于区域选择，第 5 至 11 位用于密度。第二个字低 8 位选择材质，第 8 至 23 位选择概率区间。区域与材质按 UV 乘边长减一后截断到整数像素，权重边界为小于等于。
6. 高度做双线性插值，在正负一个纹素 UV 偏移处做中心差分，归一化得到上轴。第三个字决定绕上轴的旋转角，使用四元数旋转归一化的 `Y × up` 得到右轴。第四个字控制线性缩放。单精度运算顺序影响最终字节，Windows 下仅用系统 C 数学库的 `sinf/cosf`。非 Windows 回退到双精度三角函数后转单精度，部分右轴分量可能有尾数差异。
7. 按物种稳定排序。同一物种内保留单元格、点阵枚举顺序。每条记录 56 字节，依次为 `u64 resource`、`f32 xyz[3]`、`f32 scale`、`f32 up[3]`、`f32 0`、`f32 right[3]`、`f32 0`。验证器逐条比较 ID 和全部 12 个浮点数的位模式。

下表使用每个样本自身的栅格验证同一算法，Windows 下均为 420,820 条全字节一致。不同采样时刻的上游栅格可导致不同摘要。

| 样本 | 程序化前缀 SHA-256 |
| --- | --- |
| `20261213_020622_348` | `9e3b928a599b15946bb195c9dc6ae3fa2bc70189c8759cd9c93caa57f50f8da6` |
| `20261213_024229_057` | `ad7bdcb24bef6cab573f0b4288fc53ca881a0bae82585c529184abc627f4c225` |
| `20261213_025757_033` | `a53fe0ef5a4eab30c966e99af402d77b766bc1aa850d7bf1fb2f44f4aa0d191e` |

## 预置静态树

原始 level 主数据内，`+0xbc`、`+0xc0` 的两个 u32 指向直接 SpeedTree 表的起止。表以组数开头。本例每组为一个 u64 资源、一个图层数、图层哈希、起始索引、结束索引和实例数，后五项均为 u32。每条实例占 48 字节，前四个 f32 是局部 xyz 和缩放。读取器限定单层 `Default`，哈希为 `0xcd121f4b`。

level 的 `+0x94` 与 `+0x98` 分别指出外部与嵌入式 prefab 按层划分的索引范围。每条记录是图层哈希、起始和终止下标，末端不包含。先按 stamp 的顺序，再按直接树、嵌入 prefab、外部 prefab 的顺序展开。原始 prefab 的四张表采用相对偏移，表头两个 u32 为数量和首项偏移。

| prefab 字段 | 步长 | 含义 |
| --- | --- | --- |
| `+0x18` | 72 | 引用其他 prefab 的资源 ID 和局部变换 |
| `+0x1c` | 56 | 每棵树的 u64 资源 ID、局部 xyz、缩放、四元数及地形附着字段 |
| `+0x24` | 12 | `f32 weight, u32 index, u32 kind`。类型 2 为树、3 为嵌套引用、4 为备选组、5 为组内选择 |
| `+0x28` | 60 | 分组范围。前 12 个 u32 按起始索引和数量成对描述单位、网格、引用、树、备选组和组内选择。随后两个 u32 与一个 f32 描述权重表开始、数量和权重和 |

本例的 1,611 个 stamp 使用 96 份 level。展开后有 2,253 个涉及静态树的放置点，所有分支合计 16,274 条候选。对整组倾斜的 prefab，保持局部位移并预测共同支点。比较器在预测结束后才打开静态尾段，用观测朝向反推支点做校验。其余树直接比较世界 XY。位置误差要求小于 1 毫米，缩放误差至多 0.000001。

校验按顺序维护各合法分支可抵达的前缀长度，禁止从不同分支各取几棵拼成一组。完整 6,213 条记录满足此约束。比较器只返回可达性，不返回分支路径。该结果没有验证 Z、贴地朝向或实际随机选择，不能把候选直接填入 UE。

## 独立生成区域图

`generation_material_check.py` 读取 `generate_layout.py` 生成的布局，使用自动选出的尝试、网格角点的路线归属、最终路线区域及已生成的 stamp。下面的命令在 Windows、MSVC x64、Windows SDK 和支持 D3D11 的 GPU 上执行。计算所用 HLSL 在 `generation_material_gpu.cpp` 内，由本机 D3DCompiler 编译。它没有加载游戏模块或游戏着色器。配置中的 Filediver 只读取本地静态资源。

```powershell
.\generation_material_build.ps1
$layout = "build/independent/layout.json"
$sample = "captures/20261213_020622_348"
python generation_material_check.py $layout --gpu build/generation_material_gpu.exe --reference $sample
python generation_material_check.py $layout --gpu build/generation_material_gpu.exe --reference $sample --scatter-rasters $sample
```

第一条验证命令先生成整张区域图，再打开历史 `zone.u32`。可加 `--output` 写入一个新文件。第二条还把新生成的区域图和指定目录内的高度、材质栅格送入散布算法。传入目录替代布局 JSON 并指定 `--seed` 时进入隔离模式，只对上游的 `region_trace.jsonl` 和 `stamp_trace.jsonl` 结果做栅格化。

1. Op 76 每个常规网格多边形选第一条边的第一个顶点作锚，按其余各边构造三角形。每个顶点携带三个区域调色板下标及二元重心坐标。本例调色板依次为 51、53、54。
2. 将两个插值权重分别限制在 0 至 1。若二者之和超过 1，按和归一化。剩余权重属于第一顶点。相同区域的权重折入首次出现的位置，剩余位置清零。按下标排序时保留相等项的交换顺序。量化前两项权重到 5 位并截断。密度初值 127。
3. 解析 `level` 的 `+0x84` 图层表。表首为数量，条目为图层 hash32、起始和结束下标。使用 `terrain` 和 `terrain_desert`。单位数组自 `0x100` 开始，步长 96，`+0x10` 为 u64 资源，`+0x20` 为位置、四元数和缩放十个 f32。先应用该局部变换，再应用 stamp 变换。
4. 单位 `+0x68` 指向地形组件表。表头为 u32 个数和首项偏移。当前版本每个地形单位只有一个组件。组件从六个 float32 局部边界开始，`+0x44` 和 `+0x22c` 各是 u64 纹理资源、u32 边长、u32 类型，分别对应类型 1 的高度图和类型 3 的材质图。最高分辨率高度图取纹理的 stream，若无则取 gpu。局部材质图来自 gpu。
5. 以半米为网格间距对世界像素中心做逆变换。设局部位置为 `(x,y)`、局部纹理边长为 N，则以纹素为单位的 UV 为 `(N/2+2x,N/2−2y)`。散布密度着色器再加 `(−0.5,+0.5)`，截断并钳制至边界。若该处局部材质第 31 位为 1，将世界区域图最低 7 位清零。此步骤采用本分支的满密度默认纹理。

历史样本中，参与密度计算的 95 种局部地形材质有一种带上述标记。其 210 个局部纹素映射到世界图中的 209 处像素。独立布局计算出的全部 16,777,216 个 u32 与历史区域图相同，SHA-256 为 `ecac9f2ac494ddf011568fce988d96d07fe115da7770821159c576d72107684f`。若不指定 `--gpu`，NumPy 使用软件插值，本机对照中区域编号和密度仍全部一致，8,360 像素的权重差一个量化等级，校验会按实际差异报告失败。

## 高度栅格的阶段验证

Op 147 先将第 1 高度组各路线细胞按中心和未焊接边绘到 512²。两次 2×2 最大值降采样后得到 128² 的内侧标记。外侧逐像素搜索半径 8 范围内最近的相反标记，用 `0x5f375a86` 的单步倒平方根近似计算距离，再按 `1−(d−0.5)/7.5` 写 R8。内侧保持 1。双线性采样前先翻转 Y，再乘纹理边长减一。

Op 60 的常规网格高度由角点标量乘 512 米得到，扇形中心为各边中点的平均值。若某端点标志位 1 置位，该点高度覆盖中心，按遍历顺序保留最后一个。第一个端点标记还会覆盖同边第二个端点。细分网格使用三角形的原始边端点 XY，Z 取相应焊接顶点。两层都按单精度加法混合。

Op 64 依次在 4096²、2048²、1024²、512² 做双向五抽头高斯滤波，每一级从前一级滤波结果线性降采样。合成时只读后两级，按相同权重在 4096² 输出。Op 92 第一次回读再用四个线性样本平均得到 1024² 的 R32 高度。D3D11 指令的加法顺序会影响最后几位。

默认从生成的布局和静态参数计算 5,849 个角点标量和标志、几何及细网格高度。先生成再打开参考回读逐位比较。要验证前两次被拒绝的尝试，生成布局时需传入 `--all-sites`。仅在隔离测试时额外指定 `--grid-trace $trace`，改用诊断记录里的角点标量和标志。

```powershell
$trace = "build/generation/20261213_111800_768329"
python generation_height_check.py $layout --reference $trace --all
```

此样本的三次尝试各有 1,048,576 个浮点像素，两种模式下均全部逐位相同。被接受的第 3 次尝试的首次回读 SHA-256 为 `5526c41ae9f0342c596bba1478a1fbca29502356ddf17bc1be314e60f7e3d1a6`。通过 `--full --output <新文件>` 代替 `--reference` 可保存四级平滑后的 4096² R32 基底。该基底还要经过道路、解析 stamp、区域噪声、局部地形和远景合成才能得到最终高度。
