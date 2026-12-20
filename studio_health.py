"""Read-only deployment checks shared by Scene Studio and the installer."""
import json
from pathlib import Path
import sys


def _metadata(path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _check_importer(row, engine_bin, project_bin):
    engine = _metadata(engine_bin / "UnrealEditor.modules") if engine_bin else {}
    project = _metadata(project_bin / "UnrealEditor.modules")
    modules = project.get("Modules")
    dll = modules.get("SceneDumper") if isinstance(modules, dict) else None
    warnings = []
    if not dll:
        row["missing"].append("工程 UnrealEditor.modules 未列出 SceneDumper")
    elif dll != "UnrealEditor-SceneDumper.dll":
        row["missing"].append(f"工程 UnrealEditor.modules 中的 SceneDumper 文件名异常（{dll}）")
    engine_id, project_id = engine.get("BuildId"), project.get("BuildId")
    row["detail"] = f"引擎 BuildId {engine_id or '未知'} · 工程 BuildId {project_id or '未知'}"
    if not engine_id or not project_id:
        warnings.append("未能从两份 UnrealEditor.modules 读取完整 BuildId，无法确认兼容性")
    elif engine_id != project_id:
        row["missing"].append("引擎与工程的 BuildId 不一致")
    if not row["missing"]:
        # BuildId checks the engine ABI, not whether the project was rebuilt.
        # Timestamps are advisory. A binary-only installation is also valid.
        source = project_bin.parents[1] / "Source/SceneDumper"
        try:
            built = (project_bin / dll).stat().st_mtime_ns
            newest = max(((p.stat().st_mtime_ns, p.name) for p in source.rglob("*")
                          if p.suffix.lower() in (".cpp", ".inl", ".h") and p.is_file()), default=None)
        except OSError:
            newest = None
        if newest and newest[0] > built:
            warnings.append(f"源码 {newest[1]} 比导入器 DLL 新，运行 Setup.cmd 时请保留编译步骤")
    row["warning"] = "。".join(warnings)


def runtime_checks(root: Path, settings: dict) -> list[dict]:
    """Report failures in missing and inconclusive checks in warning. Never start external tools."""
    root = Path(root).resolve()
    rows = []

    def configured(key):
        value = settings.get(key)
        if isinstance(value, Path):
            return root / value
        if isinstance(value, str) and value.strip() and "\0" not in value:
            return root / value
        return None

    def add(key, name, path, hint, *, setting=None, files=()):
        missing = []
        if path is None:
            missing.append(f"settings.json 缺少有效的 {setting} 路径")
        else:
            missing.extend(str(p) for p in files if not p.is_file())
        row = dict(key=key, name=name, path=str(path or root / "settings.json"),
                   missing=missing, hint=hint, detail="", warning="")
        rows.append(row)
        return row

    python = configured("python")
    current = Path(sys.executable)
    row = add("python", "Python 3.11+", python, "安装 Python 3.11 或更高版本后运行 Setup.cmd，再重新启动工作台。",
              setting="python", files=[python])
    row["detail"] = "当前 Python " + ".".join(map(str, sys.version_info[:3]))
    if sys.version_info < (3, 11):
        row["missing"].append("当前解释器低于 Python 3.11")
    if current.name.lower() == "pythonw.exe":
        current = current.with_name("python.exe")
    if python and python != current:
        row["detail"] += f" · {current}"
        row["warning"] = "当前解释器与配置的任务解释器不同，请核对两个环境的版本和依赖。"

    game = configured("game")
    hf = game and game.parent
    data = game and game / "data"
    row = add("game", "游戏资源库", data, "在 Setup.cmd 中选择包含 game/data 的 HellForge 25480438 目录。",
              setting="game")
    if game:
        if not data.is_dir():
            row["missing"].append(str(data))
        manifest = hf / "app/engine.json"
        build = _metadata(manifest).get("build")
        row["detail"] = f"游戏 build {build or '未知'}"
        if str(build) != "25480438":
            row["missing"].append(f"{manifest} 需要 build 25480438")
    cli = hf and hf / "app/cli/HellForge.Cli.exe"
    add("launcher", "HellForge 离线启动器", cli, "检查 HellForge 是否安装完整，并核对 settings.json 的 game 路径。",
        setting="game", files=[cli])
    mod = hf and hf / "mods/hd2-scene-dumper"
    row = add("mod", "F9 采集模组", mod, "退出游戏后，在当前项目运行 Setup.cmd 重新部署采集模组。",
              setting="game", files=[mod / "hd2_scene_dumper.dll"] if mod else [])
    if mod:
        manifest = _metadata(mod / "hellforge-mod.json")
        version = _metadata(root / "mod/hellforge-mod.json").get("version")
        if manifest.get("id") != "local.hd2-scene-dumper":
            row["missing"].append(f"{mod / 'hellforge-mod.json'} 未识别到本项目模组")
        elif version and manifest.get("version") != version:
            row["warning"] = (f"已安装模组 {manifest.get('version') or '未知'}，本项目版本为 {version}。"
                              "请运行 Setup.cmd 更新，以采集游戏窗口参考图和单位灯数。")
        try:
            with (mod / "outputs.txt").open(encoding="utf-8-sig") as stream:
                output = stream.readline().rstrip("\r\n")
        except (OSError, ValueError):
            output = ""
        row["detail"] = f"F9 输出目录 · {output or '未知'}"
        if Path(output) != root / "captures":
            row["missing"].append(f"outputs.txt 首行应指向 {root / 'captures'}")

    filediver = configured("filediver")
    add("filediver", "Filediver", filediver, "用 Setup.cmd 指定本机的 Filediver 可执行文件。",
        setting="filediver", files=[filediver])
    engine = configured("engine")
    binaries = engine and engine / "Engine/Binaries/Win64"
    editors = [binaries / n for n in ("UnrealEditor-Cmd.exe", "UnrealEditor.exe")] if binaries else []
    row = add("engine", "Unreal Engine 5.6", engine,
              "选择含 Engine 子目录的 UE 5.6.1 根目录。源码版需先编译 Win64 Development Editor。",
              setting="engine", files=editors)
    if engine:
        version = _metadata(engine / "Engine/Build/Build.version")
        major, minor, patch = (version.get(k + "Version") for k in ("Major", "Minor", "Patch"))
        row["detail"] = "UE " + ".".join(str(v) if v is not None else "?" for v in (major, minor, patch))
        if (major, minor) != (5, 6):
            row["missing"].append("Engine/Build/Build.version 未确认 UE 5.6")
        elif patch != 1:
            row["warning"] = "当前工具已在 UE 5.6.1 验证，其他补丁版本请自行核对。"

    project = root / "UE/Binaries/Win64"
    dll = project / "UnrealEditor-SceneDumper.dll"
    row = add("importer", "UE 导入器", dll, "关闭 UE，用 Setup.cmd 选择同一套引擎重新构建 SceneDumperEditor。", files=[dll])
    _check_importer(row, binaries, project)

    row = add("static", "配置与原始关卡", root / "build/independent-config",
              "恢复同版本静态配置后运行 python -B studio_bundle.py check，再重启工作台。仅采集 F9 时可跳过。")
    try:
        from studio_bundle import check
        count = check(root, fast=True)
        row["detail"] = f"已快速检查 {count} 个静态文件，未逐个校验哈希。"
    except (ImportError, ValueError, OSError) as exc:
        row["missing"].append(str(exc))
    gpu = [root / f"build/generation_{n}_gpu.exe" for n in
           ("height_patch", "height_zone", "material", "material_weights")]
    add("gpu", "地形计算工具", root / "build",
        "运行 .\\generation_material_build.ps1 编译四个 GPU 程序。仅采集 F9 时可跳过。", files=gpu)
    return rows
