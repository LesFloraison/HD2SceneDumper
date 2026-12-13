"""Run a new solo HD2 level from a generation seed, then import and compare it."""
import argparse
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import time

from generation_passes import verify_trace
from generation_grid import verify_grid_trace
from generation_routes import verify_route_trace
from generation_seed import decode_seed, derive_fields, encode_seed, extract_seed, load_seed

ROOT = Path(__file__).resolve().parent
PROFILE = "scene-lab"
MOD = "local.hd2-forward"
BUILD = "25480438"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def cli_call(cli, *args):
    return subprocess.check_output([cli, *args], encoding="utf-8-sig", errors="replace", timeout=90)


def build_generator(hf):
    shell = shutil.which("pwsh") or "powershell.exe"
    subprocess.run([shell, "-NoProfile", "-File", ROOT / "mod/build.ps1",
                    "-HellForge", hf, "-Generation"], check=True)
    return ROOT / "build/mod/generate.dll"


def prepare_profile(cli):
    profiles = json.loads(cli_call(cli, "profiles"))["profiles"]
    profile = next((p for p in profiles if p["name"] == PROFILE), None)
    if not profile:
        cli_call(cli, "profiles", "--create", PROFILE, "--template", "unlock-all")
    elif profile["template"] != "unlock-all" or profile["selected"]:
        raise RuntimeError(f"Expected a dedicated, unselected {PROFILE} development profile")


def archive_inputs(hf, archive):
    """Keep mission evidence locally before the launcher's session rotation."""
    for session in (hf / "logs/sessions").glob("*"):
        if not re.fullmatch("[0-9a-f]{32}", session.name) or not session.is_dir():
            continue
        bodies = session / "backend/mission-bodies"
        files = list(bodies.glob("*-Operation_Mission_Start.json"))
        if not files:
            continue
        files.extend(bodies.glob("*-Operation_Create.json"))
        files.extend((session / "engine-logs").glob("*.txt"))
        for src in files:
            dest = archive / session.name / src.relative_to(session)
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                # These logs may contain local profile IDs. Keep them out of Git.
                temp = dest.with_suffix(dest.suffix + ".tmp")
                shutil.copyfile(src, temp)
                temp.replace(dest)


def session_path(started, hf):
    run = hf / "logs/sessions" / started["runId"]
    if (started.get("event") != "started" or started.get("profile") != PROFILE or
            started.get("war") != "open" or not re.fullmatch("[0-9a-f]{32}", started["runId"])
            or Path(started["run"]) != run):
        raise RuntimeError("Unexpected HellForge play response")
    return run


def request(folder, run, seed, delay_ms, drop, trace_layout=False):
    info = (run / "session.log").read_text(encoding="utf-8-sig", errors="replace")
    if "multiplayer off" not in info or f"game build {BUILD}" not in info or "Local PlayFab on" not in info:
        raise RuntimeError("Unconfirmed offline build or multiplayer settings")
    temp = folder / "request.tmp"
    if seed is None:
        payload = "tables\n"
    else:
        extra = "layout\n" if trace_layout else ""
        payload = f"{seed}\n{delay_ms} {drop[0]:.8f} {drop[1]:.8f}\n{extra}"
    temp.write_text(f"{run.name}\n{payload}", encoding="ascii")
    temp.rename(folder / "request.txt")


def ended(run):
    # HellForge also writes result.json while preparing or observing the game.
    try:
        return read(run / "result.json").get("status") in ("observed", "failed", "cleanup_failed")
    except (FileNotFoundError, json.JSONDecodeError):
        return False


def stop_generation(cli, hf, folder, run):
    """Also recover an acknowledged session if the CLI subsequently failed."""
    if run is None:
        try:
            run = session_path(read(folder / "play.json"), hf)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            # No trustworthy session id. Never fall back to a global stop.
            return
    if not ended(run):
        cli_call(cli, "stop", "--run", run, "--wait", "yes")
    if not ended(run):
        raise RuntimeError(f"Check session cleanup for {run} before removing hd2-forward")


def check_scene(scene, run):
    """The F9 publisher can preserve partial data. Do not silently import it."""
    detail = read(scene)
    if detail.get("session") != run.name or detail.get("build") != BUILD or detail.get("test_only"):
        raise RuntimeError("Generated scene has the wrong session, build or mode")
    if not detail.get("terrain") or not detail.get("units") or detail.get("nodes_file") != "nodes.json":
        raise RuntimeError(f"Incomplete generation capture in {scene.parent}")
    for name in ("terrain.json", "height.u16", "material.u32", "zone.u32", "stamps.json",
                 "nodes.json", "nodes.bin", "meshes.bin", "environment.json", "water.json"):
        path = scene.parent / name
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f"Missing generated scene data: {path}")
    from compare_generation import Capture
    capture = Capture(scene.parent)
    if capture.info["issues"]:
        raise RuntimeError(f"Incomplete capture in {scene.parent}: {capture.info['issues']}")
    capture.scatter()
    for name, dtype, prefix in (("height.u16", "<u2", ""), ("material.u32", "<u4", "material_"),
                                ("zone.u32", "<u4", "zone_")):
        capture.raster(name, dtype, prefix)


