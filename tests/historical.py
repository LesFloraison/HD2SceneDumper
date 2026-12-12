"""Rebuild two test-only fixtures from archived run37 snapshot 15.

Only this old build and snapshot are supported. No game connection, live
callbacks, procedural placement or assets are involved. Any models later
resolved by export_scene.py come from the configured game installation.
"""
from bisect import bisect_right
from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import struct

import numpy as np


REGIONS = (Path(r"D:\CDXrepo\HD2_analysis\07_runtime\heightmap_uploads\run37_full_timeline")
           / "hd2_run37_1788108445_pid29608_timeline"
           / "snapshot_15_validated_vegetation_upload" / "regions")
OUTPUT = Path(__file__).resolve().parents[1] / ".cache"
WORLD = 0x1ECC4020080
GRIDS = (
    ("height.u16", "<u2", "e80634c935a5bb0df23390ee1de0e7566cbf4363bc02cfeebbc59229b018fd75"),
    ("material.u32", "<u4", "71f67a7a16eb863e00e029a6b539df54626d0f50553af2c31bc1f12cd2213f72"),
    ("zone.u32", "<u4", "a3139daa81589e4886f1bb259f6ebacccc44e73c05080f12433e05d29fad80e6"),
)


class Snapshot:
    def __init__(self):
        self.files = {int(f.name.split("_")[3], 16): f for f in REGIONS.glob("region_*_base_*.bin")}
        if not self.files:
            raise FileNotFoundError(REGIONS)
        self.bases = sorted(self.files)

    @lru_cache(maxsize=128)
    def stream(self, base):
        return self.files[base].open("rb")

    def read(self, address, size):
        i = bisect_right(self.bases, address) - 1
        if i >= 0:
            base = self.bases[i]
            f = self.stream(base)
            f.seek(address - base)
            data = f.read(size)
            if len(data) == size:
                return data
        raise ValueError("Unavailable region")

    def u(self, address):
        return struct.unpack("<I", self.read(address, 4))[0]

    def q(self, address):
        return struct.unpack("<Q", self.read(address, 8))[0]

    def array(self, address, expected):
        if self.u(address) != expected:
            raise ValueError("Unexpected archive size")
        return struct.unpack(f"<{expected}Q", self.read(self.q(address + 8), 8 * expected))

    def pose(self, address):
        m = struct.unpack("<16f", self.read(address, 64))
        if not all(map(math.isfinite, m)) or m[3::4] != (0, 0, 0, 1):
            raise ValueError("Invalid pose")
        return m


def levels(s):
    array = s.array(WORLD + 0x230588, 1309)
    rows = []
    for index, p in enumerate(array):
        if s.q(p + 0x18) != WORLD:
            raise ValueError("Level ownership mismatch")
        rows.append(dict(world_index=index, hash=f"0x{s.q(p + 0x358):016x}", pose=s.pose(p + 0x20)))
    level_ids = {p: i + 1 for i, p in enumerate(array)}
    # Cross-check live sublevels against independent generation records.
    # Those records may have expired by the time a live match is captured.
    arena = 0x1ECDD3F0080
    if s.u(arena + 0x11A70D8) != 1307:
        raise ValueError("Unexpected stamp count")
    for i in range(1307):
        stamp = arena + 0x758E20 + 0xE0 * i
        row = rows[level_ids[s.q(stamp + 0xA8)] - 1]
        x, y = struct.unpack("<2f", s.read(stamp, 8))
        if (row["hash"] != f"0x{s.q(stamp + 0xA0):016x}"
                or abs(x - 1024 - row["pose"][12]) > 0.00004
                or abs(y - 1024 - row["pose"][13]) > 0.00004):
            raise ValueError("Stamp transform mismatch")
    return level_ids, dict(level_count=len(array), levels=rows, captured=len(rows), skipped=0)


def scene(s, level_ids):
    objects = s.array(WORLD + 0x2305B8, 20438)
    reg = s.q(0x7FF750A90000 + 0x1A140F0)
    capacity = s.u(reg + 0x98)
    if capacity != 22084:
        raise ValueError("Unexpected registry length")
    slots = struct.unpack(f"<{capacity}Q", s.read(s.q(reg + 0x88), 8 * capacity))
    generations = s.read(s.q(reg + 0xA0), capacity)
    skipped = Counter()
    units, unplaced = [], []
    for p in objects:
        try:
            handle = s.u(p + 8)
            idx = handle & 0x3FFFFF
            if idx >= capacity or slots[idx] != p or generations[idx] != ((handle >> 22) & 255):
                skipped["invalid"] += 1
                continue
            if s.q(p + 0x18) != WORLD:
                skipped["other_world"] += 1
                continue
            resource = s.q(p + 0x30)
            kind = s.q(p)
            if kind == 0x7FF75210AF10:
                node_off = 0x58
                # UnitResource.MeshInfoListOffset, cross-checked against the
                # contiguous mesh pointer range on the archived static unit.
                info = s.u(resource + 0x64)
                meshes = s.u(resource + info) if info else 0
                if s.q(p + 0xB8) - s.q(p + 0xB0) != meshes * 8:
                    skipped["mesh_mismatch"] += 1
                    continue
            elif kind == 0x7FF75210ABA8:
                node_off = 0x70
                meshes = s.u(p + 0xC8)
            else:
                skipped["unknown_type"] += 1
                continue
            row = dict(id=handle, hash=f"0x{s.q(resource):016x}", meshes=meshes,
                       nodes=s.u(p + node_off), level=level_ids.get(s.q(p + 0x20) & ~1, 0))
            try:
                row["pose"] = s.pose(s.q(p + node_off + 0x18) if row["nodes"] else 0)
            except ValueError:
                skipped["no_pose"] += 1
                unplaced.append(dict(row, reason="invalid_pose" if row["nodes"] else "no_nodes"))
            else:
                units.append(row)
        except ValueError:
            skipped["unreadable"] += 1
    return dict(version=1, test_only=True, source="run37", build="24826606", world_count=len(objects),
                registry_count=capacity, skipped=skipped, terrain=True, camera=s.pose(WORLD + 0x230920),
                units=units, unplaced=unplaced)


