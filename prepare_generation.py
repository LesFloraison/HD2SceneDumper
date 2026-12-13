"""Prepare immutable generation inputs once from unrelocated tables and game assets."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from decal_bindings import _levels
from generation_config import GenerationConfig


def required_levels(config):
    return sorted({v.u64(8) for g in config.locations.values()
                   for c in g.array(0x28, 24) for v in c.array(8, 456) if v.u64(8)})


def verify_inputs(directory):
    """Check the prepared static files without opening any mission or result."""
    directory = Path(directory)
    manifest = directory / "inputs.json"
    if not manifest.exists():  # A manually extracted configuration has no manifest.
        return None
    raw = manifest.read_bytes()
    doc = json.loads(raw)
    expected = doc["sha256"]
    tables = {p.relative_to(directory).as_posix() for p in (directory/"data").glob("generated_*.dl_bin")}
    extras = {p.relative_to(directory).as_posix() for p in (directory/"visibility").glob("generated_*.dl_bin")}
    levels = {p.relative_to(directory).as_posix() for p in (directory/"levels").glob("*")
              if re.fullmatch("[0-9a-f]{16}", p.name)}
    if (doc["build"] != 25480438 or not levels or not tables or len(levels) != doc["levels"]
            or len(tables) != doc["tables"] or set(expected) != tables | extras | levels):
        raise ValueError("Static input inventory does not match inputs.json")
    for name, digest in expected.items():
        with (directory/name).open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != digest:
                raise ValueError(f"Static input changed: {name}")
    return dict(tables=len(tables), levels=len(levels), component_tables=len(extras),
                manifest_sha256=hashlib.sha256(raw).hexdigest())


def prepare(source, destination, settings):
    """Copy only build data and extract unplaced .level resources, never mission output."""
    config = GenerationConfig(source)
    destination = Path(destination)
    tables = destination / "data"
    levels = destination / "levels"
    inputs = sorted(Path(source).glob("generated_*.dl_bin"))
    for file in inputs:
        config.records(file.name[10:-7])
    keys = required_levels(config)
    if not keys or not config.stamps:
        raise ValueError("No unplaced location assets found")
    tables.mkdir(parents=True, exist_ok=True)
    levels.mkdir(exist_ok=True)
    digests = {}

    def publish(path, data):
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError(f"Conflicting asset {path}, choose a fresh output directory")
        else:
            path.write_bytes(data)
        digests[path.relative_to(destination).as_posix()] = hashlib.sha256(data).hexdigest()

    for file in inputs:
        publish(tables / file.name, file.read_bytes())
    raw = _levels([f"0x{x:016x}" for x in keys], settings)
    for key in keys:
        name = f"{key:016x}"
        if "0x"+name not in raw:
            raise ValueError(f"Missing unplaced level {name}")
        publish(levels / name, raw["0x"+name])
    # Ordinary generation tables and presentation component tables have
    # different container formats. Keep the latter separate and optional.
    extra = Path(source)/"visibility"
    if extra.is_dir():
        visibility = destination/"visibility"
        visibility.mkdir(exist_ok=True)
        for name in ("entities", "destruction_settings", "entity_deltas"):
            file = extra/f"generated_{name}.dl_bin"
            publish(visibility/file.name, file.read_bytes())
    manifest = dict(build=25480438, tables=len(inputs), levels=len(keys), sha256=digests)
    (destination / "inputs.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--settings", type=Path, default=Path("settings.json"))
    args = parser.parse_args()
    result = prepare(args.tables, args.output, json.loads(args.settings.read_text(encoding="utf-8-sig")))
    print(f"Prepared {result['tables']} tables and {result['levels']} unplaced levels")
