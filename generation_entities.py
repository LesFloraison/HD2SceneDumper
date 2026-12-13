"""Static level unit expansion for HD2 build 25480438.

All transforms are assembled from the authored level, generated stamp and
op94 height field. Unit IDs identify source records, not a live registry.
"""
from dataclasses import dataclass
from itertools import chain
import logging
from pathlib import Path
import struct

import numpy as np

from decal_bindings import _entries, _hash, _id, _levels, _pose, _prefab, _roots, _u32
from generation_alignment import place as _place, tree_axes
from generation_exploration import remaining_tags
from generation_height import TerrainFilter, _extract
from generation_passes import pass_seed
from generation_scatter import RECORD
from generation_scatter_static import _direct, _table
from generation_stamps import bounds, ordered_stamps
from generation_transforms import compose, local_pose
from mission_objectives import _advance, _fraction, _f32
from stingray_hash import id_string64


_RACE = {id_string64(tag) >> 32: i for i, tag in enumerate(("bugs", "cyborg", "illuminate"), 2)}
_TERRAIN = id_string64("terrain") >> 32
_EXPLORATION = 0x58af4304
# +F45EE7..+F46017. The two arrays encode inclusive difficulty limits.
_LOW = (0xd94dcae6, 0xc92b3052, 0xf362e9ab, 0xfd613d41, 0xf5fa013c,
        0x100c123c, 0x01caa2b5, 0xfd843ae4, 0x3479cbe4, 0x534c9f1c)
_HIGH = (0x95e01e74, 0xe2e51de7, 0x2946657a, 0x990163b1, 0x7ac89882,
         0x7dfc81fc, 0x07766715, 0xb06e1a5e, 0xe5f8a014, 0x8c0268e9)


def _planet_overrides(config, fields):
    if config is None:
        return dict(unit={}, prefab={}, speedtree={})
    return config.resource_overrides(fields)


@dataclass(frozen=True)
class Layer:
    name: int
    first: int
    last: int
    flags: int
    tags: tuple

    def active(self, fields, exploration, environment=None):
        # +F45A10. The terrain and special outpost layers are not direct
        # ordinary level spawns. Empty tags are allowed for named layers too.
        if self.flags & 0xc0000000:
            return False
        for tag in self.tags:
            if tag in (_TERRAIN, 0x05cf546d):
                return False
            if environment is not None and tag in environment.environments:
                if tag != environment.selected:
                    return False
            elif tag == 0x2260c1ee:
                return False
            if tag in _RACE and _RACE[tag] != fields["race"]:
                return False
            if tag in _LOW and fields["difficulty"] < 1 + _LOW.index(tag):
                return False
            if tag in _HIGH and fields["difficulty"] > 1 + _HIGH.index(tag):
                return False
        return _EXPLORATION not in self.tags or bool(exploration and exploration in self.tags)


def _layer_metadata(key, data):
    if len(data) < 256 or _u32(data, 0) != 0x014a1a7f or _id(data, 0xf0) != key:
        raise ValueError(f"Wrong level header or ID for {key}")
    info = _u32(data, 0xb8)
    n = _u32(data, info)
    if info+4+144*n != _u32(data, 0xcc) or info+4+144*n > len(data):
        raise ValueError("Invalid layer metadata")
    table = info+4
    result = {}
    for i in range(n):
        offset = table+4*i
        name = _u32(data, offset)
        first = _u32(data, offset+8*n)
        last = first+_u32(data, offset+4*n)
        tags = struct.unpack_from("<32I", data, table+16*n+128*i)
        result[name] = Layer(name, first, last, _u32(data, offset+12*n), tuple(t for t in tags if t))
    if len(result) != n:
        raise ValueError("Duplicate level layer")
    return result


def layers(key, data, section=0x84, *, metadata=None):
    """Read unit (84), referenced (94) or embedded (98) layer ranges."""
    if metadata is None:
        metadata = _layer_metadata(key, data)
    count, ranges, info = (_u32(data, a) for a in ({0x84: 4, 0x94: 0x6c, 0x98: 0x74}[section],
                                                   section, 0xb8))
    if not 256+96*_u32(data, 4) <= ranges < info < len(data):
        raise ValueError("Invalid level layer table")
    size = _u32(data, ranges)
    if ranges+4+12*size > info:
        raise ValueError("Invalid layer index")
    for j in range(size):
        name, first, last = struct.unpack_from("<3I", data, ranges+4+12*j)
        if not (first <= last <= count):
            raise ValueError("Invalid layer unit range")
        if not name and first == last:
            continue
        if name not in metadata:
            raise ValueError("Unknown level layer")
        layer = metadata[name]
        if section == 0x84 and (layer.first, layer.last) != (first, last):
            raise ValueError("Conflicting layer unit range")
        yield Layer(name, first, last, layer.flags, layer.tags)


