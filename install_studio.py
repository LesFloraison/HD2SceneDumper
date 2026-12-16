"""Windows setup for the offline F9 tool and independent generator. Standard library only."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import studio_bundle
from studio_health import runtime_checks


ROOT = Path(__file__).resolve().parent
PACKAGE = "HD2SceneStudio-25480438-static.zip"
MOD_ID = "local.hd2-scene-dumper"
MOD_FILES = ("hd2_scene_dumper.dll", "hellforge-mod.json")
PS = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned"]


def read_json(path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"{path} 不是有效 JSON。请先修复，或备份后移走该文件。") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"{path} 应为 JSON 对象")
    return doc


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("Engine", "Filediver", "HellForge", "StaticPack"):
        parser.add_argument("--" + key, dest=key.lower(), type=Path)
    modes = parser.add_mutually_exclusive_group()
    for key in ("Interactive", "Preflight", "CheckOnly"):
        modes.add_argument("--" + key, dest=key.lower(), action="store_true")
    for key in ("SkipBuild", "NoPip", "CaptureOnly"):
        parser.add_argument("--" + key, dest=key.lower(), action="store_true")
    opts = parser.parse_args(argv)
    if opts.staticpack and (opts.captureonly or opts.checkonly):
        parser.error("-StaticPack 用于完整安装或预检，不能与 -CheckOnly 或 -CaptureOnly 同用")
    return opts


def choose(label, value, interactive):
    if interactive:
        default = f" [{value}]" if value else ""
        entered = input(label + default + "\n> ").strip().strip('"')
        if entered:
            value = Path(os.path.expandvars(entered)).expanduser()
    return Path(value).resolve() if value else None


def first_existing(*paths):
    return next((Path(p) for p in paths if p and Path(p).exists()), None)


def configure(root, previous, opts):
    """Explicit paths override saved values. Only suggest known local locations."""
    if opts.checkonly:
        return previous.copy()
    if opts.interactive:
        print("\nHD2 Scene Studio  ·  安装向导")
        print("可以拖入目录或文件，按回车接受方括号中的路径。按 Ctrl+C 退出。")
        print("1  完整安装，包含独立生成及同局验证\n2  仅安装 F9 采集及 UE 导入")
        mode = input("选择功能 [1] > ").strip() or "1"
        if mode not in ("1", "2"):
            raise ValueError("请选择 1 或 2")
        opts.captureonly = mode == "2"

    saved_game = previous.get("game")
    hf = opts.hellforge or (Path(saved_game).parent if saved_game else None) or first_existing(
        root.parent / "HellForge", root / "HellForge")
    engine = opts.engine or previous.get("engine") or first_existing(
        os.environ.get("UE_ROOT"), root.parent / "UE_5.6",
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Epic Games/UE_5.6")
    fd = opts.filediver or previous.get("filediver") or first_existing(
        root / "tools/filediver-cli/filediver.exe", root.parent / "filediver-cli/filediver.exe",
        root.parent / "HF_analysis/tools/filediver-v0.7.74/filediver-cli/filediver.exe",
        shutil.which("filediver.exe"))
    hf = choose("HellForge 根目录（含 app 和 game）", hf, opts.interactive)
    engine = choose("UE 5.6.1 根目录（含 Engine，源码版请指定实际构建目录）", engine, opts.interactive)
    fd = choose("Filediver CLI 的 filediver.exe 或所在文件夹", fd, opts.interactive)
    if hf and hf.name.lower() == "game" and (hf.parent / "app/engine.json").is_file():
        hf = hf.parent
    if engine and engine.name.lower() == "engine" and (engine / "Build/Build.version").is_file():
        engine = engine.parent
    if fd and fd.is_dir():
        fd = fd / "filediver.exe"
    if not opts.captureonly:
        if not opts.staticpack:
            try:
                studio_bundle.check(root, fast=True)
            except (OSError, ValueError):
                opts.staticpack = first_existing(root / PACKAGE, root / "build/deployment" / PACKAGE)
        if opts.interactive:
            opts.staticpack = choose("静态数据 ZIP（已有完整配置时可留空）", opts.staticpack, True)

    return dict(previous, python=sys.executable, game=str(hf / "game") if hf else "",
                engine=str(engine or ""), filediver=str(fd or ""))


def dependencies(python):
    # Use the exact interpreter that the launcher will use, also for virtual environments.
    code = """import sys, numpy, PIL
