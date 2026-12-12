# 独立读取关卡配置

本文对应本机 HellForge 的 HD2 build `25480438`。每局的源输入见 [行动和任务种子](generation_seed.md)。行星、地域、模板和任务规则还依赖该版本共用的静态数据。这里说明如何在没有游戏进程的环境中使用这些数据，以及已经能核对到哪一步。

## 静态资源的来源

`GenerationConfig(directory)` 读取已解包、尚未做地址重定位的 `generated_*.dl_bin`。本机的 18 张表由 [开发诊断器](../mod/trace_layout.h) 在生成前调用原版资源读取器导出，保存在 `build/independent-config/data` 下。安装目录里直接可见的同名文件另有封装，不能当作 LDLD 输入。首次取得这些明文配置仍需能读取原始资源的环境。仓库不分发游戏数据。导出后可以单独复制配置，读取时无需运行 HellForge、载入游戏 DLL、读取场景或过程记录。代码中的字段布局取自此版本的 `dl_library.dl_typelib` 和原版读取逻辑。运行 Python 不再需要类型库。

从仓库根目录用下列代码复算区域。示例只读取七项行动参数和静态表。

```python
from generation_config import GenerationConfig
from generation_seed import decode_seed, load_seed

cfg = GenerationConfig("build/independent-config/data")
fields = decode_seed(load_seed("examples/seeds/20261213_020622_348.json"))
print(cfg.parameters(fields))
print(cfg.territory(fields["planet_settings"], 178).u32(0x78))
```

第二个调用单独核对行星格子的分支。只要行动参数里已经有 `flag_c5`，生成就无需 `territoryIndex`。

## 文件格式

所有数值均为小端。普通表从一个 `u32` 条数开始，每条为 24 字节的 `<4s5I` 头和紧跟的正文。头依次是标识 `LDLD`、版本 1、类型名散列、正文字节数、64 位指针格式标志 1、保留字 0。类型名散列以 5381 起始，对每个 UTF-8 字节执行 `h = 33*h + byte`，末尾减 5381，结果取低 32 位。它与关卡资源的 64 位标识采用不同算法。

正文中的指针是相对本条正文开头的 `u64` 偏移，空值为全 1。嵌套结构的偏移基址也相同。字符串以零结尾。动态数组占 16 字节，依次为 `u64` 偏移、`u32` 条数和 4 字节填充。读取器对头、尾部、每次取值及数组范围做校验。

| 表名省略 generated_ 和扩展名 | 这个版本的组织 |
| --- | --- |
| stamp_settings | 单条 StampHashMap，无条数前缀。4096 个桶，2530 个非零键 |
| region_settings | 两段各带条数，先 75 个 GenerationRegionSettings，再 13 个 GenerationRegionGroup |
| planet_data、planet_region_settings、route_settings | 438、369、3 条。所有正文之后另有每条一个连续的 u64 键。planet_data 用高 32 位作为 planet_settings |
| zone_data | 版本 u32 = 3，然后是 90 条 ZoneSettings。末尾有两段各带 u32 长度的数组，元素宽度分别为 1 和 4 字节 |
| planet_territory_graphs | 11 个图。按布局标识查找 |
| location_groups、satellite_groups | 14 个地点组和 38 个附属地点组 |

## 从行星到地图参数