def _geometry_tables(data):
    if len(data) < 116 or _u32(data, 0x2c) != 10800438:
        raise ValueError("Unsupported unit payload")
    joints, table = _u32(data, 0x34), _u32(data, 0x64)
    if not 116 <= joints <= len(data)-16 or (table and not 116 <= table <= len(data)-4):
        raise ValueError("Invalid unit geometry bounds")
    # Joint-only units have a null MeshInfoList pointer. Keep the unit and
    # its nodes in the scene, including its place in the culling RNG stream.
    n = _u32(data, joints)
    m = _u32(data, table) if table else 0
    if joints+16+136*n > len(data) or table+4+8*m > len(data):
        raise ValueError("Invalid unit geometry bounds")
    return joints, table, n, m


def _models(keys, cfg, *, allow_missing=False):
    result = {}
    for key, streams in _extract(keys, "unit", cfg, allow_missing_units=allow_missing).items():
        data = streams[".main"]
        _, _, n, m = _geometry_tables(data)
        # This resource category carries mesh metadata but contributes no
        # active render meshes in the current engine build.
        category, = struct.unpack_from("<Q", data, 0x10)
        result[key] = n, 0 if category == 0xfce38c71ca9c2166 else m
    for key in keys - result.keys():
        logging.warning("Missing unit 0x%016x. Retaining only its authored identity and pose", key)
    return result


def _level_data(stamps, cfg, level_dir):
    keys = {_hash(s["hash"]) for s in stamps}
    payloads = {}
    if level_dir is not None:
        for key in keys:
            path = Path(level_dir)/key[2:]
            if path.is_file():
                payloads[key] = path.read_bytes()
    payloads.update(_levels(keys-payloads.keys(), cfg))
    if payloads.keys() != keys:
        raise ValueError("Missing static level resources: " + ", ".join(sorted(keys-payloads.keys())))
    return payloads


def _exploration_layers(row, stamps, metadata, queue, inset):
    """Gather one extra layer per selected stamp in op 162 spawn order."""
    params = row["parameters"]
    center = np.float32(params["world"]*.5)
    radius = center*np.float32(params.get("boundary_fraction", params["mission_fraction"])) - np.float32(inset)
    tags = [loc.get("exploration_tag", 0) for loc in row["locations"] if int(loc["stamp_id"], 16)]
    candidates, taken = [], []
    origins = ordered_stamps(row)
    for i, origin in enumerate(origins):
        # +F97490..+F9750E requires all four corners strictly inside.
        a, b, c, d = map(np.float32, origin["bounds"])
        dx, dy = max(abs(a-center), abs(c-center)), max(abs(b-center), abs(d-center))
        if dx*dx + dy*dy >= radius*radius:
            continue
        point = np.float32(origin["x"]), np.float32(origin["y"])
        options = metadata[_hash(stamps[i]["hash"])]
        if i < len(tags) and tags[i]:
            if options:
                taken.append(point)
        else:
            candidates.extend((i, name, tag, point) for name, tag in options)
    # +F977D0..+F979EB maximizes the distance to the nearest occupied
    # exploration stamp. Strict comparison preserves the first tie, excludes
    # coincident stamps and prevents selecting a second layer on one stamp.
    extra = {}
    for target in queue:
        best = 0
        for i, name, tag, (x, y) in candidates:
            if target != tag or i in extra:
                continue
            dist = min(((x-u)**2 + (y-v)**2 for u, v in taken), default=np.inf)
            if dist > best:
                best, index, layer, point = dist, i, name, (x, y)
        if best > 0:
            extra[index] = layer
            taken.append(point)
    return extra


def scene_layers(config, fields, row, stamps, cfg, level_dir):
    """Load each unique level once and gather additional exploration layers."""
    # The optional tag array indexes only the nonempty location prefix.
    # Road props, city blocks and walls can receive an extra layer later.
    locations = [sid for loc in row["locations"] if (sid := int(loc["stamp_id"], 16))]
    if locations != [int(s["stamp_id"], 16) for s in row["location_stamps"]]:
        raise ValueError("Location stamps do not match the ordered location tags")
    payloads = _level_data(stamps, cfg, level_dir)
    settings, = config.records("generation_settings")
    queue = list(remaining_tags(settings, fields, row["seed"], row["locations"]))
    if not queue:
        return payloads, {}
    tags = {item.u32(0) for item in settings.array(0x70, 20)}
    options = {key: [(layer.name, tag) for layer in _layer_metadata(key, data).values()
                     if _EXPLORATION in layer.tags for tag in layer.tags if tag in tags]
               for key, data in payloads.items()}
    return payloads, _exploration_layers(row, stamps, options, queue, settings.f32(0x30))


