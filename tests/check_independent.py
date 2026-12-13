"""Check standalone output against native build 25480438 hashes, without a local capture."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys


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


def authored_keys(scene):
    return {u["hash"] for u in scene["units"]
            if u["level"] or "prefab_hash" in u or "root_index" in u}


def root_signature(scene, keys, classes):
    """Project both scenes onto the authored model keys without using their poses to select rows."""
    poses = []
    direct = 0
    for unit in scene["units"]:
        key = unit["hash"]
        if key not in keys or classes[key] == "dynamic_root_collision":
            continue
        pose = [x if x else 0. for x in unit["pose"]]
        poses.append(struct.pack("<IQ16f", unit["level"], int(key, 16), *pose))
        direct += bool(unit["level"])
    return dict(numbered_roots=direct, unnumbered_roots=len(poses)-direct,
                sha256=hashlib.sha256(b"".join(sorted(poses))).hexdigest())


def check(folder, controls, classes=None):
    config = json.loads((folder/"independent.json").read_bytes())
    if config["source"] != "independent_generation" or config["density_tier"] != 2:
        raise ValueError("Expected an independent run at density tier 2")
    matches = [item for item in controls if item["seed"] == config["seed"]]
    if len(matches) != 1:
        raise ValueError("No unique native control for this F3FB")
    expected = matches[0]["sha256_and_counts"]
    actual = signature(folder)
    diff = {key: (expected.get(key), actual.get(key)) for key in sorted(expected.keys() | actual.keys())
            if expected.get(key) != actual.get(key)}
    if classes is not None:
        scene = json.loads((folder/"scene.json").read_bytes())
        roots = root_signature(scene, authored_keys(scene), classes)
        if roots != matches[0]["authored_without_dynamic_root_collision"]:
            diff["authored_roots"] = (matches[0]["authored_without_dynamic_root_collision"], roots)
    return diff


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--physics-settings", type=Path,
                        help="Also check authored model poses without dynamic root collision (settings.json)")
    args = parser.parse_args()
    controls = json.loads(Path(__file__).with_name("independent_controls.json").read_bytes())
    classes = None
    if args.physics_settings:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from compare_physics import resource_classes
        keys = set()
        for folder in args.folders:
            keys.update(authored_keys(json.loads((folder/"scene.json").read_bytes())))
        classes, _ = resource_classes(keys, json.loads(args.physics_settings.read_bytes()))
    failed = False
    for folder in args.folders:
        try:
            diff = check(folder, controls, classes)
        except (KeyError, TypeError, ValueError, OSError, struct.error) as exc:
            parser.error(str(exc))
        if diff:
            failed = True
            print(folder, json.dumps(diff, indent=2))
        else:
            print(folder, "Matched terrain, ordered stamps, scatter bytes and level resource counts")
            if classes is not None:
                print(folder, "Matched authored model poses without dynamic root collision")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
