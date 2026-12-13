"""Expand authored Default-layer SpeedTree alternatives for Durgen stamps.

Only a preceding stamp list and the original level/prefab resources are read.
Use generation_entities.prefab_scene for seeded decisions and terrain attachment.
These branch sets serve only to check coverage of the authored alternatives.
"""
from dataclasses import dataclass
import itertools
import struct

import numpy as np

from decal_bindings import _hash, _levels, _local, _pose, _prefab, _roots, _u32
from stingray_hash import id_string64


DEFAULT = id_string64("Default") >> 32


@dataclass(frozen=True)
class Tree:
    resource: int
    source_offset: int
    xyz: tuple
    scale: float
    # When a whole prefab tilts, its pivot, not each child's XY, is fixed.
    pivot_xy: tuple = ()
    local_offset_in_tree_axes: tuple = ()

    def transformed(self, pose):
        xyz = (np.array([*self.xyz, 1.]) @ pose)[:3]
        pivot = ()
        if self.pivot_xy:
            pivot = tuple((np.array([*self.pivot_xy, 0., 1.]) @ pose)[:2])
        return Tree(self.resource, self.source_offset, tuple(xyz), self.scale, pivot, self.local_offset_in_tree_axes)


@dataclass(frozen=True)
class Branch:
    probability: float
    trees: tuple


@dataclass(frozen=True)
class Placement:
    stamp: int
    root: int
    branches: tuple


def _direct(data, active_layers=(DEFAULT,)):
    """Each resource has layer (name, first, count) runs and a shared record table."""
    start, end = struct.unpack_from("<II", data, 0xbc)
    if not 0x100 <= start <= end-4 or end > len(data):
        raise ValueError("Invalid level SpeedTree bounds")
    off = start+4
    for _ in range(_u32(data, start)):
        if off+16 > end:
            raise ValueError("Truncated SpeedTree run")
        resource, layers = struct.unpack_from("<QI", data, off)
        groups = off+12
        off = groups+12*layers+4
        if not layers or off > end:
            raise ValueError("Invalid SpeedTree layer table")
        count = _u32(data, off-4)
        if off+48*count > end:
            raise ValueError("Truncated SpeedTree instances")
        cursor = 0
        for j in range(layers):
            layer, first, size = struct.unpack_from("<3I", data, groups+12*j)
            if first != cursor or first+size > count:
                raise ValueError("Invalid SpeedTree layer range")
            cursor += size
            if layer in active_layers:
                for pos in range(off+48*first, off+48*cursor, 48):
                    x, y, z, scale = struct.unpack_from("<4f", data, pos)
                    yield Tree(resource, pos, (x, y, z), scale)
        if cursor != count:
            raise ValueError("Incomplete SpeedTree layer ranges")
        off += 48*count
    if off != end:
        raise ValueError("Unexpected trailing data in SpeedTree runs")


def _default_roots(key, data):
    roots = _roots(key, data)
    n = _u32(data, 0x6c)
    # Direct level trees spawn first, then embedded prefabs, then references.
    for field, group in ((0x98, roots[n:]), (0x94, roots[:n])):
        table = _u32(data, field)
        count = _u32(data, table)
        if table < 0x100 or table+4+12*count > len(data):
            raise ValueError("Truncated layer table")
        for i in range(count):
            layer, start, end = struct.unpack_from("<III", data, table+4+12*i)
            if not start <= end <= len(group):
                raise ValueError("Invalid layer range")
            if layer == DEFAULT:
                yield from group[start:end]


def load_assets(stamps, cfg, level_dir=None):
    """Read embedded and referenced prefabs without relying on active instances."""
    keys = {_hash(stamp["hash"]) for stamp in stamps}
    levels = {}
    if level_dir is not None:
        levels = {key: (level_dir / key[2:]).read_bytes() for key in keys if (level_dir / key[2:]).is_file()}
    levels.update(_levels(keys-levels.keys(), cfg))
    if levels.keys() != keys:
        raise ValueError("Missing level payloads")
    wanted = set()
    for key, data in levels.items():
        for _, _, prefab in _default_roots(key, data):
            if isinstance(prefab, str):
                wanted.add(prefab)
            else:
                wanted.update(child for _, _, child in prefab.links)
    external = {}
    while wanted:
        loaded = _levels(wanted, cfg, "prefab")
        if loaded.keys() != wanted:
            raise ValueError("Missing prefab payloads")
        external.update(loaded)
        wanted = {child for key, data in loaded.items() for _, _, child in _prefab(data, key).links}
        wanted.difference_update(external)
    return levels, external