def _damage_states(data):
    # +FDF4FC. Two parallel arrays of authored unit indices and states.
    start, end = _u32(data, 0xc4), _u32(data, 0xc8)
    if not start and not end:
        return {}
    if start < 256 or start+4 > end or end > len(data):
        raise ValueError("Invalid level destruction table")
    n = _u32(data, start)
    if start+4+8*n != end:
        raise ValueError("Invalid level destruction table")
    count = _u32(data, 4)
    states = {}
    for i in range(n):
        source = _u32(data, start+4+4*i)
        state = _u32(data, start+4+4*(n+i))
        if source >= count or source in states or state > 3:
            raise ValueError("Invalid level destruction state")
        states[source] = state
    return states


def _rows(stamps, cfg, level_dir, fields, locations, overrides, environment, *, payloads=None, extra_layers=None):
    if payloads is None:
        payloads = _level_data(stamps, cfg, level_dir)
    groups = {key: list(layers(key, data)) for key, data in payloads.items()}
    damage = {key: _damage_states(data) for key, data in payloads.items()}
    tags = [loc.get("exploration_tag", 0) for loc in locations if int(loc["stamp_id"], 16)]
    for i, stamp in enumerate(stamps):
        key = _hash(stamp["hash"])
        world = _pose(stamp["pose"])
        data = payloads[key]
        tag = tags[i] if i < len(tags) else 0
        active = [(layer, stamp.get("city_height")) for layer in groups[key] if layer.active(fields, tag, environment)]
        if extra_layers and i in extra_layers:
            # +F97AF7..+F97B3B. Op 162 binds the global height map again.
            active.extend((layer, None) for layer in groups[key] if layer.name == extra_layers[i])
        for layer, target in active:
            for j in range(layer.first, layer.last):
                pos = 256+96*j
                record, resource = struct.unpack_from("<Q8xQ", data, pos)
                resource = overrides.get(resource, resource)
                local = local_pose(struct.unpack_from("<10f", data, pos+32))
                align, *normal = struct.unpack_from("<I3f", data, pos+80)
                if align not in (0, 1) or not np.isfinite(normal).all():
                    raise ValueError("Unsupported level alignment data")
                yield (i, j, record ^ int(key, 16), resource, compose(local, world), align, normal,
                       damage[key].get(j, 0), target)


def level_units(stamps, cfg, level_dir=None, height=None, *, fields=None, locations=(), first_id=1,
                config=None, payloads=None, extra_layers=None):
    """Yield authored units before op109 culling, mesh visibility and physics.

    Pass the accepted attempt's locations for exploration layer selection.
    Without a height field, Z is the authored, unadjusted local elevation.
    The default gate settings refer to the ordinary Durgen example.
    """
    if fields is None:
        fields = {"difficulty": 8, "race": 3}
    overrides = _planet_overrides(config, fields)
    environment = TerrainFilter.from_config(config, fields) if config is not None else None
    rows = list(_rows(stamps, cfg, level_dir, fields, locations, overrides["unit"], environment,
                      payloads=payloads, extra_layers=extra_layers))
    if not rows:
        return
    metadata = _models({r[3] for r in rows}, cfg, allow_missing=config is not None)
    poses = np.stack([r[4] for r in rows])
    if height is not None:
        # The final vista level uses absolute Z for direct units too. The
        # decorative ring can be several km outside the op94 height raster.
        count = len(rows)
        if config is not None:
            vista = config.selection(fields)[0].u64(0x18)
            if vista and int(stamps[-1]["hash"], 16) == vista:
                while count and rows[count-1][0] == len(stamps)-1:
                    count -= 1
        if count:
            _place(poses[:count], np.array([r[5] for r in rows[:count]], bool),
                   np.array([r[6] for r in rows[:count]]), height, targets=(r[8] for r in rows[:count]))
    destruction = None
    for k, (i, j, source, resource, _, _, _, damage, _) in enumerate(rows):
        nodes, meshes = metadata.get(resource, (0, 0))
        unit = dict(id=first_id+k, hash=f"0x{resource:016x}", unit_id=f"0x{source:016x}",
                    meshes=meshes, terrains=0, nodes=nodes, level=i+1,
                    pose=poses[k].astype(np.float32).ravel().tolist(), source_index=j)
        if resource not in metadata:
            unit["missing_model"] = True
        elif damage:
            from generation_visibility import destruction_settings, damage_visibility
            if destruction is None:
                if level_dir is None:
                    raise ValueError("Authored damage requires the level directory and destruction settings")
                destruction = destruction_settings(Path(level_dir).parent / "visibility")
            unit.update(damage_state=damage, damage_visibility=damage_visibility(destruction[resource], damage))
        yield unit


