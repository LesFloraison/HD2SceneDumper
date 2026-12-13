# 从历史行动到关卡生成输入

适用本机离线 HellForge，游戏 build `25480438`。这版游戏给关卡生成器的直接输入是 **F3FB 十六进制串**。它在生成前已经包含有序的任务目标、星球和难度等选择。后端的 `Operation_Create.seed` 只决定其中一部分。两个同星球、同阵营的行动也可以有完全不同的任务和地形。

## 从后端的两份请求开始

[独立生成器](../generate_independent.py) 与 [operation_source.py](../operation_source.py) 共用行动创建和任务开始请求解析器。它只读这两份开局 JSON、离线战争静态 JSON 与游戏静态表，不调用游戏、后端或生成器。下例中的相对时间只用于恢复指定时刻的天空，可同时省略最后三个时间与槽位选项。输出目录须为新目录。

```powershell
$requests = 'build/session-archive/0b8422d7da704b34bbdefd2e8ab64e97/backend/mission-bodies'
python -B generate_independent.py --requests "$requests/180445277-Operation_Create.json" "$requests/180537769-Operation_Mission_Start.json" --mission-ms 201197 --view-ms 245776 --active-slots 0 --output build/independent/from-original --ue
```

`--requests` 与 `--seed` 二选一。直接生成时，`independent.json` 下的 `operation.recipe` 是七项输入，同行保留战争效果来源、行星序号与领土序号。用 `--context` 指定[帧时钟或经过毫秒数](standalone_clock.md)时，程序核对领土与战争起始秒数，并要求省略 `--mission-ms`、`--view-ms` 和 `--active-slots`。也可以先单独导出七项输入。

```powershell
$inputDir = 'build/independent/from-requests'
python -B operation_source.py --create "$requests/180445277-Operation_Create.json" --start "$requests/180537769-Operation_Mission_Start.json" --mission-ms 201197 --view-ms 245776 --active-slots 0 --output $inputDir
python -B generate_independent.py --seed "$inputDir/recipe.json" --context "$inputDir/context.json" --output build/independent/from-requests-scene --ue
```

* `Operation_Mission_Start.operationId`、`planetIndex`、`warId` 联合选中 `Operation_Create.operations[]` 中唯一一项，取 `seed`、`difficulty`、`operationSettingsId`。用 `missionIndex` 在其 `missions[]` 中核对任务，当前支持非联合行动、非特殊区域的普通任务。目标局的行星序号为 152，战争序号为 801，任务序号为 2。程序不导出参与者标识。
* 默认从本机 `app/backend/HellForge.LocalBackend.exe` 读取内嵌的冻结战争 JSON。`--war` 也接受相同结构的 JSON 或带 `snapshot` 外层的快照。核对战争编号，按 `warInfo.planetInfos[].index` 取 `settingsHash`。这份冻结数据的 `status.time` 是 84024080 秒，另一个时间点下载的战争快照可能不同。
* `territoryIndex` 178 查静态领土表，取 `TerritoryCell+0x78` 的 u32 与 0 比较得到 `flag_c5`。`placementNodeIndex` 22 不是领土格子号。后台操作、行星与静态表足以确定这个分支。
* 本局按未加自定义效果的离线战争计算。该行星没有激活的行星、空间站、选举或全局效果，得 `effect_ids=[]`。若存在可能改变任务的效果，当前入口要求用 `--effects` 明确提供最终的有序游戏效果键。后端的效果序号不能直接代替游戏效果键。服务器私有修改不一定保存在两份请求中。
* 分步运行时输出的 `recipe.json` 是下文七项，`source.json` 含逐字段推导结果与 F3FB。可选的 `context.json` 使用战争时钟、领土和经过毫秒数，`active_sky_slots` 是观察时刻可见的背景船槽位。本局请求只有一位参与者，按离线单人场景取槽位 0。详见[天空推导](standalone_sky.md)与[天气周期](standalone_weather.md)。

本机已从两份原始请求独立得到本页示例，计算出的 75 字节与历史引擎记录完全相同。旧的 `generation_seed.py --capture` 用于反查与核验，单独提供七项输入时无需保留会话文件。

## 静态行动表

