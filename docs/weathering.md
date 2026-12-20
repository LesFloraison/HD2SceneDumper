# 地表和模型的 Weathering 还原

适用游戏 build 25480438 和 UE 5.6。更新 Python 代码、`weathering_resources.json`、`rock_params.json` 和 UE 模块后，新 F9 导入和独立生成会自动启用。F9 模组 0.3.0 已记录所需的静态环境组件。旧地图中的材质图存储在各自的 UE 资源中，需要重新导入快照才能更新。每个作业使用独立的关卡目录。

## 输入和资源选择

1. F9 从 `environment.json` 读取 Weathering Resources、资产调色和材质湿润度。优先使用通过快照关联校验的任务种子。缺少种子时，按投影器和植被证据缩小候选范围，只应用所有候选星球共有的替换。独立生成直接使用 `terrain.json` 的 `resource_overrides`、`asset_grading_entity` 和 `weathering_entity`。旧独立快照可用校验过的 `independent.json` 和本机静态配置补取两个实体。
2. 先选择目标材质和父着色器，再解析目标采样器的贴图重定向。色图用 sRGB，NAR 用线性原始通道，RG 表示法线分量，B 和 A 分别承载遮蔽和粗糙度。具体使用方式由对应着色器决定。贴图缓存按游戏版本、Filediver 和纹理 ID 隔离。覆盖层、区域图及调色矩阵均在计算 UE 材质键之前写入。
3. 岩石和原木保留原有局部三平面底层，覆盖纹理按世界位置投影。覆盖量、坡向、高度、厚度、AO、积污和区域权重共同影响边界。局部覆盖量大于零时，即使全局环境量为零或材质厚度为零，岩石仍可出现附着。积雪变体使用独立的 PNRB 切片、雪面参数及闪光贴图。
4. 匹配树皮着色器时，使用 UV0、树干高度衰减、法线朝向及材质自身的调色组。未确认的树叶程序不会因存在同名参数而自动染色。平台、殖民地、混凝土、PBR 和 LUT 材质使用全局覆盖与积污。按已核对的公共计算重建积污，保留原底材法线、粗糙度和遮蔽。实际绘制变体、局部湿润及部分材质的细节响应仍有近似。
5. 地表根据父材质及层参数选择覆盖或积雪。道路、人造草和混合积雪各自采样原始遮罩。区域贴图的绿色通道由对应区域材质及权重估计，原始 `zone.u32` 的索引值不能当作覆盖强度。缺少可信区域信息时，仅跳过依赖该输入的贡献。区域模糊、笔刷透明度和顶点权重与原始 GPU 输出可能不同。

## 如何核对一次导出

查看转换目录的 `report.json` 和 `job.json`，再对照 UE 中的同一机位。

| 位置 | 用途 |
| --- | --- |
| `weathering_redirects`、`weathering_environment` | 记录任务或生态来源、替换数量、环境组件、纹理 ID 和可用贴图 |
| `weathering.families` | 按可见材质槽统计绑定、正局部强度、仅积污、零强度、占位和缺失等状态 |
| `weathering.unavailable_grading_groups` | 请求的覆盖调色组缺少可用矩阵。保留覆盖颜色并跳过该矩阵 |
| `terrain_weathering.layers`、`terrain_weathering.masks` | 地表分层状态及区域、踩踏、湿润、水洼、融雪来源 |
| `terrain_blend.snow_layers`、`terrain_weathering.mixed_snow_layers` | 纯雪层和在底材上叠加积雪的层分别统计 |
| `terrain_blend.linear_minimap_layers` | 北极冰面独立使用小地图替代贴图，其他层保留高度混合和覆盖 |
| `weathering_errors`、`weathering_missing_textures` | 可选资源解码失败的原因及未取到的纹理 ID |
| `assets[].materials[].weathering_info` | 对照源材质、最终材质、父着色器、变体和单槽状态 |

`weathering_redirects.origin` 为 `f9_seed` 时已确定具体星球，为 `f9_biome` 时使用单个生态内的共有替换，为 `f9_common` 时仍有多个候选生态。比如 arctic_coldrocky 与 cyberstan 共享岩石数组，但部分道路材质不同。遇到 `f9_common` 时，`rock_binding.planet` 只表示岩石数组的来源，不能用它推断整张地图的生态。独立生成的来源为 `resource_overrides`。

