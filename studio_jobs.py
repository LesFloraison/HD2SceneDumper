"""Local job queue for Scene Studio. Arguments are constructed here, never by the browser."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import uuid

from generation_seed import decode_seed, derive_fields, encode_seed, _report
from operation_source import derive_inputs, frozen_war

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_RUN = re.compile(r"\d{8}-\d{6}-[a-f0-9]{8}")
SCRIPT_MODES = {"play": [], "watch": ["-WatchOnly", "-Hidden"], "stop": ["-Stop"]}
ACTION_NAMES = {"play": "启动离线游戏", "watch": "启动独立监听", "stop": "停止独立监听",
                "verify": "同局生成与验证", "compare": "对比已有地图", "generate": "独立生成",
                "open": "在 UE 中打开", "latest": "打开最新采集", "preview": "同机位预览"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temp.replace(path)


def bounded(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} 应为 {low} 至 {high} 的整数")
    return value


def effects(value):
    if not isinstance(value, list) or len(value) > 8:
        raise ValueError("效果列表最多允许 8 个 ID")
    return [bounded(v, 0, 0xffffffff, "效果 ID") for v in value]


def _request_inputs(value, config, settings, context):
    """Validate upload containers before reading the optional local war snapshot."""
    if not isinstance(value, dict):
        raise ValueError("请提供创建行动与开始任务的两份后端请求")
    create, start = value.get("create"), value.get("start")
    if not isinstance(create, dict) or not isinstance(create.get("operations"), list):
        raise ValueError("创建行动请求 Operation_Create 应为包含 operations 数组的 JSON 对象")
    if not create["operations"] or not all(isinstance(op, dict) for op in create["operations"]):
        raise ValueError("创建行动请求 Operation_Create 的 operations 缺少有效行动记录")
    required = {"warId", "planetIndex", "operationId", "missionIndex", "territoryIndex", "regionIndex"}
    if not isinstance(start, dict) or not required.issubset(start):
        raise ValueError("开始任务请求 Operation_Mission_Start 格式不完整，请检查是否选错了文件")
    selected = effects(value["effects"]) if value.get("effects") is not None else None
    war = value.get("war")
    if war is None:
        try:
            war = frozen_war(Path(settings["game"]).parent / "app/backend/HellForge.LocalBackend.exe")
        except (KeyError, TypeError, OSError, ValueError) as exc:
            raise ValueError("无法读取本机冻结战争数据，请手动选择对应的战争快照 JSON") from exc
    if not isinstance(war, dict):
        raise ValueError("战争数据 war 应为 JSON 对象")
    label = "战争快照 war.snapshot" if "snapshot" in war else "战争数据 war"
    war = war.get("snapshot", war)
    if (not isinstance(war, dict) or "warId" not in war or not isinstance(war.get("warInfo"), dict)
            or not isinstance(war.get("status"), dict)):
        raise ValueError(f"{label} 应为包含 warId、warInfo 和 status 的 JSON 对象")
    try:
        result = derive_inputs(config, create, start, war, effects=selected)
        if context is not None and (not isinstance(context, dict)
                or context.get("territory_index") != result["territory_index"]
                or context.get("war_time_at_start") != war["status"].get("time")):
            raise ValueError("时钟上下文与请求中的领土或战争快照时间不一致")
        return result
    except (TypeError, KeyError, IndexError) as exc:
        raise ValueError("后端请求或战争快照的内部字段缺失或类型错误，请使用完整的原始 JSON") from exc
    except ValueError as exc:
        message = str(exc)
        if message.startswith("Expected one record matching"):
            raise ValueError("未能唯一匹配行动、任务或星球，请检查两份请求及战争快照是否来自同一局") from exc
        if message == "Operation and war IDs do not agree":
            raise ValueError("任务和快照的战争 ID 不一致，请选择对应的战争快照") from exc
        if message.startswith("Active modifiers require"):
            raise ValueError("该星球存在活动效果，请按原始顺序填写游戏效果 ID") from exc
        raise


def plan_input(data, config, settings):
    """Resolve uploaded values in memory. Raw request bodies are never persisted."""
    mode = data.get("mode", "recipe")
    value = data.get("input")
    recipe = None
    context = data.get("context")
    if mode == "requests":
        result = _request_inputs(value, config, settings, context)
        recipe, seed = result["recipe"], result["seed"]
    elif mode in ("seed", "recipe"):
        if isinstance(value, str):
            seed = encode_seed(decode_seed(value.strip()))
        elif isinstance(value, dict):
            if "operation_seed" in value:
                effects(value.get("effect_ids"))
                key = "operation_settings_id" if "operation_settings_id" in value else "mission_id"
                bounded(value.get(key), 0, 0xffffffff, "行动或任务 ID")
                recipe = value
                seed = encode_seed(derive_fields(value, config=config))
            elif "seed" in value:
                seed = encode_seed(decode_seed(value["seed"]))
                if "fields" in value and encode_seed(value["fields"]) != seed:
                    raise ValueError("F3FB 与 fields 内容不一致")
            else:
                seed = encode_seed(value.get("fields", value))
        else:
            raise ValueError("请提供参数、F3FB 或源头 JSON")
    else:
        raise ValueError("未知的输入模式")
    fields = decode_seed(seed)
    params = config.parameters(fields)
    if fields["planet_name_id"] != config.planet(fields["planet_settings"]).u32(8):
        raise ValueError("星球名称 ID 与静态配置不匹配")
    if fields["race"] not in (2, 3, 4):
        raise ValueError("当前不支持该阵营")
    if context is not None:
        from generate_independent import sky_inputs
        sky_inputs(config, fields, context)
    result = _report(seed, config=config)
    result.update(parameters=params, recipe=recipe, context=context)
    return result


def summary(path):
    """Small, explicit subset of the comparison report, preserving both denominators."""
    v = read(path)
    raw, details = v["history"]["raw"], v["history"]["summary"]
    def counts(item):
        return {k: item[k] for k in ("reference", "generated", "exact_matches", "exact") if k in item}
    return dict(exact=v["all_compared_records_exact"], ordered=details["ordered_stamps_exact"],
                terrain={k: {"different": item["different_samples"], "total": item.get("samples"),
                             "max_m": item.get("max_abs_m")} for k, item in raw["terrain"].items()},
                stamps=counts(raw["stamps"]), procedural=counts(raw["scatter"]["procedural"]),
                static_trees=counts(raw["scatter"]["static_trees"]), level_units=counts(raw["level_units"]),
                units=counts(details["all_placed_unit_roots"]), instances=counts(v.get("ue", {}).get("instances", {})),
                ue_exact=v.get("ue", {}).get("inputs_exact"))


def shell_args(root, name, *extra):
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
            "-File", str(root / (name + ".ps1")), *map(str, extra)]


def generate_args(python, output, plan, options):
    args = [python, "-B", "-u", "generate_independent.py", "--output", str(output),
            "--seed", plan["seed"], "--density-tier", str(options["density"]),
            "--forge-credits-chance", str(options["credits"])]
    if plan.get("context") is not None:
        args.extend(["--context", str(output.parent / "context.json")])
    if options["output"] == "ue":
        args.append("--ue")
    elif options["output"] == "prepare":
        args.append("--prepare-only")
    if options["intermediates"]:
        args.append("--intermediates")
    if plan["parameters"]["map_type"] == 2:
        if not options["structured"]:
            raise ValueError("该任务属于城市或工厂，请启用实验模式")
        args.append("--experimental-structured")
    return args


class Jobs:
    """Serialize costly work. Launch and watcher controls use a separate lane."""
    def __init__(self, studio):
        self.studio = studio
        self.root = studio.root
        self.base = self.root / "build/scene-studio/runs"
        self.base.mkdir(parents=True, exist_ok=True)
        self.python = studio.settings.get("python") or sys.executable
        if Path(self.python).name.lower() == "pythonw.exe":
            self.python = str(Path(self.python).with_name("python.exe"))
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.launcher = ThreadPoolExecutor(max_workers=2)
        self.items = {}
        for path in sorted(self.base.glob("*/task.json")):
            if not NEW_RUN.fullmatch(path.parent.name):
                continue
            try:
                task = read(path)
                if task["id"] == path.parent.name and task.get("action") in ACTION_NAMES:
                    if task["status"] in ("queued", "running"):
                        task.update(status="interrupted", stage="上次窗口异常关闭，请检查输出")
                    self.items[task["id"]] = task
            except (ValueError, KeyError, OSError, TypeError):
                continue
        self.futures = {}

    def list(self):
        with self.lock:
            return [dict(t) for t in reversed(self.items.values())]

    def active(self):
        with self.lock:
            return any(t["status"] in ("queued", "running") for t in self.items.values())

    def get(self, key):
        with self.lock:
            if key not in self.items:
                raise ValueError("找不到该任务")
            return dict(self.items[key])

    def folder(self, key):
        return self.base / self.get(key)["id"]

    def update(self, task, **changes):
        with self.lock:
            task.update(changes)
            save(self.base / task["id"] / "task.json", task)

    def submit(self, data):
        action = data.get("action")
        if not isinstance(action, str) or action not in ACTION_NAMES:
            raise ValueError("未知的操作")
        capture, output, plan = None, None, None
        name = ACTION_NAMES[action]
        if action in {"verify", "compare", "preview"}:
            capture = self.studio.capture(data["capture"])
            if capture["test_only"] or not capture["terrain"]:
                raise ValueError("请选择有地形的正式 F9 采集")
            if not capture["source_available"]:
                raise ValueError(capture["source_error"] or "未定位到本局输入")
            if capture["density_tier"] is None:
                raise ValueError("没有本局的植被密度设置")
            # Always use the logged full seed, even if a seven-field recipe is available.
            plan = self.studio.plan({"mode": "seed", "input": capture["source_report"]["seed"]})
            if action in {"compare", "preview"}:
                output = self.studio.output_path(data["output_id"])
                self.check_pair(capture, output)
        elif action == "generate":
            plan = self.studio.plan(data)
            # Re-derive the input at submission. The browser's preview is only
            # a guard against stale edits, never the source of generation data.
            if "expected_seed" in data:
                expected = data["expected_seed"]
                if not isinstance(expected, str) or expected.strip().lower() != plan["seed"]:
                    raise ValueError("当前开局输入与预览的 F3FB 不一致，请重新预览后再生成")
        elif action == "open":
            if data.get("capture"):
                capture = self.studio.capture(data["capture"])
                if capture["test_only"]:
                    raise ValueError("测试采集没有正式地图")
            else:
                output = self.studio.output_path(data["output_id"])
        elif action == "latest":
            latest = next((c for c in self.studio.captures() if not c["test_only"]
                           and c["status"] != "capturing"), None)
            if not latest:
                raise ValueError("没有已发布的正式 F9 采集")
            capture = self.studio.capture(latest["id"])
        now = datetime.now()
        key = now.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        folder = self.base / key
        opts = {}
        if action in {"generate", "verify"}:
            output = folder / "generated"
            opts = dict(output="ue" if capture else data.get("output", "ue"),
                        credits=bounded(data.get("credits", 30), 0, 100, "积分概率"),
                        density=capture["density_tier"] if capture else bounded(data.get("density", 2), 0, 3, "植被密度"),
                        intermediates=data.get("intermediates") is True, structured=data.get("structured") is True)
            if opts["output"] not in ("ue", "prepare", "raw"):
                raise ValueError("输出类型无效")
            generate_args(self.python, output, plan, opts)
        task = dict(id=key, action=action, name=name, status="queued", stage="等待执行",
                    started=now.isoformat(" ", timespec="seconds"), capture=capture and capture["id"],
                    output_id=self.studio.output_id(output) if output else None, options=opts,
                    planet=(plan or capture or {}).get("planet"))
        with self.lock:
            if action in SCRIPT_MODES and any(t["action"] in SCRIPT_MODES and t["status"] in
                                               ("queued", "running") for t in self.items.values()):
                raise ValueError("离线启动或监听操作正在进行")
            folder.mkdir()
            if plan:
                save(folder / "input.json", capture["source_report"] if capture else plan)
                if plan.get("context") is not None:
                    save(folder / "context.json", plan["context"])
            self.update(task)
            self.items[key] = task
            worker = self.launcher if action in SCRIPT_MODES or action in ("latest", "open") else self.pool
            try:
                self.futures[key] = worker.submit(self._worker, task, folder, capture, output, plan)
            except RuntimeError:
                self.update(task, status="failed", stage="队列已关闭，未开始执行")
                raise
            return dict(task)

    def cancel(self, key):
        with self.lock:
            if (key not in self.futures or self.items[key]["status"] != "queued"
                    or not self.futures[key].cancel()):
                raise ValueError("只能取消尚未执行的排队任务")
            self.update(self.items[key], status="cancelled", stage="已取消")

    @staticmethod
    def check_pair(capture, output):
        doc = read(output / "independent.json")
        if (doc["source"] != "independent_generation" or doc["seed"] != capture["source_report"]["seed"]
                or type(doc["density_tier"]) is not int or doc["density_tier"] != capture["density_tier"]):
            raise ValueError("两边的开局输入或植被密度不一致")
        if read(output / "report.json").get("verified") is not True:
            raise ValueError("请先完成独立地图的 UE 导入和回读")

    def _run(self, task, folder, stage, args, accepted=(0,)):
        self.update(task, stage=stage)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        if args[0] == "powershell.exe":
            # Windows PowerShell uses the console code page through redirected pipes.
            env.pop("PYTHONIOENCODING", None)
        with (folder / "run.log").open("ab") as log:
            log.write(("\n----- " + stage + " -----\n").encode("utf-8"))
            log.flush()
            code = subprocess.run(args, cwd=self.root, env=env, creationflags=HIDDEN,
                                  stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT).returncode
        if code not in accepted:
            raise RuntimeError(f"{stage}失败，退出码 {code}。请查看运行日志")
        return code

    def _worker(self, task, folder, capture, output, plan):
        action = task["action"]
        gt = self.root / "captures" / capture["id"] if capture else None
        try:
            self.update(task, status="running", stage="准备中")
            if action in SCRIPT_MODES:
                self._run(task, folder, task["name"], shell_args(self.root, "StartOffline", *SCRIPT_MODES[action]))
            if gt or action == "open":
                target = gt or output
                self._run(task, folder, "等待 UE 回读", shell_args(self.root, "OpenLatest", "-Capture", target,
                                                                  "-Check", "-Wait"))
                info = read(target / "report.json")
                if info.get("verified") is not True or not re.fullmatch(r"Mission_[a-zA-Z0-9_]+", info["level"]):
                    raise ValueError("目标地图尚未通过 UE 回读")
                if action in {"open", "latest"}:
                    exe = Path(self.studio.settings["engine"]) / "Engine/Binaries/Win64/UnrealEditor.exe"
                    subprocess.Popen([str(exe), str(self.root / "UE/SceneDumper.uproject"),
                                      "/Game/Captures/" + info["level"] + "/Scene"],
                                     cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            if action in {"verify", "generate"}:
                self._run(task, folder, "独立生成", generate_args(self.python, output, plan, task["options"]))
            if action in {"verify", "compare", "preview"}:
                # The F9-only verifier cannot authenticate the reference seed.
                # Re-read its session link and density after the queue and UE wait.
                current = self.studio.capture(capture["id"])
                if (current["test_only"] or not current["terrain"] or not current["source_available"]
                        or current["source_report"]["seed"] != plan["seed"]
                        or current["density_tier"] != capture["density_tier"]):
                    raise ValueError("等待期间 F9 采集或开局输入发生变化，请重新选择对局")
                self.check_pair(current, output)
                report = folder / "verification.json"
                code = self._run(task, folder, "核对原始场景与 UE 实例", [
                    self.python, "-B", "-u", "verify_independent.py", str(output),
                    "--seed", str(folder / "input.json"), "--history", str(gt), "--ue",
                    "--output", str(report)], accepted=(0, 1))
                try:
                    verdict = summary(report)
                    if type(verdict["ue_exact"]) is not bool or type(verdict["exact"]) is not bool:
                        raise ValueError("Missing comparison flags")
                except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
                    raise ValueError("未得到完整的场景与 UE 验证报告，请查看运行日志") from exc
                if (code == 0) != verdict["exact"] or (verdict["exact"] and not verdict["ue_exact"]):
                    raise ValueError("验证器退出状态与报告不一致")
                self.update(task, result=verdict)
                if action == "preview":
                    for target, view in ((gt, "reference"), (output, "generated")):
                        name = "Studio" + task["id"].replace("-", "")
                        self._run(task, folder, "渲染同机位无光照预览", shell_args(self.root, "Preview", "-Capture",
                                  target, "-Name", name, "-NoFog", "-Unlit"))
                        level = read(target / "report.json")["level"]
                        if not re.fullmatch(r"Mission_[a-zA-Z0-9_]+", level):
                            raise ValueError("UE 作业名称无效")
                        (folder / (view + ".png")).write_bytes((target / level / (name + ".png")).read_bytes())
                    self.update(task, preview=True)
            changed = "result" in task and not task["result"]["exact"]
            self.update(task, status="different" if changed else "done",
                        stage="已完成，有差异" if changed else "已完成")
        except Exception as exc:
            self.update(task, status="failed", stage=str(exc)[:600])
