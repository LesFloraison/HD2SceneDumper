# 从战争时钟到天空、天气

[generation_clock.py](../generation_clock.py) 复算本机 HellForge 离线单人主机的战争秒数，输入来自后端和模拟循环。输出可直接传给 [独立生成器](standalone_scene.md) 的 `--context`。日期和机器本地时区只影响人工核对日志的过程，不参与时钟计算。

## 三个时间量

1. **服务器整秒**。本机 `app/backend/HellForge.LocalBackend.exe` 内置战争快照含 `status.warId=801`、`status.time=84024080`。在这版后端中，`+0x1A09BD` 调用 `+0x116840` 生成 `/WarSeason/801/timeSinceStart` 的 `secondsSinceStart`。该函数读取存储的时钟基数，加上 .NET `Stopwatch.Elapsed.Ticks` 除以 10000000 后向零取整的值。服务器可另行重置基数。复算带重置的响应时要用实际返回整秒。后端启动、进程创建、第一行游戏日志和进入任务各有自己的时间原点。
2. **模拟时钟**。在 HD2 build `25480438` 中，`+0x12C9FB9` 把响应的整数转为双精度，写入战争状态的 `+0x46028`。主机每帧以单精度 dt 推进目标时钟，平滑更新用于显示的双精度时钟 `+0x1F8058`。`+0xAB52A9` 写入的 dt 是游戏更新回调的实际参数。计算时直接取每个回调的 dt。帧序列缺失时，两个日志时间戳之间的差不能唯一确定这些值。
3. **天空首次更新与观察时刻**。`+0x1023D9A` 检查世界天空状态的 `+0x1368`。该位为零时在 `+0x1023DE3` 把本次时间保存在 `+0x1360`，成功更新后 `+0x102784E` 置位。前面的无效更新不会锁定起点。`+0x1023580` 用保存时刻及其后 100 秒求太阳轨迹平面。观察帧继续使用这一平面，但计算天体位置和天气时使用观察帧的时间。主循环 `+0xAB5CC9` 从同一双精度时钟取值，先交给天气，再提交天空任务。后端 `Operation_Mission_Start` 的发送时间仅能作为起点的近似。

## 原版逐帧更新

令 T 为目标时钟，S 为显示时钟。首个样本从一次初始化开始，覆盖了首次对时前后相差至少 300 秒的路径。后续收到新整秒时，先替换 T。每帧将 dt 舍入到 f32，再将其加到双精度 T。未启用平滑时取 S = T。启用平滑时按 `+0x12CF3F1..+0x12CF4D0` 和 `+0x12CFACE..+0x12CFB9B` 的分支更新。用已推进的目标求 d = T − S。

|条件|该帧处理|
|---|---|
|绝对差至少 300 秒|S = T|
|−300 < d < 0|速率为 `max(0, f32((d+10)/10))`|
|0 ≤ d < 300|速率为 `f32(60 * min(1, f32(d/60)))`|

有速率的分支执行 `S += double(dt) * double(速率)`。即使后端不再发包，两个时钟也会继续推进。举例来说，在固定 1/64 秒步长和小幅正时间差下，稳定后的 T − S 趋近 63/64 秒。重新对时、加载期间的帧间隔和同步状态切换都会改变这个差。

## 可直接使用的输入

下面是用于演示格式的三帧合成数据。两种服务器读数格式均有示例。可以保存为 `build/clock-input.json`。

```json
{
  "war_time_at_start": 84024080,
  "territory_index": 178,
  "active_sky_slots": [0],
  "frame_seconds": [0.125, 0.125, 0.125],
  "syncs": [
    {"frame": 0, "backend_elapsed_ticks": 19999999},
    {"frame": 2, "secondsSinceStart": 84024082}
  ],
  "synchronized_from_frame": 2,
  "first_sky_frame": 1
}
```

