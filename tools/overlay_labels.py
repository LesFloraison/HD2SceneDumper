"""Small UTF-8 lookup table for the in-game stage overlay, from local files only."""
from collections import defaultdict
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from generation_config import GenerationConfig
from scene_catalog import SceneCatalog


def _field(text):
    # Localized descriptions can contain line breaks. Keep a single TSV field
    # even for controls, embedded NUL, or an unpaired surrogate from JSON.
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def generate(root: Path) -> bytes:
    """Return P/M/O names and K package hints, or no labels on capture-only installs."""
    root = Path(root)
    directory = root / "build/independent-config/data"
    if not (directory / "generated_planet_data.dl_bin").is_file():
        return b""

    config = GenerationConfig(directory)
    catalog = SceneCatalog(root, config, extract=False)
    lines = []

    def add(kind, key, name, detail):
        code = f"{key:016X}" if kind == "K" else f"{key:08X}"
        lines.append(f"{kind}\t{code}\t{_field(name) or code}\t{_field(detail)}\n")

    # The two fields are planet resource packages in build 25480438. Many
    # planets share a package, sometimes across biomes. Never infer a name.
    packages = defaultdict(list)
    for key, planet in sorted(catalog.planets.items()):
        add("P", key, planet["name"], planet["biome_label"])
        for offset, role in ((0x308, "选星资源"), (0x300, "行动资源")):
            package = config.planets[key].u64(offset)
            if package:
                packages[package].append((role, planet["biome_label"]))
    for key, mission in sorted(catalog.missions.items()):
        add("M", key, mission["name"], mission["kind_label"])
    for key, label in sorted(catalog.objectives.items()):
        add("O", key, label, config.objective_name(key))
    for key, refs in sorted(packages.items()):
        roles, biomes = zip(*refs)
        if len(set(roles)) != 1:
            continue  # An ambiguous role cannot identify a selection stage.
        biome = biomes[0] if len(set(biomes)) == 1 else "多群系"
        detail = f"{biome} · {len(refs)} 颗共用" if len(refs) > 1 else biome
        add("K", key, roles[0], detail)
    return "".join(lines).encode("utf-8")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stdout", action="store_true", required=True, help="Write UTF-8 TSV to stdout")
    parser.parse_args()
    sys.stdout.buffer.write(generate(ROOT))