if sys.version_info < (3, 11) or sys.maxsize <= 2**32:
    sys.exit(1)
if tuple(map(int,numpy.__version__.split('.')[:2])) < (1,25) or int(PIL.__version__.split('.')[0]) < 10:
    sys.exit(1)
print('NumPy', numpy.__version__, 'Pillow', PIL.__version__)
"""
    if not isinstance(python, (str, Path)) or not Path(python).is_file():
        return ""
    result = subprocess.run([python, "-B", "-c", code], capture_output=True, timeout=45)
    return result.stdout.decode(errors="replace").strip() if result.returncode == 0 else ""


def install_dependencies(root, python):
    location = root / "build/studio-venv"
    target = location / "Scripts/python.exe"
    if not target.exists() or subprocess.run(
            [target, "-B", "-c", "import sys; sys.exit(sys.version_info < (3,11) or sys.maxsize <= 2**32)"],
            capture_output=True, timeout=10).returncode:
        subprocess.run([python, "-m", "venv", location], check=True)
    subprocess.run([target, "-m", "pip", "install", "--disable-pip-version-check",
                    "-r", root / "requirements.txt"], check=True)
    if not dependencies(target):
        raise ValueError(f"安装依赖后仍无法加载 NumPy 或 Pillow，请检查 {target}")
    return str(target)


def toolchain(hf, engine):
    sdk = hf / "app/sdk/hellforge_mod.h"
    if not sdk.is_file() or not re.search(r"(?m)^\s*#define\s+HF_MOD_SDK_VERSION\s+20\b",
                                           sdk.read_text(encoding="utf-8-sig", errors="replace")):
        yield f"请安装 HellForge SDK 20，检查 {sdk}"
    build = engine / "Engine/Build/BatchFiles/Build.bat"
    if not build.is_file():
        yield f"找不到 UnrealBuildTool 构建入口 {build}"
    vswhere = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft Visual Studio/Installer/vswhere.exe"
    if not vswhere.is_file() or not subprocess.run(
            [vswhere, "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
             "-property", "installationPath"], capture_output=True).stdout.strip():
        yield "未发现 MSVC x64。请在 Visual Studio Installer 安装 C++ x64 构建工具和 Windows SDK。"


def ensure_idle():
    status = subprocess.run([*PS, "-Command",
                             "if (Get-Process -Name helldivers2,HellForge.Session -ErrorAction SilentlyContinue) "
                             "{ exit 2 }; exit 0"])
    if status.returncode == 2:
        raise ValueError("请退出游戏和 HellForge 会话后再安装。")
    status.check_returncode()


def verify_mod_folder(mod):
    if mod.exists():
        manifest = mod / "hellforge-mod.json"
        if not manifest.is_file() or read_json(manifest).get("id") != MOD_ID:
            raise ValueError(f"目标文件夹不属于本工具，已停止部署 {mod}")


def verify_stage(root):
    stage = root / "build/mod"
    if not (stage / "hellforge-mod.json").is_file():
        raise ValueError("找不到 build/mod/hellforge-mod.json，请去掉 -SkipBuild 后重新安装。")
    doc = read_json(stage / "hellforge-mod.json")
    source = root / "mod/hellforge-mod.json"
    if source.is_file() and doc.get("version") != read_json(source).get("version"):
        raise ValueError("build/mod 与本项目模组版本不一致，请去掉 -SkipBuild 后重新安装。")
    code = doc.get("code", {})
    if (doc.get("id") != MOD_ID or not isinstance(code, dict)
            or code.get("sdk") != 20 or str(code.get("game")) != "25480438"
            or code.get("dll") != MOD_FILES[0] or not (stage / MOD_FILES[0]).is_file()):
        raise ValueError("build/mod 缺少匹配的 F9 模组，请去掉 -SkipBuild 后重新安装。")


def report(rows, keys):
    failures = []
    for row in rows:
        if row["key"] not in keys:
            continue
        print(f"[{'缺失' if row['missing'] else '通过'}] {row['name']}  {row['path']}")
        if row["detail"]:
            print("       " + row["detail"])
        if row["warning"]:
            print("  提示 " + row["warning"])
        if row["missing"]:
            failures.append(f"{row['name']}  " + "，".join(row["missing"]) + "\n  " + row["hint"])
    return failures


def validate(root, settings, opts):
    installed = opts.checkonly
    print("\n检查当前安装" if installed else "\n检查安装条件")
    print("工作目录  " + str(root))
    keys = {"python", "game", "engine", "filediver", "launcher"}
    if installed:
        keys.add("mod")
    if installed or opts.skipbuild:
        keys.add("importer")
        if not opts.captureonly:
            keys.add("gpu")
    failures = report(runtime_checks(root, settings), keys)
    python = settings.get("python")
    versions = dependencies(python)
    if versions:
        print("[通过] " + versions)
    elif installed or opts.nopip:
        failures.append("请为指定的 64 位 Python 3.11+ 安装 requirements.txt 中的依赖。")
    else:
        print("[计划] 在 build/studio-venv 创建或复用独立环境，用 pip 安装缺失的 Python 依赖。")
    if not opts.captureonly:
        try:
            if opts.staticpack:
                count = studio_bundle.install(root, opts.staticpack, dry_run=True)
                print(f"[通过] 静态包 {opts.staticpack}（{count} 个文件）")
            else:
                count = studio_bundle.check(root)
                print(f"[通过] 本地静态数据校验完成（{count} 个文件）")
        except (ValueError, OSError) as exc:
            failures.append(f"静态数据  {exc}\n  请指定 -StaticPack，或将 {PACKAGE} 放在项目根目录。"
                            "只需 F9 时可选 -CaptureOnly。")
    if not installed and settings.get("game") and settings.get("engine"):
        hf = Path(settings["game"]).parent
        mod = hf / "mods/hd2-scene-dumper"
        try:
            verify_mod_folder(mod)
            if opts.skipbuild:
                verify_stage(root)
            else:
                failures.extend(toolchain(hf, Path(settings["engine"])))
            ensure_idle()
        except (OSError, ValueError) as exc:
            failures.append(str(exc))
        if (mod / "outputs.txt").is_file():
            current = (mod / "outputs.txt").read_text(encoding="utf-8-sig").strip()
            if Path(current) != root / "captures":
                print(f"[注意] 安装将把 F9 输出从 {current} 改为 {root / 'captures'}。")
    if failures:
        raise ValueError("\n\n" + "\n\n".join("- " + item for item in failures))
    return not versions


def build_all(root, hf, engine, capture_only):
    builds = [("F9 模组和原生测试", "mod/build.ps1", "-HellForge", hf, "-Test")]
    if not capture_only:
        builds.append(("四个地形计算程序", "generation_material_build.ps1"))
    builds.append(("SceneDumperEditor", "BuildUE.ps1", "-Engine", engine))
    for label, script, *args in builds:
        print(f"\n正在构建 {label}", flush=True)
        subprocess.run([*PS, "-File", root / script, *args], cwd=root, check=True)


def atomic_write(path, data):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def mod_status(cli):
    result = subprocess.run([cli, "mods"], check=True, stdout=subprocess.PIPE)
    doc = json.loads(result.stdout)
    if not isinstance(doc, dict) or not isinstance(doc.get("mods"), list):
        raise ValueError("无法读取 HellForge 模组列表。")
    return next((m for m in doc["mods"] if isinstance(m, dict) and m.get("id") == MOD_ID), {})


def deploy(root, settings):
    """Publish only the owned mod. Keep the old paths usable if the CLI rejects it."""
    hf = Path(settings["game"]).parent
    cli = hf / "app/cli/HellForge.Cli.exe"
    mod = hf / "mods/hd2-scene-dumper"
    ensure_idle()
    verify_mod_folder(mod)
    captures = root / "captures"
    captures.mkdir(exist_ok=True)
    payload = {mod / name: (root / "build/mod" / name).read_bytes() for name in MOD_FILES}
    payload[mod / "outputs.txt"] = (str(captures) + "\r\n").encode("utf-8")
    # Optional local labels. Capture-only installations still show numeric IDs.
    if (root / "build/independent-config/data").is_dir():
        try:
            from tools.overlay_labels import generate
            labels = generate(root)
            if labels:
                payload[mod / "overlay-labels.tsv"] = labels
        except (ImportError, OSError, ValueError, KeyError) as error:
            print(f"无法生成浮层名称表，将保留已有名称或使用数字 ID。{error}")
    legacy = mod / "converter.txt"
    if legacy.is_file():
        lines = legacy.read_text(encoding="utf-8-sig").splitlines()
        if len(lines) > 1 and Path(lines[1]) == root / "export_scene.py":
            payload[legacy] = None
    originals = {path: path.read_bytes() if path.is_file() else None for path in payload}
    changed = []
    before = mod_status(cli) if mod.exists() else {}
    switched = False
    mod.mkdir(exist_ok=True, parents=True)
    try:
        for path, data in payload.items():
            if originals[path] == data:
                continue
            if data is None:
                path.unlink()
            else:
                atomic_write(path, data)
            changed.append(path)
        subprocess.run([cli, "mod-switch", "--id", MOD_ID, "--on", "yes"], check=True, stdout=subprocess.DEVNULL)
        switched = True
        status = mod_status(cli)
        if not status.get("enabled") or status.get("unsupported"):
            raise ValueError("HellForge 未接受采集模组，请检查 SDK 和游戏版本。")
        atomic_write(root / "settings.json", (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode())
    except BaseException:
        if switched and not before.get("enabled"):
            try:
                subprocess.run([cli, "mod-switch", "--id", MOD_ID, "--on", "no"], check=True)
            except (OSError, subprocess.SubprocessError):
                print("请在 HellForge 中确认 HD2 Scene Dumper 的启用状态。", file=sys.stderr)
        for path in reversed(changed):
            if originals[path] is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, originals[path])
        if not originals[mod / "hellforge-mod.json"] and not any(mod.iterdir()):
            mod.rmdir()
        raise


def run(root, opts):
    config = root / "settings.json"
    if opts.checkonly and not config.is_file():
        raise ValueError("尚未安装。请双击 Setup.cmd，或运行 Install.ps1 -Preflight 检查新机环境。")
    previous = read_json(config) if config.is_file() else {}
    for key in ("game", "engine", "filediver", "python"):
        if key in previous and not isinstance(previous[key], str):
            raise ValueError(f"settings.json 的 {key} 必须为路径字符串。请修复或备份后移走旧配置。")
    settings = configure(root, previous, opts)
    need_pip = validate(root, settings, opts)
    scope = "F9 采集与 UE 导入" if opts.captureonly else "F9 采集、独立生成与 UE 导入"
    if opts.checkonly or opts.preflight:
        print(f"\n{'安装检查' if opts.checkonly else '安装预检'}通过 · {scope}。未构建或部署。")
        return
    if opts.interactive:
        print(f"\n将安装 {scope}，并启用 HellForge 采集模组。请关闭本项目的 UE 和 Scene Studio。")
        if input("按回车继续安装，输入 N 取消 [Y/n] > ").strip().lower() not in ("", "y", "yes"):
            print("已取消安装。")
            return
    if need_pip:
        print("\n准备项目独立 Python 环境…", flush=True)
        settings["python"] = install_dependencies(root, settings["python"])
    if opts.staticpack:
        studio_bundle.install(root, opts.staticpack)
    if not opts.skipbuild:
        build_all(root, Path(settings["game"]).parent, Path(settings["engine"]), opts.captureonly)
        verify_stage(root)
        errors = report(runtime_checks(root, settings), {"importer"} if opts.captureonly else {"importer", "gpu"})
        if errors:
            raise ValueError("\n".join(errors))
    print("\n部署 F9 模组并保存路径…", flush=True)
    deploy(root, settings)
    print(f"\n安装完成 · {scope}\nPython  {settings['python']}\n下一步  双击 SceneStudio.cmd，查看右上角的环境与日志。")
    if not opts.captureonly:
        print("建议先选「独立生成」→「载入示例」→「仅生成原始场景文件」。")


if __name__ == "__main__":
    try:
        run(ROOT, arguments(sys.argv[1:]))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"\n安装检查或部署失败  {exc}", file=sys.stderr)
        sys.exit(1)
    except (EOFError, KeyboardInterrupt):
        print("\n操作已中止。")
        sys.exit(130)