|字段|类型与含义|
|---|---|
|`war_time_at_start`|u32，战争快照的起始秒数，也是输出相对毫秒的原点|
|`territory_index`|u32，任务开始请求的 `territoryIndex`，用于天空表面法向|
|`active_sky_slots`|可选，0 至 3 的不重复整数列表，按原样传入|
|`frame_seconds`|每个时钟更新的 dt 秒数，f32，按执行顺序从第一次初始化列到观察帧，包含首尾两帧。最后一项对应天空实际读到的更新，需考虑观察请求和天空任务之间的帧差|
|`syncs[].frame`|从 0 开始的 u32 时钟更新序号，首项为 0，其余严格递增。标记实际处理响应的更新，使用更新前已收到的最后一份读数|
|`syncs[].secondsSinceStart`|后端给出的绝对战争秒数，u32。每条同步记录只填此字段或下一个字段|
|`syncs[].backend_elapsed_ticks`|未更改时钟基数时可用的替代读数，非负 i64，单位 100 纳秒，指后端生成该响应时的 `Stopwatch.Elapsed.Ticks`|
|`synchronized_from_frame`|可选，主机从哪次更新开始平滑时钟。默认 0，取数组长度则全程直接跟随目标。首帧始终按初始化处理，仅支持一次从直接跟随到平滑的切换|
|`first_sky_frame`|u32，世界第一次有效天空更新消费的时钟序号，决定保留的轨迹平面|

```powershell
python -B generation_clock.py --source build/clock-input.json --output build/clock-context.json
python -B generate_independent.py --seed examples/seeds/20261213_020622_348.json --context build/clock-context.json --output build/clock-scene
python -B generate_independent.py --seed examples/seeds/20261213_020622_348.json --context build/clock-input.json --output build/clock-scene-full
python -B -m unittest discover -s tests -p test_generation_clock.py -v
```

示例的天空初始时间和观察时间分别是 84024081.25、84024081.359375。写出上下文时，`mission_start_elapsed_ms` 取首个天空帧的模拟时间减原点后四舍到最近毫秒，`view_elapsed_ms` 取末帧模拟时间减原点后舍入，结果为 1250 与 1359。仅在这一步有最多 0.5 毫秒的量化误差。独立生成器的 `--context` 可直接接收包含 `frame_seconds` 的源文件。上方 `clock-scene-full` 命令在双精度下把时钟交给天空和天气，不经过毫秒量化。若直接调用 Python，给 `clock_times` 传入上表中除领土和活跃槽位外的各项，可将返回的双精度时间作为 `**kwargs` 传给 `sky_context` 和 `sky_units`。天气从天空上下文读取同一观察时钟。

## 历史样本的约束

本机已有的 `backend/requests.jsonl` 记录请求时间、路径和处理结果，未保存这几次时钟响应的 `secondsSinceStart` 正文。也缺少对应的进程秒表读数、客户端处理响应的确切帧、逐帧 dt 和第一个有效天空帧。仅从这些资料无法精确还原该序列。下表均用各自首条引擎日志为原点，列出可直接读到的墙钟时刻。

|样本|任务开始请求|开始生成关卡|进入 Mission|观察前最后一次 timeSinceStart 请求|观察|
|---|---:|---:|---:|---:|---:|
|A 历史|201.197|208.153|229.383|222.376|245.776|
|B 直接启动|无|25.924|36.805|8.667|39.358|
|C 延迟观察|无|26.112|35.694|41.745|52.135|

验证时把天体位置残差沿各自轨道的局部切向投影，得到相对于墙钟的时间差量级。A 约落后 0.51 秒，B 约落后 3.10 秒，C 约领先 0.21 秒。A 的雾过渡偏差另对应约 0.49 秒。B 观察前仅有一次时钟请求，C 在进入任务后还有一次同步机会。统计 A 和 14 次直接启动，若以 `ready.json` 修改时间粗估秒表起点，用最近一次请求的整秒加后续墙钟时间、再减一秒近似稳定滞后，同时取进入 Mission 为天空起点，仅有 9 次的天体最大位置误差减小，其余 6 次变大。因此 [历史天空](standalone_sky.md) 和 [天气](standalone_weather.md) 仍报告原有墙钟估计结果。没有将诊断出的时差或场景中的天体方位写回生成输入。
