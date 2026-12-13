"""Check standalone output against native build 25480438 hashes, without a local capture."""
import argparse
import hashlib
import json
from pathlib import Path
import struct


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def signature(folder):
    """Hash ordered native float32 transforms and the level/resource multiset separately."""
    stamps = json.loads((folder/"stamps.json").read_bytes())
    scene = json.loads((folder/"scene.json").read_bytes())
    ordered = hashlib.sha256()
    for row in stamps["levels"]:
        pose = [x if x else 0. for x in row["pose"]]
        ordered.update(struct.pack("<Q16f", int(row["hash"], 16), *pose))
    direct = hashlib.sha256()
    inventory = sorted((u["level"], int(u["hash"], 16)) for u in scene["units"] if u["level"])
    for level, resource in inventory:
        direct.update(struct.pack("<IQ", level, resource))
    return dict(build=int(scene["build"]), levels=len(stamps["levels"]), direct_units=len(inventory),
                ordered_stamps=ordered.hexdigest(), direct_inventory=direct.hexdigest(),
                **{name: sha256(folder/name) for name in ("height.u16", "material.u32", "zone.u32", "scatter.bin")})


def check(folder, controls):
    config = json.loads((folder/"independent.json").read_bytes())
    if config["source"] != "independent_generation" or config["density_tier"] != 2:
        raise ValueError("Expected an independent run at density tier 2")
    matches = [item for item in controls if item["seed"] == config["seed"]]
    if len(matches) != 1:
        raise ValueError("No unique native control for this F3FB")
    expected = matches[0]["sha256_and_counts"]
    actual = signature(folder)
    return {key: (expected.get(key), actual.get(key)) for key in sorted(expected.keys() | actual.keys())
            if expected.get(key) != actual.get(key)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    args = parser.parse_args()
    controls = json.loads(Path(__file__).with_name("independent_controls.json").read_bytes())
    failed = False
    for folder in args.folders:
        try:
            diff = check(folder, controls)
        except (KeyError, TypeError, ValueError, OSError, struct.error) as exc:
            parser.error(str(exc))
        if diff:
            failed = True
            print(folder, json.dumps(diff, indent=2))
        else:
            print(folder, "Matched terrain, ordered stamps, scatter bytes and level resource counts")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