class _Choices:
    """Engine prefab stream. The accepted attempt seed is used directly."""

    def __init__(self, seed):
        if type(seed) is not int or not 0 <= seed < 1 << 32:
            raise ValueError("Expected a uint32 level seed")
        self.state = seed
        self.draws = 0

    def select(self, data):
        """Emit (kind, source index) for one prefab, in expansion order.

        Each 60-byte group has six [first, count] pairs in the order units,
        meshes, references, trees, subgroups and choices. The last 12 bytes
        select a run of weighted entries and supply its total weight.
        """
        weights = _table(data, 0x24, 12)
        groups = _table(data, 0x28, 60)

        def visit(index, random, trail=()):
            if index in trail or index >= len(groups):
                raise ValueError("Invalid prefab group graph")
            trail += (index,)
            row = struct.unpack_from("<14If", data, groups[index])
            if random:
                # An empty random group still consumes one draw.
                self.draws += 1
                self.state = _advance(self.state)
                start, count, total = row[12:]
                if start+count > len(weights) or total < 0 or not np.isfinite(total):
                    raise ValueError("Invalid prefab weight range")
                if not count:
                    return
                threshold = _f32(_fraction(self.state)*total)
                acc = 0.
                for off in weights[start:start+count]:
                    weight, target, kind = struct.unpack_from("<fII", data, off)
                    if not np.isfinite(weight) or weight < 0 or kind > 5:
                        raise ValueError("Invalid prefab choice")
                    acc = _f32(acc+weight)
                    if acc >= threshold:
                        if kind in (4, 5):
                            yield from visit(target, kind == 5, trail)
                        else:
                            yield kind, target
                        return
                raise ValueError("Incomplete prefab weight table")
            for j, kind in ((0, 0), (2, 1), (6, 2), (4, 3), (8, 4), (10, 5)):
                start, count = row[j:j+2]
                if count > len(data):
                    raise ValueError("Invalid prefab group length")
                for target in range(start, start+count):
                    if kind in (4, 5):
                        yield from visit(target, kind == 5, trail)
                    else:
                        yield kind, target

        yield from visit(0, bool(_u32(data, 4)))


def _vista(data, stream, cfg, prefab_overrides=None):
    """The vista's roots and linked prefabs consume the very first draws."""
    roots = _roots(_id(data, 0xf0), data)
    external = _external([roots], cfg, prefab_overrides)
    for root, (at, _, obj) in enumerate(roots):
        if isinstance(obj, str):
            prefab, obj = external[obj]
            offset = at+16
        else:
            prefab = memoryview(data)[obj.base:]
            offset = at+8
        parent = local_pose(struct.unpack_from("<10f", data, offset))
        units, trees = [], []
        _expand(stream, prefab, obj, external, parent, None, units, trees)
        if trees:
            raise ValueError("Unexpected trees in the vista")
        for unit in units:
            yield dict(hash=f"0x{unit.resource:016x}", root_index=root, source_index=unit.index,
                       pose=unit.pose.ravel().tolist())


def vista_units(data: bytes, seed: int, cfg=None):
    """Resolve the authored vista .level using the successful retry seed."""
    yield from _vista(data, _Choices(seed), cfg)


def vista_poses(data, seed, cfg, config, fields):
    """Read the vista prefab and direct units with the same redirects as scene placement."""
    overrides = _planet_overrides(config, fields)
    for unit in _vista(data, _Choices(seed), cfg, overrides["prefab"]):
        key = int(unit["hash"], 16)
        yield overrides["unit"].get(key, key), _pose(unit["pose"])
    key = _id(data, 0xf0)
    stamp = dict(hash=key, pose=np.eye(4).ravel().tolist())
    environment = TerrainFilter.from_config(config, fields)
    for row in _rows([stamp], cfg, None, fields, (), overrides["unit"], environment, payloads={key: data}):
        yield row[3], row[4]