`weathered_slots` 统计启用了 Weathering 输入的可见槽，排除方向权重全零的服装。已绑定的程序可在坡向、纹理门槛或全局量作用下输出零。该计数和 `positive_local` 都不能用来估算屏幕覆盖率。仅有同名属性但没有验证过采样程序的槽标为 `no_verified_program`。

## 材质实例和同机位调试

在 UE 材质实例的 Weathering 组中，`WXCover`、`WXDirt`、`WXZone` 默认均为 1。设为 0 可分别关闭附着、积污、区域贡献。`WXDebug` 为 0 时正常着色，为 1 时在底色输出附着强度，为 2 时输出积污强度。地表材质也有对应的覆盖及区域开关。服装和披风有正负方向两组权重，缺少实例信息时维持静态值。

在 PowerShell 中用已验证的采集目录替换下面的示例路径。预览仅在独立的离屏进程里临时切换材质，保持已保存的关卡不变。

```powershell
$source = '.\captures\20261216_115819_874'
.\Preview.ps1 -Capture $source -CapturedView -Name Lit
foreach ($buffer in 'BaseColor','WorldNormal','Roughness','MaterialAO') {
    .\Preview.ps1 -Capture $source -CapturedView -Name $buffer -Buffer $buffer
}
foreach ($mode in 'CoverMask','DirtMask','NoCover','NoDirt','NoZone','Off') {
    .\Preview.ps1 -Capture $source -CapturedView -Name $mode -MeshWeathering $mode
}
```

`-MeshWeathering` 只切换已接入的实例网格。两种 Mask 预览自动切到 Base Color，地形和未接入的物体仍显示自身底色。独立生成没有保存游戏相机时可省略 `-CapturedView`，通过 `-X -Y -Z -Pitch -Yaw` 指定机位。

## 实时输入与已知限制

- 旧 F9 与独立生成的初始状态都没有逐帧 GPU 印迹、衣物冲洗或实例污损历史。缺少的状态标为未知。服装默认方向权重全零时不附加污迹，依赖实时洗刷、融雪和雪控制的特殊分支保留未支持状态。已采集的全局湿润度可在 UE 粗糙度上近似显示。
- 北极冰面槽 10、11 未复现原着色器的扭曲、视差和雪遮罩。扰动雪槽 9 缺少位移图时采用中性高度。其他无法识别的活动地表层仍可能触发整图权重混合，此时报告会给出 `height_blend_unavailable` 及 `terrain_blend.reason`。参见[积雪和冰面](standalone_config.md#积雪冰面和阵营投影器)。
- 若有同一场景已配准的数据，可选的 `terrain.json` 字段 `terrain_weather_masks` 接受 `zone`、`terrain_trample`、`wetness`、`puddles`、`snow_melt`。每项包含快照内的 PNG 相对路径 `file`、`row_zero` 为 `+Y`、米制范围 `world_extent_m` 和米制中心 `center_xy_m`。方形线性纹理单边 2 至 8192 像素。区域图必须包含 G 通道、覆盖 2048 米并以原点为中心。其余图读取 R。踩踏图还需按 shader 材质索引提供 `min_max_by_material` 的上下界。缺失输入不会由天气名称补造。
- 第 17 组 grass3 的色相字段缺失，仍跳过该组。游戏的调色着色器每组分别接收 RGB 和色相，导入器会保留环境中的独立标量 W，即使 W 偏离 1 也会为字段齐全的组计算矩阵。尚未验证引擎提交前是否预乘 W。详见[资产调色与原始着色器核对](asset_grading.md)和[现场光照还原](rendering_alignment.md)。

## 开发检查

```powershell
$python = (Get-Content .\settings.json -Raw | ConvertFrom-Json).python
& $python -B -m unittest discover -s tests -p 'test_*weather*.py'
& $python -B -m unittest tests.test_ground_blend tests.test_snow_zone tests.test_snow_resources
& $python -B tools/generate_weathering_tables.py --check
```

最后一项需本机静态配置、游戏和 Filediver。便携表只包含资源标识及参数，普通 F9 导入无需重建。升级游戏后应重新检查父材质、区域表版本、调色属性与贴图通道，避免沿用旧版的判断。