1. `LevelGenerationPlanetData+0x18` 的布局标识匹配 `SavedPlanetTerritoryGraph+0`。图的 `+8` 是步长 `0x88` 的 TerritoryCell 数组，后端 `territoryIndex` 从 0 开始。本机保留的六个可核对请求中，格子 `+0x78` 的 u32 值全部与 `flag_c5` 一致，包含同一颗星球的两个不同分支。格子 `+0` 和 `+0x7c` 各存三个 float32。
2. 原版 `+F71B17` 和 `+F71BE5` 依据该标志选择行星 `+0x60` 或 `+0x88` 的地域引用。引用 `+0x0c` 是从 1 开始的变体表序号。依照 `+FBCC35` 和 `+FBC740`，将所有地域组 `+0x30` 的子表按原顺序展开，步长 `0x30`。子表 `+0x20` 是步长 `0x38` 的变体数组。每个变体的 `+0` 指向名称，`+0x0c` 指向从 1 开始的地域序号，`+0x10` 是 float32 权重。
3. 一个地域从 `+0x93c` 开始内嵌 8 个模式，步长 `0x11c`。每项 `+4` 是权重，`+8` 是所需效果 ID，`+0x1c` 是地域标志，`+0x1d` 是生成模式，`+0xf0` 是 6 个地点分区权重。原版 `+FBC800` 在旧字段非默认或模式权重和为零时，仅启用首个模式，将 `+0x121c`、`+0x121d` 和 `+0x1224` 的选项写入。读取器在副本中执行相同转换。
4. 任务表每行 `+0x368` 给出允许的地域标志。先选适用变体，再根据标志和效果 ID 选择模式。`+1758D40` 和 `+1758FC0` 每次都从最初的 `mission_seed` 开始。权重先乘 1000，再按 float32 截断为整数。将 MMIX 推进一步，用完整的 64 位值对总权重取余，依序选择首个非零且累计权重达到余数的候选。布局重试不会重新选地域。
5. 该局杜尔根任务过滤后的变体权重依次是 850、0、1000、0、850。余数 219 对应 `region_sandy_mountain_islands`，地域序号 49、模式 0、标志 1。地域从 `+0x238` 开始有 16 个步长 `0x44` 的 SubRegionSettings，每项 `+0` 为类型，`+4` 为区域 ID，`+0x10` 为高度类别，`+0x20` 为允许地点的模式，`+0x24` 为 8 个区域 ID。
6. `LevelGenerationSettings` 的 `+0`、`+4`、`+0x0c`、`+0x48` 分别提供间距 16、路线间距 40、比例 0.6640625 和边距 174。原版 `+F714CF` 查得世界宽度 2048。普通任务距离比例按 `+F41DB3` 读取难度行的 `+0xf0 + 4*模式` 并乘 0.38。当前杜尔根示例为 0.38，均按 float32 计算。

`parameters` 返回初始值。已覆盖的任务 ID、难度和模式见 [读取器](../generation_config.py)。特殊场景、战役和实时修改器覆盖尚未完整还原。例如 `mission_kind=2` 只计算默认的 1 米半径除以半幅宽度，结果为 0.0009765625，不能据此推断该类任务最终区域的大小。

## 前哨站的初始分配

`StampHashMap+0` 是步长 `0x70` 的桶数组，桶 `+0` 存放 64 位模板 ID，`+8` 内嵌 0x68 字节 Stamp。Stamp 的 `+0`、`+0x10`、`+0x20`、`+0x30` 分别是圆、矩形、入口和样条数组，`+0x60` 是旋转模式。地点组 `+0x28` 是步长 `0x18` 的类别数组，各类别 `+8` 是步长 `0x1c8` 的 LocationStampInfo 数组。地点模板 `+8` 引用 Stamp，`+0x68` 给出权重，`+0x15e` 指定规模级别。载入时 `+FBE7DA` 会用非零的 `+0x190` 替换 `+0x198` 数组的首个分区标志。

[前哨站生成器](../generation_outposts.py) 的第一轮对应 `+F7E250`。普通任务难度表每行 `0x330` 字节，`+0x34 + 0x10*race` 有四个 u32 数量。阵营 3、难度 8 时为 1、1、2、0。按规模从大到小遍历。只使用地点组 `0x495d456d`，保留静态表顺序，按阵营、行星类型、难度、任务标签、禁用位和生效的分区过滤。该局三个规模的有效候选数为 4、11、10。第一次抽样和旋转各消耗一次随机数，下一次选型允许再次抽到同一模板。

重试时 `+F7F1FF` 会重算每档权重。用同档模板半径的最小值和最大值归一化得到 t，再把原权重乘以 `(1-t) + t*(a + (1-a)*0.01)`，其中 `a=max(0,1-重试次数*0.1)`。省略这一步会导致该局第二次重试的中型前哨站选错。第一轮三个尝试共 12 个位置的模板、标志、初始中心及旋转浮点位均与开发期对照一致。它们此时仍在地图中心，最终坐标由后续步骤确定。本轮实现仅覆盖普通任务、阵营 3 和单个有效分区。

```powershell
python -B -m unittest discover -s tests -p test_generation_config.py -v
python -B -m unittest discover -s tests -p test_generation_outposts.py -v
```

若本机未安装明文静态表，依赖这些表的测试会明确跳过。合成记录的边界检查、权重边界和难度数量测试仍可独立运行。