def generate(hf, folder, seed, delay_ms, drop, timeout, trace_layout=False):
    """Only this process's fresh CLI run can consume the temporary mod request."""
    cli = hf / "app/cli/HellForge.Cli.exe"
    processes = subprocess.check_output(["tasklist", "/FI", "IMAGENAME eq helldivers2.exe"])
    if b"helldivers2.exe" in processes.lower():
        raise RuntimeError("Close the existing game before running the generator")
    prepare_profile(cli)
    archive_inputs(hf, ROOT / "build/session-archive")
    mod = hf / "mods/hd2-forward"
    mod.mkdir()  # exclusively owned, never overwrite another installation
    run = None
    try:
        shutil.copyfile(build_generator(hf), mod / "generate.dll")
        (mod / "outputs.txt").write_text(str(folder) + "\n", encoding="utf-8")
        save(mod / "hellforge-mod.json", {
            "format": 1, "id": MOD, "name": "HD2 Forward (one offline session)", "version": "0.1.0",
            "gameplay": True, "code": {"dll": "generate.dll", "sdk": 20, "prebuilt": True, "game": BUILD},
        })
        # Use a file rather than a pipe shared by the CLI's background process.
        launch = folder / "play.json"
        with launch.open("wb") as stream:
            subprocess.run([cli, "play", "--profile", PROFILE, "--multiplayer", "no", "--war", "open",
                            "--local-playfab", "yes", "--engine-log", "yes"],
                           stdout=stream, stderr=subprocess.STDOUT, check=True, timeout=120)
        run = session_path(read(launch), hf)
        print("Offline run", run.name, flush=True)
        log = run / f"mod-{MOD}.log"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if ended(run):
                raise RuntimeError(f"Game exited before generation completed. See {run}")
            if (run / "modloader.log").is_file() and not log.exists():
                startup = (run / "session.log").read_text(encoding="utf-8-sig", errors="replace")
                if "Mods:" in startup and f"Mod: {MOD} " not in startup:
                    raise RuntimeError(f"HellForge did not load the temporary generator. See {run}")
            if log.exists():
                if not (folder / "request.txt").exists():
                    request(folder, run, seed, delay_ms, drop, trace_layout)
                messages = log.read_text(encoding="utf-8", errors="replace")
                if "Generation failed:" in messages:
                    raise RuntimeError(messages.split("Generation failed:")[-1].splitlines()[0])
                if seed is None and "Static tables exported" in messages:
                    return folder / "config", run
                if "Generation complete" in messages:
                    scene, = folder.glob("*/scene.json")
                    check_scene(scene, run)
                    return scene.parent, run
            time.sleep(.5)
        raise TimeoutError(f"Timed out waiting for generation. See {run}")
    finally:
        # Disarm first, including on Ctrl+C. Never stop another play session.
        try:
            (folder / "request.txt").unlink(missing_ok=True)
        finally:
            stop_generation(cli, hf, folder, run)
            for name in ("hellforge-mod.json", "outputs.txt", "generate.dll"):
                (mod / name).unlink(missing_ok=True)
            mod.rmdir()
            (folder / "request.tmp").unlink(missing_ok=True)


def evidence(run, folder, seed):
    """Cross-check the engine's own archived input and the independent PRNG model."""
    logged = []
    for path in (run / "engine-logs").glob("*.txt"):
        logged.extend(re.findall(r"\[LevelGeneration\] Setting up level generation with seed (\w+)",
                                 path.read_text(encoding="utf-8", errors="replace")))
    trace = read(folder / "pass_trace.json")
    fields = decode_seed(seed)
    report = verify_trace(trace)
    report["random_states_match"] = report.pop("verified")
    report.update(session=run.name, logged_seeds=logged, input_matches=logged == [seed],
                  objectives_match=fields["objective_ids"] == trace["selected_objectives"],
                  initial_matches=fields["mission_seed"] == trace["initial"],
                  final_matches=trace["effective"] == trace["attempts"][-1]["seed"] and
                  trace["restarts"] + 1 == len(trace["attempts"]))
    for key, verify in (("grid", verify_grid_trace), ("route", verify_route_trace)):
        path = folder / f"{key}_trace.jsonl"
        if path.exists():
            stage = report[key] = verify(path)
            stage["attempts_match"] = ([x["seed"] for x in stage["samples"]] ==
                                       [x["seed"] for x in trace["attempts"]])
            stage["verified"] &= stage["attempts_match"]
    report["scope"] = ("Seed, objectives, retry/pass random states and any sampled sites. "
                       "Missing site traces are untested. Scene agreement is separate.")
    report["unsampled"] = [key for key in ("grid", "route") if key not in report]
    report["verified"] = (all(report[k] for k in ("random_states_match", "input_matches",
                              "objectives_match", "initial_matches", "final_matches"))
                          and all(report[k]["verified"] for k in ("grid", "route") if k in report))
    save(folder / "generation.json", report)
    if not report["input_matches"] or not report["initial_matches"]:
        raise ValueError("The native generation input differs from the request")
    return report


