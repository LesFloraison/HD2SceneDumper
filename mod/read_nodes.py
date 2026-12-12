"""Load the optional HellForge node and runtime mesh tables from a capture.

Run python mod/read_nodes.py captures/<id> to check the tables in isolation.
World matrices have translation in the last row, in original game coordinates.
Mesh indices are runtime ordinals. A successful graph association does not
establish a mapping to disk mesh ordinals or prove that the GPU drew a mesh.
"""

import argparse
from copy import deepcopy
import json
from pathlib import Path

import numpy as np


NODE = np.dtype([("unit", "<u4"), ("index", "<u4"), ("parent", "<i4"), ("flags", "<u4"),
                 ("world", "<f4", (4, 4)), ("local", "<f4", (15,))])
MESH = np.dtype([("unit", "<u4"), ("index", "<u4"), ("node", "<i4"), ("flags", "<u4"),
                 ("name_key", "<u4"), ("visibility_raw", "<u4")])
WORLD, LOCAL, PARENT = 1, 2, 4
BOUND, NAME_READ, MASK_READ = 1, 2, 4


def _load(path):
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def _table(directory, info, key, dtype, fmt, flags):
    desc = info[key]
    count = desc["count"]
    path = directory / (key + ".bin")
    if (desc["file"] != path.name or desc["format"] != fmt or desc["stride"] != dtype.itemsize
            or desc["fields"] != list(dtype.names) or desc["flags"] != flags
            or type(count) is not int or count < 0 or count > (1 << 22)
            or path.stat().st_size != count * dtype.itemsize):
        raise ValueError(f"Invalid {key} table description or file size")
    rows = np.fromfile(path, dtype=dtype, count=count)
    rows.flags.writeable = False
    if len(rows) != count or np.any(rows["flags"] > 7):
        raise ValueError(f"Invalid or truncated {key} records")
    # A native capture writes one contiguous group of indices 0..N-1 per unit.
    groups = {}
    if count:
        ids = rows["unit"]
        starts = np.r_[0, np.flatnonzero(ids[1:] != ids[:-1]) + 1]
        ends = np.r_[starts[1:], count]
        if np.any(rows["index"] != np.arange(count) - np.repeat(starts, ends - starts)):
            raise ValueError(f"Invalid {key} indices")
        groups = {int(ids[i]): slice(int(i), int(j)) for i, j in zip(starts, ends)}
        if len(groups) != len(starts):
            raise ValueError(f"Duplicate {key} unit group")
    return rows, groups


def _has(rows, flag):
    return (rows["flags"] & flag) != 0


def _count(rows, flag):
    return int(np.count_nonzero(_has(rows, flag)))


def _check_counts(description, summary, fields):
    if any(description[key] != summary[key] for key in fields):
        raise ValueError("Node or mesh counters disagree with the binary data")


