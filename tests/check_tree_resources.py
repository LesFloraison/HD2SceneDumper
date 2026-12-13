"""Audit tree IDs across all authored levels, prefab choices and scatter presets.

Uses the original level cache and Filediver's resource catalogue. This checks
references, including inactive alternatives. It does not load a scene or choose
which branches a mission would activate.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from decal_bindings import _levels, _prefab, _roots
from generation_config import GenerationConfig
from generation_entities import _layer_metadata
from generation_scatter_static import _direct, _table
from generation_scatter_tables import _FILENAME, catalogue
from stingray_hash import id_string64


def _inventory(settings, kind):
    command = [settings["filediver"], "-g", settings["game"], "-T", kind, "-i", "*",
               "--list-format", "resource %n"]
    run = subprocess.run(command, capture_output=True, check=True, timeout=300, text=True,
                         encoding="utf-8", errors="replace",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    ids = {int(h, 16) for h in re.findall(r"(?m)^resource ([0-9a-fA-F]{16})$", run.stdout)}
    if not ids:
        raise ValueError(f"No {kind} resources listed by Filediver")
    return ids


def _keys(ids):
    return [f"0x{k:016x}" for k in sorted(ids)]


def _level_payloads(directory, settings, resources):
    """Use cached locations, then read every other original level in bounded batches."""
    pending = []
    for key in resources:
        path = directory / "levels" / key[2:]
        if path.is_file():
            yield key, path.read_bytes()
        else:
            pending.append(key)
    for i in range(0, len(pending), 256):
        batch = set(pending[i:i+256])
        files = _levels(batch, settings)
        if files.keys() != batch:
            raise ValueError("Could not extract every listed level")
        yield from files.items()


def coverage(directory, settings):
    config = GenerationConfig(directory / "data")
    library = catalogue(json.loads((directory / _FILENAME).read_bytes()))
    available = _inventory(settings, "speedtree")
    keys = set(_keys(_inventory(settings, "prefab")))
    external = _levels(keys, settings, "prefab")
    if keys != external.keys():
        raise ValueError("Could not extract every listed prefab")
    references = defaultdict(set)
    direct, embedded, linked = set(), set(), set()

    def scan(data, prefab, records):
        for pos in _table(data, 0x1c, 56):
            records.add(struct.unpack_from("<Q", data, pos)[0])
        references[prefab.key].update(key for _, _, key in prefab.links)

    levels = _keys(_inventory(settings, "level"))
    for key, data in _level_payloads(directory, settings, levels):
        direct.update(t.resource for t in _direct(data, _layer_metadata(key, data)))
        for _, _, obj in _roots(key, data):
            if isinstance(obj, str):
                references[key].add(obj)
            else:
                scan(memoryview(data)[obj.base:], obj, embedded)
    for key, data in external.items():
        scan(data, _prefab(data, key), linked)

    redirects = {(r.u64(8), r.u64(16)) for group in config._override_groups.values()
                 for r in group.array(24, 24) if r.u64(0) == id_string64("speedtree")}
    authored = direct | embedded | linked
    candidates = authored.copy()
    while extra := {target for source, target in redirects if source in candidates} - candidates:
        candidates.update(extra)
    unused = {target for source, target in redirects if source not in candidates}
    procedural = {r[0] for _, zones in library.values() for rows in zones.values() for r in rows}
    return dict(levels=len(levels), prefabs=len(external), available=len(available),
                direct=len(direct), embedded=len(embedded), linked=len(linked), authored=len(authored),
                including_redirects=len(candidates), procedural=len(procedural),
                missing_static=_keys(candidates-available), missing_procedural=_keys(procedural-available),
                missing_unused_redirects=_keys(unused-available),
                missing_prefab_references={k: sorted(refs-keys) for k, refs in references.items() if refs-keys})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("build/independent-config"))
    parser.add_argument("--settings", type=Path, default=Path("settings.json"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = coverage(args.config, json.loads(args.settings.read_text(encoding="utf-8-sig")))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps(report, indent=2, sort_keys=True))
