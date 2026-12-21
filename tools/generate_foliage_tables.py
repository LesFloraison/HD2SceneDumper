"""Index the final material IDs by their native shader, not by planet or mesh.

Run with the project's Python, optionally with --check. Filediver GLBs expose
child names and parameters but omit the parent ID needed to choose the shader.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.generate_weathering_tables import _extract


# Verified main-world pixel programs in 25480438. The two scatter programs
# differ in LUT indexing even though both expose grading_group_id_trunk.
# Keep billboard/depth programs out of the near-mesh importer.
FAMILIES = {
    "bush": ("0x4f52682e0bb9ecc0", "0x6a87761102399672", "0x39c2f70d289c61f3",
             "0x815ff3c862ccfd88", "0xc7ca726ae72f5218"),
    "scatter": ("0x8e821845fa7135ae", "0x8b78cffd0a201a7c", "0xe183904a20a75a0d"),
    "scatter_dual": ("0xa9effeb4ea1cd335",),
    "pebble": ("0x091e48f5335a3282",),
    "unit": ("0x2d75cc65d25ef565", "0x933b8482eb2b2499", "0xd6d188bbd5e536d0",
             "0xffcaaf89609cc54c"),
}


def generate(game, fd):
    parents = {p: family for family, ids in FAMILIES.items() for p in ids}
    expression = "BaseMaterial in [" + ",".join(map(repr, parents)) + "]"
    cmd = [fd, "-g", game, "-T", "material", "--list-format", "%n", "-m", expression]
    result = subprocess.run(cmd, capture_output=True, check=True, timeout=300)
    ids = {"0x" + row for row in result.stdout.decode().splitlines() if re.fullmatch("[a-f0-9]{16}", row)}
    if len(ids) != 305:
        raise ValueError(f"Unexpected build 25480438 foliage inventory ({len(ids)} materials)")
    table = {p: dict(family=family, materials=[]) for p, family in parents.items()}
    for key, header in sorted(_extract(game, fd, ids).items()):
        table[header["parent"]]["materials"].append(key)
    if not all(row["materials"] for row in table.values()):
        raise ValueError("Missing foliage parent in the game catalogue")
    return dict(build="25480438", parents=table)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=ROOT / "settings.json")
    parser.add_argument("--output", type=Path, default=ROOT / "foliage_materials.json")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    cfg = json.loads(args.settings.read_text(encoding="utf-8-sig"))
    data = generate(cfg["game"], cfg["filediver"])
    text = json.dumps(data, sort_keys=True, indent=2) + "\n"
    if args.check:
        if args.output.read_text(encoding="utf-8") != text:
            raise ValueError("Generated foliage table differs")
    else:
        args.output.write_text(text, encoding="utf-8")
    print("Verified build 25480438 foliage material parents")