class NodeData:
    """Captured node and mesh rows. Missing units return an empty typed slice."""

    def __init__(self, directory, scene, meta):
        if (meta["version"] != 1 or meta["build"] != scene["build"]
                or meta["source"] != "scene.json.units"):
            raise ValueError("Incompatible node capture")
        self.metadata = meta
        self.nodes, self._nodes = _table(directory, meta, "nodes", NODE, "<IIiI16f15f",
                                         dict(world=WORLD, local=LOCAL, parent=PARENT))
        self.meshes, self._meshes = _table(directory, meta, "meshes", MESH, "<IIiIII",
                                           dict(node_valid=BOUND, name_read=NAME_READ, mask_read=MASK_READ))
        self._summary = self._validate(scene)

    def unit_nodes(self, unit_id):
        return self.nodes[self._nodes.get(unit_id, slice(0, 0))]

    def unit_meshes(self, unit_id):
        return self.meshes[self._meshes.get(unit_id, slice(0, 0))]

    def summary(self):
        """Return JSON-safe coverage counts, independent of the metadata counters."""
        return deepcopy(self._summary)

    def _validate(self, scene):
        n, m, meta = self.nodes, self.meshes, self.metadata
        units = {u["id"]: u for u in scene["units"]}
        skipped = len(units) - len(self._nodes)
        if (len(units) != len(scene["units"]) or skipped != meta["skipped_units"]
                or not self._nodes.keys() <= units.keys() or not self._meshes.keys() <= self._nodes.keys()):
            raise ValueError("Node capture unit IDs disagree with scene.json")
        if not np.isfinite(n["world"]).all() or not np.isfinite(n["local"]).all():
            raise ValueError("Nonfinite node transform")
        if (np.any(m["visibility_raw"] > 255) or np.any((m["flags"] != 0) & ~_has(m, BOUND))
                or np.any(~_has(m, BOUND) & (m["node"] != -1))):
            raise ValueError("Invalid mesh binding or mask")
        roots = []
        for uid, ns in self._nodes.items():
            u = units[uid]
            ms = self._meshes.get(uid, slice(0, 0))
            if (ns.stop - ns.start, ms.stop - ms.start) != (u["nodes"], u["meshes"]):
                raise ValueError(f"Node or mesh count disagrees with unit {uid}")
            roots.append(ns.start)
        # Bounds are per unit. A global upper bound would allow an index to
        # silently point into another unit's transforms.
        limits = np.repeat([units[uid]["nodes"] for uid in self._nodes],
                           [s.stop - s.start for s in self._nodes.values()])
        p = n["parent"].astype(np.int64)
        if np.any((p < -1) | (p >= limits) | (p == n["index"]) | (~_has(n, PARENT) & (p != -1))):
            raise ValueError("Invalid parent index")
        if len(m):
            indices = m["node"].astype(np.int64)
            lengths = [s.stop - s.start for s in self._meshes.values()]
            ends = np.repeat([units[uid]["nodes"] for uid in self._meshes], lengths)
            starts = np.repeat([self._nodes[uid].start for uid in self._meshes], lengths)
            linked = _has(m, BOUND)
            if (np.any(linked & ((indices < 0) | (indices >= ends)))
                    or not _has(n, WORLD)[(starts + indices)[linked]].all()):
                raise ValueError("Mesh references an invalid node pose")
        root_poses = np.asarray([units[uid]["pose"] for uid in self._nodes], dtype="<f4").reshape(-1, 4, 4)
        valid = _has(n, WORLD)[roots]
        matches = int(np.count_nonzero(valid & (root_poses == n["world"][roots]).all(axis=(1, 2))))
        valid_roots = int(np.count_nonzero(valid))
        nodes = dict(expected=sum(u["nodes"] for u in units.values()), count=len(n),
                     world_valid=_count(n, WORLD), local_valid=_count(n, LOCAL), parent_valid=_count(n, PARENT))
        nodes["nonroot_world_valid"] = nodes["world_valid"] - valid_roots
        hist = np.bincount(m["visibility_raw"][_has(m, MASK_READ)].astype(int))
        meshes = dict(expected=sum(u["meshes"] for u in units.values()), count=len(m),
                      node_valid=_count(m, BOUND), name_read=_count(m, NAME_READ), mask_read=_count(m, MASK_READ),
                      raw_mask_histogram={f"0x{i:02x}": int(v) for i, v in enumerate(hist) if v},
                      visibility_semantics_verified=False)
        _check_counts(meta["nodes"], nodes, ("world_valid", "local_valid", "parent_valid"))
        _check_counts(meta["meshes"], meshes, ("node_valid", "mask_read"))
        return dict(version=1, source=meta["source"], units_expected=len(units), units_captured=len(roots),
                    skipped_units=skipped, root_matches=matches, root_mismatches=valid_roots - matches,
                    root_invalid=len(roots) - valid_roots, nodes=nodes, meshes=meshes,
                    cameras=self._camera_summary(scene))

    def _camera_summary(self, scene):
        meta = self.metadata
        declared = validated = matches = 0
        seen = set()
        for group in meta["camera_units"]:
            uid, count = group["unit"], group["count"]
            if uid not in self._nodes or uid in seen or count < 1:
                raise ValueError("Invalid camera unit")
            seen.add(uid)
            declared += count
            rows = self.unit_nodes(uid)
            indices = set()
            for c in group["cameras"]:
                index, node = c["index"], c["node"]
                pose = np.asarray(c["pose"], dtype="<f4")
                if (index in indices or not 0 <= index < count or not 0 <= node < len(rows)
                        or not rows["flags"][node] & WORLD or not np.array_equal(pose, rows["world"][node].ravel())
                        or not np.isfinite([c["near"], c["far"], c["vertical_fov"]]).all()):
                    raise ValueError("Invalid camera binding or projection")
                indices.add(index)
                validated += 1
                if scene.get("camera") is not None and np.array_equal(pose, np.asarray(scene["camera"], dtype="<f4")):
                    matches += 1
        if validated != meta["validated_camera_count"]:
            raise ValueError("Camera count disagrees with metadata")
        return dict(getter_available=bool(meta["camera_getter_available"]), declared=declared,
                    validated=validated, matches_last_render=matches, active_camera_verified=False)


def read_nodes(directory, scene=None):
    """Return None for legacy captures. Reject damaged or foreign tables."""
    directory = Path(directory)
    if scene is None:
        scene = _load(directory / "scene.json")
    if "nodes_file" not in scene:
        return None
    if scene["nodes_file"] != "nodes.json":
        raise ValueError("Unexpected nodes_file")
    try:
        return NodeData(directory, scene, _load(directory / "nodes.json"))
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError(f"Invalid node capture field: {exc}") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    data = read_nodes(parser.parse_args().directory)
    print(json.dumps(data.summary() if data is not None else None, indent=2))