def vegetation(s):
    forest = s.q(WORLD + 0x2308B8)
    if s.u(forest + 0xF0) != 1475 or s.u(forest + 0x108) != 1475:
        raise ValueError("Unexpected tree slot count")
    entries = s.read(s.q(forest + 0xF8), 1475 * 56)
    handles = struct.unpack("<1475I", s.read(s.q(forest + 0x110), 1475 * 4))
    data = bytearray()
    for i, row in enumerate(struct.iter_unpack("<Q8fIIQ", entries)):
        resource, px, py, pz, scale, x, y, z, w, slot, _, _ = row
        if not resource and i == 0 and handles[i] == 0xFFFFFFFF:
            continue
        norm = math.hypot(x, y, z, w)
        if (not resource or handles[i] == 0xFFFFFFFF or i != slot
                or not math.isclose(norm, 1, abs_tol=1e-4) or not scale > 0):
            raise ValueError("Invalid static tree")
        x, y, z, w = (v / norm for v in (x, y, z, w))
        data += struct.pack("<Q12f", s.q(resource + 0xD0), px, py, pz, scale,
                            2*(x*z+w*y), 2*(y*z-w*x), 1-2*(x*x+y*y), 0,
                            1-2*(y*y+z*z), 2*(x*y+w*z), 2*(x*z-w*y), 0)
    table = s.q(forest + 0x170)
    species = [dict(id=f"0x{s.q(p):016x}", status="not_replayed")
               for p in range(table, table + 32*s.u(forest + 0x168), 32)
               if s.u(p + 24) != 0xFFFFFFFE]
    return data, species


def save(path, data):
    path.write_text(json.dumps(data, allow_nan=False, separators=(",", ":")), encoding="utf-8")


def main():
    s = Snapshot()
    level_ids, stamps = levels(s)
    full = scene(s, level_ids)
    trees, species = vegetation(s)
    ctx = s.q(0x7FF9B9E3AAC0 + 0x820)
    palette = [s.u(s.q(ctx) + i*4) for i in range(s.u(ctx + 8))]
    grids = {}
    local_water = s.read(0x1edce730080, 1024**2 * 2)
    if sha256(local_water).hexdigest() != "d5264775ccb506157018046448db0d7f7ed7a2b2dfbe5ffdbbf8ac7c41da7d70":
        raise ValueError("Unexpected archived water grid")
    for i, (name, dtype, digest) in enumerate(GRIDS):
        desc = s.q(ctx + 0x10 + 8*i)
        if (s.u(desc), s.u(desc+4)) != (4096, 4096):
            raise ValueError(name)
        raw = s.read(s.q(desc + 16), 4096**2 * np.dtype(dtype).itemsize)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Unexpected grid digest " + name)
        grids[name] = np.frombuffer(raw, dtype=dtype).reshape(4096, 4096)
    counts = Counter(u["hash"] for u in full["units"] if u["meshes"])
    if (sum(counts.values()) != 17672 or len(counts) != 612 or len(full["units"]) != 17822
            or full["skipped"] != {"no_pose": 2616} or any(u["meshes"] for u in full["unplaced"])
            or len(trees) != 1474 * 56 or len(species) != 23):
        raise ValueError("Incomplete archived scene")
    selected = dict(counts.most_common(6))
    for stride, directory in [(15, "historical-small"), (1, "historical")]:
        folder = OUTPUT / directory
        folder.mkdir(parents=True, exist_ok=True)
        fixture = full.copy()
        if stride != 1:
            fixture["units"] = [u for u in full["units"] if not u["meshes"] or u["hash"] in selected]
            fixture["skipped"] = dict(full["skipped"], subset=len(full["units"]) - len(fixture["units"]))
        for name, grid in grids.items():
            # Both 0 and 4095 are included so the world bounds are preserved.
            grid[::stride, ::stride].tofile(folder / name)
        size = 4095 // stride + 1
        count = len(trees) // 56
        terrain = dict(width=size, height=size, material_width=size, material_height=size,
                       row_zero="+Y", extent_m=2048, height_scale_m=1000, height_offset_m=-500,
                       zone_width=size, zone_height=size, sample_stride=stride, zone_palette=palette,
                       radius_squared=struct.unpack("<f", s.read(ctx + 12, 4))[0],
                       scatter_count=count, static_tree_count=count, procedural_count=0,
                       scatter_complete=False, species=species, species_count=len(species))
        (folder / "scatter.bin").write_bytes(trees)
        (folder / "water_height.u16").write_bytes(local_water)
        save(folder / "water.json", dict(version=1, source="run37", surface_status="ok",
             surface_height_file="water_height.u16", surface_width=1024, surface_height=1024,
             surface_extent_m=2048, surface_row_zero="+Y", surface_scale_m=1000, surface_offset_m=-500))
        save(folder / "terrain.json", terrain)
        save(folder / "stamps.json", stamps)
        save(folder / "scene.json", fixture)
        print(folder, size, len(fixture["units"]), fixture["skipped"], count, len(species),
              len({u["hash"] for u in fixture["units"] if u["meshes"]}))


if __name__ == "__main__":
    main()