def resolve_input(hf, capture, value):
    if capture:
        history = extract_seed(capture, hf)
        if history.get("cross_checks", {}).get("full_seed_from_recipe"):
            seed = encode_seed(derive_fields(history["recipe"]))
            if seed != history["seed"]:
                raise ValueError("Derived input disagrees with the archived descriptor")
            return dict(seed=seed, recipe=history["recipe"], source=history["source"])
        return history
    seed = load_seed(value)
    source = {"seed": seed}
    if not re.fullmatch("[a-fA-F0-9]+", value):
        obj = read(Path(value))
        if isinstance(obj, dict) and "operation_seed" in obj:
            source["recipe"] = obj
    return source


def compare_raw(reference, scene, folder, hf, seed):
    import compare_generation
    result = compare_generation.compare(reference, scene)
    try:
        history = extract_seed(reference, hf)
    except (OSError, ValueError, KeyError) as exc:
        result["history_error"] = str(exc)
    else:
        save(folder / "history.json", history)
        result["same_generation_seed"] = seed == history["seed"]
    save(folder / "comparison.json", result)
    print("Exact static match", result["static_exact"], "report", folder / "comparison.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--seed", help="F3FB string or a generation input JSON file")
    inputs.add_argument("--capture", type=Path, help="Resolve the input from this capture's session logs")
    inputs.add_argument("--tables-only", action="store_true",
                        help="Read build data from the offline ship and exit without starting a mission")
    parser.add_argument("--reference", type=Path, help="Compare after generation (default: --capture)")
    parser.add_argument("--raw-only", action="store_true", help="Skip UE import")
    parser.add_argument("--trace-layout", action="store_true",
                        help="Export read-only source settings before generation and sample layout for validation")
    parser.add_argument("--delay-ms", type=int, default=2500, help="Wait in Mission before collecting the world")
    parser.add_argument("--drop", nargs=2, type=float, default=(0., 0.), metavar=("X", "Y"))
    parser.add_argument("--timeout", type=int, default=360, help="Offline game timeout in seconds")
    args = parser.parse_args()
    if not (0 <= args.delay_ms <= 60000 and args.timeout > 0 and
            all(math.isfinite(v) and abs(v) <= 1024 for v in args.drop)):
        parser.error("Invalid delay, timeout or drop position")
    hf = Path(read(ROOT / "settings.json")["game"]).parent
    folder = ROOT / "build/generation" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    if args.tables_only:
        if args.trace_layout or args.reference:
            parser.error("--tables-only cannot trace or compare a mission")
        folder.mkdir(parents=True)
        tables, _ = generate(hf, folder, None, 0, (0., 0.), args.timeout)
        print("Static tables", tables)
        return
    source = resolve_input(hf, args.capture, args.seed)
    seed = source["seed"]
    fields = decode_seed(seed)
    if not 1 <= fields["difficulty"] <= 10 or fields["race"] not in (2, 3, 4):
        parser.error("Expected difficulty 1..10 and faction 2..4")
    folder.mkdir(parents=True)
    print("Generation folder", folder, flush=True)
    game_dll = hf / "game/data/game/game.dll"
    save(folder / "input.json", dict(source, fields=fields, delay_ms=args.delay_ms, drop=args.drop,
                                     build=BUILD, game_sha256=hashlib.sha256(game_dll.read_bytes()).hexdigest()))
    scene, run = generate(hf, folder, seed, args.delay_ms, args.drop, args.timeout, args.trace_layout)
    report = evidence(run, folder, seed)
    print("Raw scene", scene, "random states verified", report["random_states_match"],
          "objectives matched", report["objectives_match"], flush=True)
    for stage in ("grid", "route"):
        print(stage, "sites verified", report.get(stage, {}).get("verified", "no sample"), flush=True)

    reference = args.reference or args.capture
    if reference:
        compare_raw(reference, scene, folder, hf, seed)
    if not args.raw_only:
        subprocess.run([read(ROOT / "settings.json")["python"], ROOT / "export_scene.py", scene], check=True)
        if reference and (reference / "report.json").is_file():
            import compare_imports
            comparison = compare_imports.compare(reference, scene)
            save(folder / "imports.json", comparison)
            print("Exact import input match", comparison["inputs_exact"], "report", folder / "imports.json")
        elif reference:
            print("No UE report for the reference. Only the raw scenes were compared.")


if __name__ == "__main__":
    main()