def _table(data, field, stride):
    pos = _u32(data, field)
    if not pos:
        return ()
    count = _u32(data, pos)
    if pos < 56 or _u32(data, pos+4) != 8 or pos+8+stride*count > len(data):
        raise ValueError("Malformed prefab array")
    return range(pos+8, pos+8+stride*count, stride)


def _product(parts):
    """Expand only distinct tree outcomes. Non-tree branches coalesce."""
    outcomes = {(): 1.}
    for part in parts:
        combined = {}
        for (prefix, mass), branch in itertools.product(outcomes.items(), part):
            trees = prefix+branch.trees
            combined[trees] = combined.get(trees, 0.) + mass*branch.probability
        outcomes = combined
    return tuple(Branch(mass, trees) for trees, mass in outcomes.items())


def _options(data, prefab, parent, external, pivot=False, trail=()):
    if isinstance(prefab, str):
        if prefab in trail:
            raise ValueError("Cyclic prefab link")
        trail += (prefab,)
        data = external[prefab]
        prefab = _prefab(data, prefab)
    base = prefab.base
    if base:
        data = memoryview(data)[base:]
    trees = []
    for pos in _table(data, 0x1c, 56):
        resource, x, y, z, scale, *q = struct.unpack_from("<Q8f", data, pos)
        local = _local((x, y, z, *q, 1., 1., 1.))
        offset = tuple(local[3, :3] @ np.linalg.inv(local[:3, :3])) if pivot else ()
        trees.append(Tree(resource, base+pos, tuple((local @ parent)[3, :3]), scale,
                          tuple(parent[3, :2]) if pivot else (), offset))
    links = [_options(data, child, pose @ parent, external, trail=trail)
             for _, pose, child in prefab.links]
    if not trees and not any(b.trees for options in links for b in options):
        return (Branch(1., ()),)
    weights = _table(data, 0x24, 12)
    groups = _table(data, 0x28, 60)

    def expand(index, choose, ancestry=()):
        if index in ancestry or index >= len(groups):
            raise ValueError("Invalid prefab choice graph")
        path = ancestry+(index,)
        row = struct.unpack_from("<14If", data, groups[index])
        ref, nref, tree, ntree, _, _, inner, ninner, at, count, total = row[4:]
        if ref+nref > len(links) or tree+ntree > len(trees) or inner+ninner > len(groups):
            raise ValueError("Invalid group range")
        if not choose:
            parts = [(Branch(1., tuple(trees[tree:tree+ntree])),), *links[ref:ref+nref]]
            parts.extend(expand(i, True, path) for i in range(inner, inner+ninner))
            return _product(parts)
        if at+count > len(weights) or total <= 0:
            raise ValueError("Invalid group weight range")
        outcomes = {}
        for i in range(at, at+count):
            weight, target, kind = struct.unpack_from("<fII", data, weights[i])
            if kind == 4:
                part = expand(target, False, path)
            elif kind in (0, 1):
                part = (Branch(1., ()),)  # Unit or mesh
            else:
                raise ValueError(f"Unsupported choice kind {kind}")
            for b in part:
                outcomes[b.trees] = outcomes.get(b.trees, 0.) + b.probability*weight/total
        if not np.isclose(sum(outcomes.values()), 1.):
            raise ValueError("Inconsistent prefab weights")
        return tuple(Branch(mass, trees) for trees, mass in outcomes.items())

    return expand(0, len(groups) > 1)


def expand(stamps, levels, external):
    """Yield ordered, per-root alternatives in world coordinates before terrain alignment."""
    local = {}
    for index, stamp in enumerate(stamps):
        key, pose = _hash(stamp["hash"]), _pose(stamp["pose"])
        if key not in local:
            data = levels[key]
            roots = list(_default_roots(key, data))
            options = []
            direct = tuple(_direct(data))
            if direct:
                options.append((0, (Branch(1., direct),)))
            for pos, parent, obj in roots:
                pivot = not isinstance(obj, str) and _u32(data, pos+60) == 1
                choices = _options(data, obj, parent, external, pivot=pivot)
                if any(branch.trees for branch in choices):
                    options.append((pos, choices))
            local[key] = options
        for pos, options in local[key]:
            yield Placement(index, pos, tuple(Branch(b.probability, tuple(t.transformed(pose) for t in b.trees))
                                               for b in options))