def _active_content(stamps, levels, fields, locations, environment, extra_layers):
    tags = [loc.get("exploration_tag", 0) for loc in locations if int(loc["stamp_id"], 16)]
    cache = {}
    # Spawn separately gathered roots after all ordinary level roots. Mixing
    # them into stamp order would shift all subsequent prefab choices.
    for i, extra in chain(((i, None) for i in range(len(stamps))), extra_layers.items()):
        key = _hash(stamps[i]["hash"])
        tag = tags[i] if i < len(tags) else 0
        if (key, tag, extra) not in cache:
            data = levels[key]
            refs = _roots(key, data)
            n = _u32(data, 0x6c)
            metadata = _layer_metadata(key, data)
            names = ({l.name for l in metadata.values() if l.active(fields, tag, environment)}
                     if extra is None else {extra})
            active = []
            for section, group in ((0x98, refs[n:]), (0x94, refs[:n])):
                for layer in layers(key, data, section, metadata=metadata):
                    if layer.name in names:
                        active.extend(group[layer.first:layer.last])
            cache[key, tag, extra] = (tuple(_direct(data, names)), active)
        target = stamps[i].get("city_height") if extra is None else None
        yield i, *cache[key, tag, extra], target


def _external(roots, cfg, overrides=None):
    # Keep the lookup keyed by the authored link. Both the choice graph and
    # the unit namespace belong to the actual replacement prefab. An empty
    # replacement contributes no leaves and consumes no extra random draw.
    aliases = {f"0x{key:016x}": f"0x{value:016x}" for key, value in (overrides or {}).items()}
    wanted = set()
    for group in roots:
        for _, _, obj in group:
            if isinstance(obj, str):
                wanted.add(obj)
            else:
                wanted.update(child for _, _, child in obj.links)
    result, loaded = {}, {}
    while wanted:
        resolved = {key: aliases.get(key, key) for key in wanted}
        missing = set(resolved.values()) - loaded.keys()
        payloads = _levels(missing, cfg, "prefab") if missing else {}
        if payloads.keys() != missing:
            raise ValueError("Missing prefab payloads: " + ", ".join(sorted(missing-payloads.keys())))
        loaded.update({key: (data, _prefab(data, key)) for key, data in payloads.items()})
        result.update({key: loaded[target] for key, target in resolved.items()})
        wanted = {child for key in missing for _, _, child in loaded[key][1].links} - result.keys()
    return result


@dataclass
class _Instance:
    resource: int
    pose: np.ndarray
    align: int
    normal: tuple
    pivot: tuple | None
    scale: float = 1.
    source: int = 0
    index: int = 0
    cull_xy: tuple | None = None
    ancestors: tuple = ()
    prefab_source: tuple | None = None
    cull_path: tuple = ()
    height_target: float | None = None


def _tree(resource, data, offset, parent, pivot=None, direct=False):
    x, y, z, scale, *rot = struct.unpack_from("<8f", data, offset)
    local = local_pose((x, y, z, *rot, scale, scale, scale))
    if direct:
        align, *normal = struct.unpack_from("<I3f", data, offset+32)
    else:
        *normal, align = struct.unpack_from("<3fI", data, offset+32)
    return _Instance(resource, compose(local, parent), align, tuple(normal), pivot, scale)


def _expand(stream, data, obj, external, parent, pivot, units, trees, trail=(), ancestors=(), cull_path=()):
    sources = _entries(data, 0x10, 112)
    vegetation = _table(data, 0x1c, 56)
    for order, (kind, index) in enumerate(stream.select(data)):
        if kind == 0:
            if index >= len(sources):
                raise ValueError("Invalid prefab unit reference")
            pos = sources[index]
            record, resource = struct.unpack_from("<QQ", data, pos)
            values = list(struct.unpack_from("<10f", data, pos+32))
            if not any(values[3:7]):
                # Some external authoring tools leave identity quaternions zeroed.
                values[6] = 1.
            normal = struct.unpack_from("<3f", data, pos+72)
            align = _u32(data, pos+92)
            local = local_pose(values)
            pose = local.copy() if ancestors else compose(local, parent)
            # The prefab pose getter at +F25ABE looks up the original unit
            # index in the grouped table. This can point at a different
            # (even inactive) entry. It affects culling, not the displayed
            # pose. The same index identifies the authored metadata row.
            lookup = _u32(data, pos+88)
            if lookup >= len(sources):
                raise ValueError("Invalid prefab unit position index")
            cull_xy = None
            if lookup != index or pivot is not None:
                local[3, :3] = struct.unpack_from("<3f", data, sources[lookup]+32)
                position = compose(local, parent)
                if pivot is not None:
                    position = compose(position, pivot[0])
                cull_xy = tuple(position[3, :2].tolist())
            units.append(_Instance(resource, pose, align, normal, pivot,
                                   source=record ^ obj.namespace, index=index, cull_xy=cull_xy,
                                   ancestors=ancestors, prefab_source=(obj.key, obj.base, obj.namespace, lookup),
                                   cull_path=cull_path))
        elif kind == 2:
            if index >= len(vegetation):
                raise ValueError("Invalid prefab tree reference")
            pos = vegetation[index]
            resource, = struct.unpack_from("<Q", data, pos)
            tree = _tree(resource, data, pos+8, np.eye(4, dtype=np.float32) if ancestors else parent, pivot)
            tree.ancestors = ancestors
            trees.append(tree)
        elif kind == 3:
            if index >= len(obj.links):
                raise ValueError("Invalid prefab link")
            pos, _, key = obj.links[index]
            pose = local_pose(struct.unpack_from("<10f", data, pos-obj.base+16))
            if key in trail:
                raise ValueError("Cyclic prefab reference")
            # Only a level root can rotate its whole subtree about a pivot.
            chain = ancestors+(pose,) if pivot is not None else ()
            _expand(stream, *external[key], external, compose(pose, parent), pivot, units, trees,
                    trail+(key,), chain, cull_path+(order,))
        # Kind 1 is a mesh batch, neither a unit nor a tree.