本版本使用已有的静态表导出生成两份 JSON 及两份小端二进制配置。首次准备时，在完成 [LDLD 与关卡准备](standalone_layout.md#本机复算)后执行以下命令。这里的三个源文件为本机另存的静态导出，普通的 LDLD 表准备命令不会生成它们。

```powershell
python -B prepare_mission_rules.py --source .cache/gen --config build/independent-config
python -B generation_seed.py --config build/independent-config --seed examples/seeds/20261213_020622_348.json
```

`tables.bin` 依次包含 162 条 0x380 字节的任务行、0x9000 字节的目标区（首行保留）、11 条 0x330 字节的难度行和 9 条 0x40 字节的公司记录。`operations.bin` 从首字节起有 25 条 0x490 字节的行动行。`level.bin` 为同次导出的模块映像，读取其中的目标名称、任务允许的地域标志和下列两组数值表。投影程序通过首个目标名称定位字符串区，并逐个核对名称散列，结果不包含指针、机器码或现场生成数据。读取器校验规范化结果的版本与 SHA-256。准备完成后，独立入口不再读取这三个文件。

* `structured_distances.bin` 从 `+0x2143170` 复制 120 字节，按难度存储十行，每行三列 float32。城市和工厂按地域图案选列。[难度 11](standalone_layout.md#实验性难度-11) 使用加载器的扩展规则。指定了任务组件范围的任务会直接采用该范围。
* `mission_modifiers.bin` 共 144 字节。从 `+0x21437d0` 的四条 0x50 字节记录按原顺序提取任务种类、`+0x0c` 的据点倍率、`+0x14` 起的四个地图倍率，再分别拼入 `+0x2142658` 中同序的三个城市图案倍率。每行格式为 `<I8f`。歼灭和防守任务另走组件范围计算，不使用本表的重试倍率。

独立生成清单中的 `parameters` 按实际采用的计算分支记录 `structured_distances_sha256` 和 `mission_modifiers_sha256`。空值表示旧配置缺少该文件，使用同一构建的兼容数值。早期清单没有这两项。文件存在但散列不匹配时终止计算。

新版 `mission_rules.json` 使用 `schema=2`。难度行 `+0x108` 的 u32 写入 `difficulty[].mission_count`，用于检查行动内的任务序号。目标行 `+0x2c` 的字节写入 `objectives[id].exclusion`，在两个随机目标池内分别检查互斥掩码。全部 152 行中有 20 个非零掩码，其中 7 个出现在随机池。读取器分别校验新旧版本的完整 SHA-256。旧版缺这两列，按同构建的 11 个任务数及随机池中的 7 个非零掩码兼容读取。

`mission_deltas.json` 保存任务行 `+0x360` 的 25 条非零资源引用。[歼灭与防守任务](standalone_layout.md#歼灭与防守任务)以及[任务种类 3](standalone_layout.md#特殊星球任务)据此从配置目录 `visibility` 下的 `generated_entities.dl_bin` 和 `generated_entity_deltas.dl_bin` 解出初始范围。旧配置已包含同版 `mission_rules.json` 时，可以再次运行上述命令补出引用表。脚本保留有效旧文件的原始字节，因此历史清单的指纹仍可核验。需要新版投影时请用新的 `--config` 目录，另行准备该目录中的其他静态资源。其余冲突会报错。

`generate_independent.py` 和 `generate_layout.py` 默认使用 `build/independent-config`。它们按行星配置选择名称键、地域标志与模式，再计算任务类型配额和目标。七组样例的 F3FB 与历史字符串逐字一致。其他行动的抽数、临时活动与服务端条件仍需验证。完整 F3FB 可跳过从七项输入抽取任务的步骤，仍需匹配构建的地域与场景配置。

### 行星和行动的组合检查

在已有静态配置下，可以单独检查开局参数推导。这个测试不运行布局、游戏或 UE。

```powershell
python -B tests/check_planet_inputs.py --output build/generalization/planet-inputs.json
```

本机[检查报告](../build/generalization/planet-inputs02.json)固定行动种子 1、难度 7、任务序号 0、无效果，遍历该难度启用的 23 个行动配置和 438 个行星记录的两个领土分支。先按任务启用状态、阵营、难度、地域标志筛选，再推导任务、目标和范围，检查 F3FB 往返编码。876 个分支各有至少一个可解析输入。858 个分支同时有三阵营的输入，14 个蜂巢分支只有终结族，4 个工厂分支只有机器人。

19,210 组初筛组合中有 18,348 组推导成功。其余 862 组的行动都是 `0x04e52b3f`，本次抽到任务 `0xba24a27b`。任务的允许地域标志 0 是通配符，但主目标 `gen_escort_oil_rig` 只允许标志 4。这 862 个分支都没有该地域。脚本保留输入、所选地域和主目标的限制，遇到拒绝时返回退出码 1。不能由人工组合的拒绝数推断真实对局的失败率，战役层还会限制每颗星球可用的行动。

## 如何复算

从仓库根目录运行以下命令。第一条只用精简输入和代码中的规则表，第二条单独找历史引擎日志，第三条执行回归测试。

```powershell
python -B generation_seed.py --seed examples/seeds/20261213_020622_348.json --output build/durgen-computed.json
python -B generation_seed.py --capture captures/20261213_020622_348 --output build/durgen-logged.json
python -B -m unittest discover -s tests -p test_generation_seed.py -v
```

两份报告的 `seed` 应逐字符相同。只要有游戏与工程依赖，生成时可直接使用精简文件。下面的 `--reference` 仅供生成后的对照。

```powershell
python -B generate_scene.py --seed examples/seeds/20261213_020622_348.json --reference captures/20261213_020622_348
```

`--seed` 也接受原始十六进制串、完整的 `fields` 对象文件、或带有相互一致的 `seed` 与 `fields` 的 JSON 报告。要手动编辑结构化字段，可单独保存 `fields`，数组计数由编码器计算。F3FB 编解码器只负责格式。没有静态行动投影的兼容路径仅支持下列三个行动配置的难度 5 到 8，以及 22 条已核对的普通地图任务配置。如果某次选择抽到了目标表尚未支持的任务，精简输入会明确报错。任意构造的字段组合仍可能不被原游戏接受。

## 七项输入及来源

下表以 `20261213_020622_348` 为例。JSON 用整数表示 u32。除带符号的行动种子外，负数不合法。

|精简输入|Durgen 样本|格式、来源与用途|
|---|---:|---|
|`operation_seed`|1343994926|后端 `Operation_Create.operations[].seed`，通常为有符号 i32，按低 32 位零扩展建立行动随机状态|
|`mission_index`|2|`Operation_Mission_Start.missionIndex`，这批三任务行动的索引 0、1 或 2，决定取行动随机序列中的哪一项|
|`difficulty`|8|`Operation_Create` 中的难度等级。决定主目标数量、可用候选与可选和次要目标额度|
|`operation_settings_id`|2807074392|后端 `Operation_Create.operations[].operationSettingsId`，行动配置 u32 表键。决定可用任务、类别配额与抽取权重|
|`planet_settings`|572242261|行星设置 u32 表键。通过离线战争快照 `snapshot.warInfo.planetInfos[index=152].settingsHash` 取得，控制加载的行星配置|
|`flag_c5`|0|0 或 1，由后端任务请求的领土格子计算。运行时节点 `+0x7C` 对应原始 TerritoryCell `+0x78`，决定使用哪套地域配置|
|`effect_ids`|[]|有序的 u32 列表，最多 8 项。本局无生效的任务效果。Crucible 两局的 `0x959a0ca1` 为战争快照 `galacticWarEffects` 中 id 1309、effectType 71 的 `values[0]`|

命令从上述七项计算整串，包括任务 ID、任务种类和有序目标，不读取现场的地形、位置、散布、子关卡、镜头或目标结果。**领土节点标记和当前生效的效果仍作为上游输入**。目前不能仅凭后端行动种子恢复这些值。选择降落点、落地后的玩家行为、损坏、动态实例、天气时间和相机也没有完整包含在该串中。

为兼容旧输入，也可用 `mission_id` 替代 `operation_settings_id`，跳过任务类型和任务 ID 的抽取。二者只能提供一个。旧字段 `planet_seed` 可作为 `planet_name_id` 的别名。

## F3FB 串的字段

核对点为 `game.dll` 的构造函数 `+0xFC2EA0`、版本分派 `+0xFC3D60`、读取函数 `+0xFC39F0` 和写入函数 `+0xFC3E20`。写入时按宽度 2、8、16 个十六进制字符分别输出 u8、u32、u64，高位在前，左侧补零。表里“串偏移”按每两个字符折成一字节，从 0 起算。“内存偏移”对应长度 0xE8 的原生描述结构。两者有对齐和字段转换的差别。为了跨 JSON 工具精确保留 64 位，`mission_mode` 在 JSON 中写成 `0x` 加 16 位十六进制字符串。

|串偏移（十进制）|内存偏移|字段|类型|作用与证据|
|---:|---|---|---|---|
|0|无|版本|u16|固定 `f3fb`，旧版本布局不在本解码器范围内|
|2|00|`mission_seed`|u32|任务随机种子。它驱动目标抽取和初次地形生成，生成失败后引擎可重新播种|
|6|04|`planet_name_id`|u32|星球名称本地化键。原生表的行首 +8，同时为子阵营提供回退值|
|10|08|`race`|u8|2 终结族、3 机器人、4 光能族|
|11|09|`difficulty`|u8|任务等级|
|12|0A|`roll`|u8|任务种子一次推进后得到的量化随机值，算法见下节|
|13|0C|`planet_settings`|u32|行星配置查找键|
|17|10|`mission_mode`|u64|任务模式资源。名称与键配对见 `+0x21F0EF0`，例如 `0x0b2bbb282ac9bfda` 对应 `mission_fac_cyborg`|
|25|18|`field_18`|u8|来自任务记录 `+0x40`，行动类型表 `+0x32E98E0` 的行 `+4` 或缺省 1。样本均为 1，具体语义未核实|
|26|1A|`mission_id`|u32|在 162 行的任务表里查找，转成内存中的 u16 行号。例如 Durgen 的 `0xe7a328ac` 匹配第 22 行，行号从 0 起|
|30|1C|`mission_kind`|u8|任务表 `+0x34`。样本的 1 为一般任务，2 使用 horde 模式，6 为 Blitz|
|31|1D、20|`objective_ids`|u8 计数 + u32[]|最多 32 项。顺序和重复项均参与生成。可用 `Objective_*` 字符串后缀的 MurmurHash64A 高 32 位对照|

以下从上一段数组结尾继续，**依序**读写。所有列表都带 1 字节计数，零计数也占一字节。字段名中的十六进制数是内存偏移。

|内存偏移|字段|类型|作用与证据|
|---|---|---|---|
|A0、A1|`mission_tags`|u8 计数 + u8[≤8]|任务表 `+0x350` 的非零标签及子阵营附加标签，保留顺序|
|A9、AA|`field_a9`|u8 计数 + u8[≤3]|构造参数 `+0x40/+0x48`，每个 32 位项只取低字节。这批为空|
|AD、AE|`field_ad`|u8 计数 + u8[≤2]|构造参数 `+0x50/+0x58`，由 `+0x12D2370` 查询后取条目 `+0x34` 的非零值。这批为空|
|B0|`subfaction`|u8|公司子阵营，索引原生公司表|
|C4、B4|`field_c4`|u8 计数 + u32[≤4]|单独存储的 ID 列表。这批为空，具体用途未核实|
|C5|`flag_c5`|u8|运行时领土图记录 `+0x7C` 对零的比较结果，见 `+0x12D290C`。按此选择行星 `+0x60` 或 `+0x88` 的地域引用，见[静态配置](standalone_config.md)|
|C6|`flag_c6`|u8|由 `+0x1756660` 转成目标选择参数 `+0x14` 的布尔值，这批均为 0，未证实会改变选择|
|C7、C8|`effect_ids`|u8 计数 + u32[≤8]|供 `+0x1267A00` 解析为候选过滤等效果。缺少其他效果组合的验证|

例如 Durgen 的尾部为 `03 02 01 08 00 00 03 00 00 00 00`。前三个标签是 2、1、8。其后两个空列表、子阵营 3、一个空列表、两个 0 标记及空效果列表。Crucible 的结尾为 `01 95 9a 0c a1`，表示 1 个效果。

## 正向计算与独立核对

### 从行动选择任务

行动配置表从 `game.dll + 0x32FEF10` 开始，步长 `0x490`。行首是 u32 配置 ID，`+0x38` 起最多 32 对任务 ID 与 float32 权重，`+0x178` 起按 `0x10` 字节保存任务种类、最少数、最多数、float32 权重，`+0x208` 为种类记录数。这三个配置的任务条目权重均为 1，种类权重和数量限制如下。

|行动配置 ID|原生行号|种类 1 普通|种类 2 horde|种类 6 Blitz|种类抽签顺序|
|---|---:|---|---|---|---|
|`0xA7508E58` 机器人|9|1–2 个，权重 1|0–1 个，权重 0.4|0–1 个，权重 0.4|1、2、6|
|`0x8C136427` 终结族|1|1–2 个，权重 1|0–1 个，权重 0.4|0–1 个，权重 0.4|1、2、6|
|`0xA6B6B774` 光能族|15|1–3 个，权重 1|0–1 个，权重 1|0–1 个，权重 1|6、1、2|

1. **候选过滤**。原生 `+0x11E5100` 按行动配置中的任务顺序建表，`+0x11E6800` 检查阵营、难度、启用状态和星球可用地图类型。任务行 `+0x368` 为允许的类型列表指针，`+0x370` 为长度。样例按可用类型集合 `{1, 2}` 过滤，保留与集合有交集的项。这里的集合用于筛选行动任务，与后续路线生成器的 `map_type = 0` 是不同字段。有静态表时从星球相应领土分支和有效效果计算该集合。动态禁用覆盖仍不完整。
2. **种类与任务种子**。令 `S = operation_seed & 0xffffffff`。每次推进执行 `S = (S × 0x5851f42d4c957f2d + 0x14057b7ef767814f) mod 2^64`。先满足种类最低数量，所以首个任务固定为种类 1。后两次从未达到上限的种类中按权重抽取一次，按种类在候选任务中首次出现的顺序累加。每次决定种类后再推进一次，取高 32 位作为 `mission_seed`。因此本批三任务行动取第 `2 × mission_index + 1` 次推进的结果。原生 `+0x11E576F` 读取行动种子，`+0x11E5475` 抽取种类，`+0x11E5C31` 推进，`+0x11E661C` 保存到任务记录 `+0x34`。其他行动可能只有一个种类可选，或触发 `+0x11E6212` 的领土抽签，不能将这个步数推广到所有行动。
3. **同种类内选择任务**。`+0x11E6340` 只从使用次数最少的候选里选择。这批总有未选过的候选，因此从原顺序中排除之前的选择即可。以 `(mission_seed + operation_seed) & 0xffffffff` 另起一个随机状态，推进一次，按权重选择第一个累计权重大于等于阈值的条目。这个分支不改变行动的随机状态。Durgen 的三个任务顺序由此算得 `0x66973339`、`0xA41D64AC`、`0xE7A328AC`。日志中能核实首项预览与第三项实战。

带静态表时，普通行动的任务数取难度记录 `+0x108`。难度 1–2 为 1 项，3–4 为 2 项，5–11 为 3 项。先按配额表顺序满足最低数量，再按候选顺序抽取。仅剩一个种类时跳过类别抽签，缺少配额的种类没有抽签权重但参与类别数统计。指定种类没有候选时按原顺序在全部可用候选中重新选取。地域标志 0 是通配符，实际主目标仍受自身地域限制。例如 `0xba24a27b` 的两个主目标和步骤仅适用虫巢世界的标志 4。

### 从所选任务生成完整输入

1. **任务查表**。由上述结果定位任务配置，读取阵营、任务种类、模式、候选和标签。
2. **量化**。以任务种子重新开始，推进一次，将高 32 位无符号数转成 float32，乘以 `2^-32`。结果乘 255 并以 float32 舍入，向零截断为 `roll`。见 `+0x12D28E6` 和 `+0xFC2ED8`。Durgen 得到任务种子 `0x2392a894` 和量化值 94。
3. **目标候选表**。任务表从 `+0x3773420` 开始，步长 `0x380`，每行 `+0x40` 起有 32 个 `0x18` 字节的候选槽。各槽包括 ID、float32 权重、标记、类别、最低数量和上限。再查 `+0x32EF870` 的目标表，步长 `0xA0`，取 `+0x20` 的上限、`+0x24/+0x28` 难度范围及 `+0x98` 地图类型过滤。难度表步长 `0x330`，依次取 `+0x28/+0x2C/+0x30` 的可选数、次要数与主目标总数上限。使用投影时按槽位读取候选与权重。目标能抽出也不代表该地图类型、等级 11、动态禁用或效果覆盖能完整生成。
4. **目标抽取**。对应 `+0x1756730` 和 `+0x1757870`，从任务种子独立开始。类别 0 和 1 的总数按难度在该任务行的上下界间插值，取整并限制数量。为增量按权重抽签。按原槽位顺序输出主目标、步骤和固定数量的类别 4，步骤可以在主目标前面。接着抽类别 3，最后抽类别 2。累计权重与抽样阈值都用 float32。达到上限或与本池已选项的 `Objective+0x2c` 掩码有交集时，用最后一项填入空位，因此直接删除后平移数组会改变后续抽取。Durgen 的两次 `gen_seismic_probe` 均需保留。
5. **星球**。`generated_planet_data.dl_bin` 装载后，由 `level + 0x2D0` 指向查找表，`+0xB0` 为数量，`+0x20` 指向设置键数组，`+0x18` 指向行指针数组。逐项按键定位，行内 `+8` 为 `planet_name_id`。用本机 Filediver 导出的 `localization/strings_names_us` 按键核对名称。使用 `--config` 时自动按设置键查询全部行星。无表兼容路径仅列出五个已核实的配对，其他行星需要显式提供第八项 `planet_name_id`。
6. **标签**。本批符合 `+0x12D28D5` 的子阵营回退公式 `1 + (planet_name_id & 7)`。显式指定子阵营的其他行动可能与此不同。公司表从 `+0x32A5850` 开始，步长 0x40，所选行的第 4 字节偏移给出附加标签。Durgen 得到子阵营 3，任务行的 2、1 后追加标签 8。

## 验证边界

|历史快照|星球及战争索引|行动种子|任务索引|任务表行|任务种子|目标数|
|---|---|---:|---:|---:|---|---:|
|20261212_172732_520|Matar Bay 200|−3004291|0|26|6ea285e4|6|
|20261212_193633_479|Matar Bay 200|145931008|2|12|0c4aabd8|4|
|20261212_212823_395|Crucible 29|−1523288064|1|85|c2a15c95|6|
|20261212_231025_223|Crucible 29|−1714488554|2|65|a4edc078|1|
|20261212_232744_197|New Stockholm 93|152769925|0|119|0819638d|7|
|20261213_015401_222|Julheim 72|835857044|1|28|fabcb3f2|6|
|20261213_020622_348|Durgen 152|1343994926|2|22|2392a894|8|

七份精简输入计算的 F3FB 均与引擎原始日志逐字符一致，共 38 个目标 ID。首局的后台会话已清理，行动种子和任务索引有此前提取的记录。该局采用同星球同阵营另一局的行动配置 ID，属于推断。其余六局的配置 ID 可直接核对后端请求。除七次实战外，另有十次同一批行动的任务预览可核对任务 ID，均匹配。测试还会修改行动种子、索引及难度，检查目标序列是否改变。

本次再核对本机 `userdata/logs` 的 39 条去重实战或预览种子，覆盖 6 颗行星、22 个任务和难度 1、4–8。按任务 ID、任务种子、难度和地域从静态表复算，194 项目标的 ID 和顺序全部一致。修订前有 6 条把步骤排到了主目标之后。可关联到留存后台行动种子的 18 条记录，给定同场行星、领土分支和效果后，完整 F3FB 均相同。

### 静态表的结构检查

运行 `python -B -m unittest discover -s tests -p test_generation_mission_rules.py`。本机 162 行任务中有 130 行启用。筛掉没有合适主目标的地域，按任务、难度、地域组合直接检查了 1,316 组。若保留三份静态导出，测试还会重建两版投影，逐行复核所有任务数、目标互斥掩码以及两版目标选择结果。

从 438 颗行星的两个领土分支中，按无额外效果下可选的地域标志集合去重，得到 7 组。每组取一颗代表行星，按静态表选择有可用任务和主目标的组合，使用 5 个行动种子检查 F3FB 生成、编码和解码。覆盖 24 个启用行动、254 个行动与难度组合、622 个行动与难度及序号组合。11,090 条测试输入均可往返，实际抽出 107 个不同任务。其中难度 1–10 有 9,860 条，难度 11 有 1,230 条。这里按普通行动的任务数和缺省字段构造输入，不推断服务器会提供这些行动。上述往返只验证输入层，地块、地形、单位和 UE 场景需单独对照。

### 日志定位

`--capture` 仅使用 `scene.json` 开头的构建号、会话名和 `mission_start`。优先从 `HellForge/logs/sessions/<session>` 读取对应会话，也支持仓库下 `build/session-archive/<session>` 的本地备份。只接受 `[LevelGeneration] Setting up level generation with seed`，忽略选择任务期间的 minimap 预览。报告白名单排除了玩家 ID。

会话目录可能随启动次数增加而被 HellForge 清理。完整会话缺失时，可从 `HellForge/userdata/logs/console_*.txt` 按时间定位。这里假定本机 UTC+08:00，要求生成时间在后端 UTC 文件名时间之后 1 分钟内、采集时间在进入 Mission 之后且没有退出、日志时间覆盖采集时刻，并且只有一个匹配项。无法唯一定位就报错，不会拿精简样例代替日志。首局的行动元数据在会话清理前已提取，后续从原始控制台日志仍可核实整串。缺少后端请求时不会补造行动记录。报告里的 `source.origin` 指出所用来源，`cross_checks` 仅列出实际执行的检查。
