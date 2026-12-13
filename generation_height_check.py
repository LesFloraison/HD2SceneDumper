"""Check the first op 92 readback from a generated layout."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from generation_config import GenerationConfig
from generation_height_mesh import height_field


def compare(predicted, path):
    expected = np.fromfile(path, dtype="<f4").reshape(predicted.shape)
    different = predicted.view("<u4") != expected.view("<u4")
    return dict(verified=not different.any(), mismatches=int(different.sum()), pixels=predicted.size,
                max_error_m=float(np.max(np.abs(predicted-expected))),
                predicted_sha256=hashlib.sha256(predicted).hexdigest(),
                observed_sha256=hashlib.sha256(expected).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--gpu", type=Path, default=Path("build/generation_material_gpu.exe"))
    parser.add_argument("--grid-trace", type=Path, help="Use upstream regular-grid heights and flags in isolation")
    parser.add_argument("--reference", type=Path, help="Directory with first intermediate height readbacks")
    parser.add_argument("--output", type=Path, help="New .f32 file for accepted attempt")
    parser.add_argument("--full", action="store_true", help="Save 4096 squared op 64 instead of 1024 squared op 92")
    parser.add_argument("--all", action="store_true", help="Also verify the rejected attempts")
    args = parser.parse_args()
    if args.full and args.reference:
        parser.error("--reference is only available for op 92")
    if not args.reference and not args.output:
        parser.error("Specify --reference or --output")
    layout = json.loads(args.layout.read_text(encoding="utf-8"))
    config = GenerationConfig(args.config / "data")
    checks = []
    for row in layout["attempts"]:
        seed = row["seed"]
        if not args.all and seed != layout["effective_seed"]:
            continue
        if args.grid_trace:
            inputs = args.grid_trace / f"height_grid_{seed}.json"
            h, flags = zip(*json.loads(inputs.read_text(encoding="utf-8")), strict=True)
            h = np.asarray(h, dtype=np.float32) * np.float32(512)
        else:
            from generation_grid_heights import corner_fields
            h, flags = corner_fields(config, layout["fields"], row)
        predicted = height_field(config, layout["fields"], row, h, flags, args.gpu, quarter=not args.full)
        if args.output and seed == layout["effective_seed"]:
            with args.output.open("xb") as stream:
                predicted.tofile(stream)
        if args.reference:
            path = args.reference / f"height_{seed}_pass_87.f32"
            checks.append(dict(seed=seed, **compare(predicted, path)))
    if args.reference:
        source = "layout_and_grid_trace" if args.grid_trace else "generated_layout"
        print(json.dumps(dict(source=source, attempts=checks), indent=2))
        if not checks or not all(r["verified"] for r in checks):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