def _attach(items, height):
    if not items:
        return np.empty((0, 4, 4), np.float32)
    poses = np.stack([item.pose for item in items])
    pivot = np.array([item.pivot is not None for item in items])
    if pivot.any():
        parents = [item.pivot for item in items if item.pivot is not None]
        basis = np.stack([matrix for matrix, _ in parents])
        if height is not None:
            tilt = np.array([n is not None for _, n in parents])
            normals = np.array([n if n is not None else (0., 0., 1.) for _, n in parents])
            _place(basis, tilt, normals, height,
                   targets=(item.height_target for item in items if item.pivot is not None))
        # Multiply from the attached root down to each leaf. Multiplying
        # local transforms first changes float32 translations and rotations.
        for i, item in enumerate(item for item in items if item.pivot is not None):
            for local in item.ancestors:
                basis[i] = compose(local, basis[i])
        poses[pivot] = compose(poses[pivot], basis)
    if height is not None:
        if any(item.align not in (0, 1) for item in items):
            raise ValueError("Invalid prefab alignment")
        if not pivot.all():
            direct = poses[~pivot]
            align = np.array([item.align for item in items if item.pivot is None], bool)
            normal = np.array([item.normal for item in items if item.pivot is None])
            _place(direct, align, normal, height,
                   targets=(item.height_target for item in items if item.pivot is None))
            poses[~pivot] = direct
    poses[:, :, 3] = (0., 0., 0., 1.)
    return poses.astype(np.float32)


def _static_trees(trees, height, overrides, stats=None):
    # Authored alternatives can have zero size. They must participate in
    # selection, but have no basis to tilt and no geometry to render.
    visible = [tree for tree in trees if tree.scale != 0.]
    if stats is not None and len(visible) != len(trees):
        stats["zero_scale_static_trees"] = len(trees)-len(visible)
    if any(tree.scale < 0 or not np.isfinite(tree.scale) for tree in visible):
        raise ValueError("Invalid static tree scale")
    scatter = np.zeros(len(visible), RECORD)
    if visible:
        matrices = _attach(visible, height)
        scatter["id"] = [overrides.get(tree.resource, tree.resource) for tree in visible]
        scatter["v"][:, :3] = matrices[:, 3, :3]
        scatter["v"][:, 3] = [tree.scale for tree in visible]
        scatter["v"][:, 4:7], scatter["v"][:, 8:11] = tree_axes(matrices[:, :3, :3])
    return scatter


