# 独立生成网格、路区图与初级高度分组

本页限定在 build 25480438 的普通地图（map type 0）。代码只需要 Python、NumPy 和对应的源设置。没有本地游戏进程时，也能用测试中的六个标量设置检查两个图和高度分组。图中的 XY 单位是米，坐标原点和轴向沿用游戏的生成空间。

## 输入与接口

`seed` 是该次尝试的 uint32 关卡种子。失败后由 `generation_passes.retry_seed` 递推下一轮。世界边长、两个站点间距、范围比例、任务半径比例及额外距离来自生成设置。示例为 Durgen，二进制配置表通过 [DataLibrary 读取器](standalone_config.md) 打开。

```python
from generation_config import GenerationConfig
from generation_grid import predict_grid
from generation_routes import predict_routes
from generation_voronoi import build_diagram
from generation_voronoi_regions import basic_heights, paint_corners

cfg = GenerationConfig("build/independent-config/data")
region = cfg.records("region_settings")[48]  # 本例选择的区域，表索引从 0 开始
seed = 0x2392a894
bounds, sites = predict_grid(world=2048, spacing=16, fraction=680/1024)
grid = build_diagram(sites, bounds)
p = predict_routes(seed, world=2048, spacing=40, fraction=680/1024,
                   mission_fraction=.38, margin=174)
routes = build_diagram(p["sites"], p["bounds"], routes=True)
boxes, owners = paint_corners(grid, routes)
heights = basic_heights(seed, grid, routes, region)
```

`Diagram.sites`、`vertices` 是 XY 列表。`cells[i]` 与 `vertex_edges[i]` 分别是站点和顶点的有序邻边 ID。`edges[i]` 含两端点坐标 `points`、两个顶点 ID `vertices` 与两个相邻区域 ID `cells`。边界外的区域 ID 为 −1。`neighbors(i)` 保留边顺序并排除边界外项。ID 与站点原始输入顺序无关。

## 图构造

1. op 37 与 op 7 使用各自的站点，先按 Y、再按 X 递增排序。在正方形内逐站点求距离半平面的交，保留每条边对应的相邻站点。裁剪后的最大外接半径为 R 时，距离大于 2R 的站点不可能再切入多边形。正方形边界交点用 float32 归一化垂直平分线重算（`game.dll+0xC0EF90`）。
2. 每个站点从中点方位角最小的内部边起，按逆时针处理，角度范围为 [0, 2π)。首次出现时分配区域和边 ID。共边按平分线主轴方向定向。引擎的扫描线算法与 [jc_voronoi 的公开实现](https://github.com/JCash/voronoi/blob/fc9ed1ce66/src/jc_voronoi.h) 具有相同的排序约定。本项目用独立的半平面裁剪算法构图，无需加载该实现或游戏二进制。
3. 网格顶点从每个单元第一条边和第二条边的公共端点开始，按首次出现顺序反向编号（`+0xC12090`、`+0xF3FE51`）。路区端点先取整到米，相距小于 1.1 米时共享顶点（`+0xFD0751..+0xFD0A1D`），边仍保留取整后的原始端点。op 18 将路区邻边按中点相对站点的有符号方位角排序。
4. op 117（`+0xC18235`）为每个路区分配一个 32 字节子区记录。+0 为类型 ID，+4 为高度组，+8 为特殊区域索引（初始 −1），+12 为地貌单元类型，+24 指向路区。路区 +0x88..+0x94 的包围盒取所有原始端点的 xmin、ymin、xmax、ymax。op 121（`+0xC1844A`、`+0xF38070`、`+0xF251F0`）按极角排列去重后的端点，以绕数测试包围盒内的网格顶点。每个顶点的归属是一个 uint16，初始值 0，后命中的路区覆盖前者。

## 初级高度

op 116 的输入为 `generated_region_settings.dl_bin` 选定行和本轮关卡种子。以下偏移从 LDLD 记录体起算。

| 偏移 | 格式 | 含义 |
| --- | --- | --- |
| 0x18、0x14、0x10、0x0C | 4 个 float32 | 依次为高度组 1、2、3、4 的权重 |
| 0x1C | float32 | 单层二维 simplex 噪声的空间频率，乘 0.001 后应用到米坐标 |
| 0x20 | float32 | 用下一次均匀抽样替代站点噪声的概率 |
| 0x80..0x15F | 8 × 28 字节 | 规则首字节为特殊区域类型，规则 +24 的位 1 置位时强制分到组 1 |
| 0x684 | uint8 | 位 0 置位时禁用普通分组算法 |

噪声采用 [Ken Perlin 的标准置换表](https://cs.nyu.edu/~perlin/noise/)。在 `+0xF286D0`，以 uint32(seed + 0xEF5) 初始化 MMIX，i 从 255 递减到 1，与下标为随机高 32 位模 i 的元素交换。二维 simplex（`+0xF39F80`）对每个三角形的三个角计算梯度衰减，哈希值低六位小于 4 时主分量为 X。输出归一化为 (noise + 1) / 2。网格顶点的标量场存入 `heights["noise"]`，路区站点的标量场存入 `heights["values"]`。

分组（`+0xF36A80`）独立使用 `generate_subregion_height_group_basic` 的随机流。未强制的站点按 0x20 的概率抽样替换标量，随后截到 [0, 1]，乘权重和，取累计权重严格大于它的第一个组。输出 `heights["groups"]` 中 1..4 为组号，−1 表示没有命中。Durgen 本例仅有组 1 和 2 的权重非零，特殊区域规则没有强制分组。其他配置若存在强制分组，需要提供 op 118 推导的 `special_types`。

## 按原生观测验证

```powershell
python -B -m unittest discover -s tests -p "test_generation_voronoi*.py" -v
python -B generation_voronoi_check.py build/generation/20261213_034843_888737 --seed 0x2392a894 --attempts 3 --mission-fraction .38 --margin 174 --region-config build/independent-config/data --region-index 48
```

第二条命令使用本地可选诊断。比较器单独读取 `grid_voronoi.jsonl`、`route_voronoi.jsonl` 和 `region_trace.jsonl`。未传配置参数时只检查两个图。测试使用原生记录的 SHA-256 摘要，包含图行顺序、float32 位模式以及每一条有向关联，区域摘要依次拼接 float32 包围盒、uint16 归属、float32 噪声和 int32 高度组的连续小端字节。

| 尝试种子 | 路区 | 路区顶点 | 路区边 | 高度组匹配 | op 116 抽样次数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0x2392A894 | 433 | 858 | 1290 | 433/433 | 536 |
| 0x5EF27D97 | 423 | 835 | 1257 | 423/423 | 534 |
| 0xA587EAA0 | 411 | 811 | 1221 | 411/411 | 518 |

三次网格各有 5680 个站点、5849 个顶点和 11528 条边。两个图所有行、路区包围盒、第一轮 op 121 的全部归属和 op 116 的全部顶点噪声逐位匹配。观测点位于完成的 pass 之间，若在后续改写高度组后才获得首个样本，比较结果也会反映这些改动。

这里验证到路区初始分组。不同种子下的退化共圆站点、多候选近距离合并、其他地图类型、地点与特殊区域约束、op 164 定型之后的图以及最终高程均需单独验证。初级高度组和噪声不能直接当作 UE 高度图。
