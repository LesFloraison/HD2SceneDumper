"""Exercise all 20 mission layers on a small, test-only Landscape.

    python -B tests/ground_arrays.py [path/to/job.json] [--prepare-only]
    ./Preview.ps1 -Capture .cache/ground-arrays -Test -CapturedView

The imported test level uses the original job's full-resolution texture files
and synthetic heights. The near view looks down at a multi-layer transition.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import export_scene as ex
import ground_blend
import smoke


DEFAULT_JOB = (ROOT / "captures" / "20261212_193633_479"
               / "Mission_20261212_193633_479_195808_045394" / "job.json")
OUTPUT = ROOT / ".cache" / "ground-arrays"


def prepare(source, folder):
    original = ex.read(source)["terrain"]
    layers = original["layers"]
    if (len(layers) != 20 or len({row["slot"] for row in layers}) != 20
            or len({(row["weight"], row["channel"]) for row in layers}) != 20
            or any("blend_mode" not in row for row in layers)):
        raise ValueError("Expected a prepared height blend with 20 distinct terrain layers")
    images = {Path(row[key]) for row in layers for key in ("weight", "albedo", "nar", "displacement")}
    if len(images) != 65:
        raise ValueError("Fixture must exercise 65 distinct texture inputs before array packing")
    for image in images:
        if not image.is_file():
            raise FileNotFoundError(image)

    fixture = folder / "smoke"
    smoke.make(fixture)
    grid = ex.read(fixture / "terrain.json")
    # Keep the material grid at its original resolution. Only the synthetic
    # geometry is small. Leave unrelated stamps, models and water out of the job.
    terrain = dict(width=grid["width"], height=grid["height"], height_file=str(fixture / "height.u16"),
                   material_width=original["material_width"], material_height=original["material_height"],
                   layers=layers)
    job = dict(folder="/Game/Captures/" + folder.name, assets=[], terrain=terrain,
               camera=[0, 0, 1800, -78, 25, 0])
    report = dict(level=folder.name, status="prepared", verified=False, test_only=True,
                  full_fidelity_verified=False, source_job=str(source), terrain=True,
                  terrain_grid=[grid["width"], grid["height"]], terrain_blend={"enabled": True})
    ground_blend.plan_arrays(job["terrain"], report)
    plan = report["terrain_arrays"]
    packed = {(group["field"], path) for group in terrain["arrays"] for path in group["files"]}
    expected = {(key, row[key]) for row in layers for key in ("albedo", "nar", "displacement")}
    if plan["weights"] != 5 or plan["slices"] != 60 or packed != expected:
        raise ValueError("Array plan must preserve 5 weights and all 60 source slices")
    ex.write(folder / "job.json", job)
    ex.write(folder / "report.json", report)
    ex.write(folder.parent / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", type=Path, nargs="?", default=DEFAULT_JOB)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    with ex.queue():
        folder = OUTPUT / datetime.now().strftime("Test_ground_arrays_%Y%m%d_%H%M%S_%f")
        report = prepare(args.job.resolve(strict=True), folder)
        print(folder / "job.json", flush=True)
        print(json.dumps(report["terrain_arrays"], indent=2), flush=True)
        if not args.prepare_only:
            cfg = {key: Path(value) for key, value in (ex.DEFAULTS | ex.read(ROOT / "settings.json")).items()}
            ex.finish_import(cfg, folder, report)
            print(report["map"])


if __name__ == "__main__":
    main()