def prefab_scene(stamps, cfg, seed, level_dir=None, height=None, *, fields, locations, first_id=1,
                 config=None, payloads=None, extra_layers=None, tree_stats=None):
    """Generate prefab units (including vista), static SpeedTrees and total draws.

    Use the accepted retry seed, all generated stamps ending with the vista,
    and optionally the op94 raster. Unit IDs are source identifiers. The
    returned units precede op109 culling and exclude mesh-only prefab rows.
    """
    if not stamps:
        raise ValueError("Expected a stamp list ending with the vista")
    overrides = _planet_overrides(config, fields)
    levels = _level_data(stamps, cfg, level_dir) if payloads is None else payloads
    stream = _Choices(seed)
    vista = list(_vista(levels[_hash(stamps[-1]["hash"])], stream, cfg, overrides["prefab"]))
    environment = TerrainFilter.from_config(config, fields) if config is not None else None
    content = list(_active_content(stamps[:-1], levels, fields, locations, environment, extra_layers or {}))
    external = _external((group for _, _, group, _ in content), cfg, overrides["prefab"])
    units, trees, indices = [], [], []
    for i, direct, group, target in content:
        stamp = stamps[i]
        first_tree = len(trees)
        world = _pose(stamp["pose"])
        data = levels[_hash(stamp["hash"])]
        for tree in direct:
            trees.append(_tree(tree.resource, data, tree.source_offset, world, direct=True))
        for pos, _, obj in group:
            if isinstance(obj, str):
                prefab, obj = external[obj]
                info = pos+56
            else:
                prefab = memoryview(data)[obj.base:]
                info = pos+48
            *normal, align = struct.unpack_from("<3fI", data, info)
            if align not in (0, 1):
                raise ValueError("Invalid level prefab alignment")
            local = local_pose(struct.unpack_from("<10f", data, info-40))
            parent = compose(local, world)
            # External references always sample the parent. Embedded
            # prefabs use +0x40 to distinguish whole-group attachment
            # from individual placement. +0x3c controls only the tilt.
            grouped = _u32(data, pos+64) if obj.base else 1
            # Embedded roots can retain an authored tilt flag even when
            # attachment is per child. Only a shared pivot uses this normal.
            if grouped not in (0, 1):
                raise ValueError("Invalid level prefab attachment mode")
            pivot = (parent, normal if align else None) if grouped else None
            # Retain children in local space until the root tilt is known.
            # A world-space round trip loses precision in small offsets.
            local_parent = np.eye(4, dtype=np.float32) if grouped else parent
            _expand(stream, prefab, obj, external, local_parent, pivot, units, trees,
                    cull_path=(bool(obj.base), len(units)))
        if target is not None:
            for item in chain(units[len(indices):], trees[first_tree:]):
                item.height_target = target
        indices.extend([i]*(len(units)-len(indices)))
    scatter = _static_trees(trees, height, overrides["speedtree"], tree_stats)
    matrices = _attach(units, height)
    rows = [dict(hash=f"0x{unit.resource:016x}", pose=pose.ravel().tolist(),
                 unit_id=f"0x{unit.source:016x}", source_index=unit.index, stamp_index=index)
            for unit, pose, index in zip(units, matrices, indices)]
    for i, (row, unit) in enumerate(zip(rows, units)):
        row["cull_path"] = unit.cull_path
        if unit.cull_xy is not None:
            row["cull_xy"] = unit.cull_xy
        if unit.prefab_source is not None:
            row["prefab_hash"], row["prefab_offset"], namespace, authored = unit.prefab_source
            if row["prefab_offset"]:
                row["prefab_namespace"] = f"0x{namespace:016x}"
            if authored != unit.index:
                row["prefab_authored_index"] = authored
    rows.extend(vista)
    if overrides["unit"]:
        for row in rows:
            key = int(row["hash"], 16)
            row["hash"] = f"0x{overrides['unit'].get(key, key):016x}"
    metadata = _models({int(row["hash"], 16) for row in rows}, cfg, allow_missing=config is not None)
    for i, row in enumerate(rows):
        resource = int(row["hash"], 16)
        nodes, meshes = metadata.get(resource, (0, 0))
        if resource not in metadata:
            row["missing_model"] = True
        row.update(id=first_id+i, level=0, nodes=nodes, meshes=meshes, terrains=0)
        row.setdefault("unit_id", "0x0000000000000000")
    return rows, scatter, stream.draws


def _model_half_extents(data):
    """Unit-space bounds from authored colour meshes and their bind joints."""
    joints, table, n, m = _geometry_tables(data)
    if not m:
        return np.zeros(3, np.float32)
    bind = np.frombuffer(data, "<f4", 16*n, joints+16+64*n).reshape(n, 4, 4)
    lo = np.full(3, np.inf, np.float32)
    hi = -lo
    found = False
    for i in range(m):
        start = table+_u32(data, table+4+4*i)
        if start < table+4+8*m or start+128 > len(data) or _u32(data, start+44) >= n:
            raise ValueError("Invalid mesh box")
        # MeshInfo+0x24 low bits 1 and 2 select colour and shadow passes.
        # A separate _shadow LOD group can extend beyond the visible model.
        # +F25C17 uses the visible extents, including dual-purpose meshes.
        if _u32(data, start+0x24) & 3 == 2:
            continue
        found = True
        low, high = np.frombuffer(data, "<f4", 6, start+8).reshape(2, 3)
        matrix = bind[_u32(data, start+44)]
        center = ((low+high)*.5) @ matrix[:3, :3] + matrix[3, :3]
        half = ((high-low)*.5) @ np.abs(matrix[:3, :3])
        lo, hi = np.minimum(lo, center-half), np.maximum(hi, center+half)
    if not found:
        return np.zeros(3, np.float32)
    if np.any(hi < lo) or not (np.isfinite(lo).all() and np.isfinite(hi).all()):
        raise ValueError("Invalid model extent")
    return (hi-lo)*.5


