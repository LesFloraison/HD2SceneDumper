# 资产调色的颜色、独立标量和矩阵

适用于游戏 build 25480438。F9 和独立生成都在 [asset_grading.py](../asset_grading.py) 中按组构建线性颜色变换。环境报告保留原始的 RGB 和独立标量 W，矩阵采用 RGB、色相、饱和度、明度、对比度及对比度中点。W 可以为 0、1.5 或其他非负有限值。W 偏离 1 时也应使用该组矩阵。

## 原始资源和输入布局

- `asset_color_grading.shading_environment_mapping` 中的颜色由 `SettingType_VectorScalar` 组合。以第 1 组为例，`0x76651adf` 是三分量颜色，`0x07504354` 是单独的浮点值。Filediver 导出的实体中，两者的 `shader_index` 分别为 0 和 3。第 1 组的色相另取自 `0x75a0f2f5`。
- 本地游戏包 `ee6b1ba7e22d71ed` 中的 `build_asset_color_grading_lut.shader_library` 对应 `0x27b2a9c61c3d46b7`。其原始 GPU 文件从第 1368 字节起，按 20 字节步长列出 25 组各六个变量。每项前三个小端 uint32 是变量名的 32 位标识、常量缓冲区字节偏移和字节数。150 项均与 DXBC 的 RDEF 一致。
- DXBC 位于该文件偏移 5032，长度 70964 字节，SHA-256 为 `86375d9866ecf7de79268a99f61b5a225f5789611bcd1cbe5f4fe0142d1ea0b0`。常量缓冲区 `c0` 共 816 字节，前 800 字节依次容纳 25 组参数，每组 32 字节。偏移 800 处是启用开关。

| 每组字节偏移 | 字节数 | 着色器输入 |
| --- | --- | --- |
| 0 | 12 | 线性 RGB |
| 12 | 4 | 色相 |
| 16 | 4 | 饱和度 |
| 20 | 4 | 明度 |
| 24 | 4 | 对比度 |
| 28 | 4 | 对比度中点 |

第 1 组的计算指令用 `cb0[0].xyz` 乘 `cb0[1].y` 生成颜色增益，用 `cb0[0].w` 乘 2π 生成色相角度。这里的寄存器 W 已经是色相。独立标量没有对应的常量位置。导入器保留原始标量以便检查，不额外将其乘到 RGB 上。

## 植被与散布材质

更新 Python、`foliage_materials.json` 和 UE 模块后，F9 导入和独立生成会自动使用同一套规则。已有地图的材质保存在各自的 UE 目录中。要更新旧场景，可选中原采集记录重新生成，旧关卡会保留。

Filediver 的 GLB 提供子材质 ID 和采样器，省略了父着色器 ID。过去仅按部分 SpeedTree 子材质匹配，漏掉的树、草和可破坏植被会走普通 PBR 路径，失去环境调色，还会把透光强度当成金属度。现在用游戏包中的父材质关联生成[材质表](../foliage_materials.json)。build 25480438 下该表覆盖 14 个近景父着色器和 305 个子材质。远景公告板和雪地散布有不同的贴图布局，不使用此表。

1. 先完成星球的材质和纹理替换，再根据最终材质查表。只解码采样器与 GLB 布局相符的已知着色器。未知资源保留原始处理路径。
2. Filediver v0.7.74 将 SRASM 的 B、G、A 打包成 ORM 的 R、G、B。保留环境遮蔽，粗糙度取 `0.045 + 0.955 * G`，金属度置零。SpeedTree 按原始 alpha 高六位解码透光，普通 unit 植被使用完整 alpha 乘材质强度，结果不超过 0.01 时置零。散布类法线要额外翻转切线空间 X。
3. 按最终材质的 `grading_group_id` 在线性空间应用当次任务的矩阵。`bush` 和 `scatter_dual` 还读取 `grading_group_id_trunk`，以 `1 - saturate(透光强度 * 100)` 混合树干色。其他散布程序即使声明了树干组也只读主组。组 0 直通，缺参数或环境未启用时跳过矩阵。一次导出内只复用解码后的贴图，每个材质独立绑定调色组，不改写共享底色。
4. 对有非白底部或顶部颜色的材质，UE 在分组调色后计算顶点相对实例原点的世界高度，按厘米转米，用 `pow(saturate(height_m / max(0.001, up_fade_distance)), up_fade_curve)` 插值两端颜色再乘到底色上。该步骤也适用于组 0。

`report.json` 的 `foliage_grading.families` 按着色器类型统计可见槽，包含小石块。`graded_slots` 只统计实际绑定矩阵的槽。`main_world_only_slots` 标记需要世界区域遮罩的槽，当前只重建主世界调色。这类材质有 12 个，区域边界附近可能有色差。UE 双面透光、贴图过滤、雾、风动和远景 LOD 也可能造成画面差异。

### 复查材质分派

日常导出使用仓库自带的表。开发者可以在项目根目录使用配置好的 Python 运行以下命令。第二条需要本机游戏包和 Filediver。第三条还需要独立生成配置，会把缺少的散布模型解到临时目录。

```powershell
python -B -m unittest discover -s tests -p "test_*materials.py"
python -B tools/generate_foliage_tables.py --check
python -B tests/check_foliage_grading.py --all-scatter
```

最后一项检查 438 颗星球的调色实体、28 个群系的散布注册、缓存中的可破坏植被、星球替换目标和代表性 GLB 转换。两个已知登记项在该版本游戏包中缺失，报告单独列出。此检查不启动 UE。切换游戏版本时需先核对父着色器、采样器及数量，再运行不带 `--check` 的生成命令更新表。

## 矩阵验证范围

在本机 438 条星球设置中找到 30 个不同的资产调色实体。750 组颜色有 32 组标量偏离 1，范围为 0 到 10。第 17 组 `grass3` 在全部 30 个实体中都缺少色相，因此继续跳过。其余 720 组按表中布局填充常量，使用 D3D11 WARP 执行原始计算着色器，读取 `u0` 的 100 个 float4。每组四行的前三个分量与 Python 矩阵的最大绝对误差低于 0.000003。可以运行 `python -B -m unittest tests.test_asset_grading` 检查固定样本。

以上核对覆盖了资源绑定表、输入布局和矩阵计算。未直接采集游戏进程在该帧提交的常量，无法排除引擎在提交前对颜色进行额外处理。`terrain_shading.live_gpu_lut_verified` 仍为 `false`。