def _cull_candidates(config, stamps, start, direct, prefabs, center, radius):
    # +F476E5..+F47777 tests the stamp first. A level's own units precede its
    # prefab tree. Markers in the initial locations and the vista stay intact.
    grouped = {}
    for prefab, rows in ((False, direct), (True, prefabs)):
        for index, item in enumerate(rows):
            stamp = item.get("stamp_index", len(stamps)-1) if prefab else item["level"]-1
            if not 0 <= stamp < len(stamps):
                raise ValueError("Invalid culling level index")
            if start <= stamp < len(stamps)-1:
                grouped.setdefault(stamp, []).append((prefab, index, item))
    footprint = {}
    for stamp in sorted(grouped):
        level = stamps[stamp]
        key = int(level.get("source_hash", level["hash"]), 16)
        if key not in footprint:
            box = bounds(config.stamps[key], 0., 0., np.pi*.5)
            footprint[key] = max(map(abs, box))
        x, y = level["pose"][12:14]
        if np.hypot(x, y)+footprint[key] <= radius:
            continue
        # +F47570 visits referenced roots before embedded roots. +F47320
        # processes all units of each prefab before recursing at +F47401,
        # even when spawning interleaved those units with linked children.
        for prefab, index, item in sorted(grouped[stamp], key=lambda v: v[2].get("cull_path", ())):
            position = item.get("cull_xy", item["pose"][12:14])
            x, y = (np.asarray(position, np.float32)+center)-center
            d2 = x*x+y*y
            if d2 > radius*radius:
                yield prefab, index, int(item["hash"], 16), np.sqrt(d2)


def cull_units(config, fields, row, stamps, cfg, direct, prefabs):
    """Approximate op109 using the selected region and global culling settings. Keep original enumeration IDs.

    The size term uses bind-pose model boxes in place of the engine's unit
    bounds. No observed registry IDs, physics states or example data are read.
    """
    parameters = row["parameters"]
    table, = config.records("generation_settings")
    factor = config.region(fields).f32(0x54)
    if factor <= 0:
        factor = table.f32(0x40)
    center = np.float32(parameters["world"]*.5)
    radius = center*np.float32(parameters.get("boundary_fraction", parameters["mission_fraction"]))
    margin = np.float32(parameters["margin"])
    inner, outer = center*np.float32(table.f32(8)), center*np.float32(table.f32(12))
    # The two ramps are independent. Extended difficulty settings can
    # put the playable boundary beyond the entire terrain fade interval.
    if not (0 < radius <= center and 0 < inner < outer <= center and margin > 0):
        raise ValueError("Invalid culling distances")
    candidates = list(_cull_candidates(config, stamps, len(row["location_stamps"]),
                                       direct, prefabs, center, radius))
    missing = {int(u["hash"], 16) for items in (direct, prefabs) for u in items if u.get("missing_model")}
    needed = {key for _, _, key, _ in candidates} - missing
    resources = _extract(needed, "unit", cfg) if needed else {}
    sizes = {key: 0. for key in missing}
    for key, streams in resources.items():
        a, b, h = _model_half_extents(streams[".main"])
        sizes[key] = (h*4)*(max(a, b)*2)*np.float32(factor/100)
    state = pass_seed(row["seed"], "cull_units_outside_playable_area")
    removed = (set(), set())
    for prefab, index, key, distance in candidates:
        # +F25B7F..+F25CC8. Even candidates with probability outside [0,1]
        # advance the stream. Only the two distance contributions saturate.
        falloff = 1-min(1., (distance-radius)/margin)
        fade = max(0., min(1., (distance-inner)/(outer-inner)))
        state = _advance(state)
        if _fraction(state) > sizes[key]+falloff-fade:
            removed[prefab].add(index)
    kept = []
    for i, item in enumerate(prefabs):
        if i in removed[1]:
            continue
        if "cull_xy" in item or "cull_path" in item:
            item = item.copy()
            item.pop("cull_xy", None)
            item.pop("cull_path", None)
        kept.append(item)
    return [v for i, v in enumerate(direct) if i not in removed[0]], kept
