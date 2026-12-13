"""Classify generated unit roots from build 25480438's static actor bindings.

This is an optional verification step. No actor type authorizes suppressing a
root mismatch. In particular an unobserved .physics file is not a static tag.
"""

from collections import Counter, defaultdict
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from compare_generation import _pose
from generation_height import _extract
from stingray_hash import id_string64
from terrain_materials import _pattern, _resource
from unit_bindings import _u32


_DYNAMIC = id_string64("dynamic") >> 32
_COLLISION = id_string64("collision") >> 32


def joint_names(data):
    """Read the same JointList as unit_bindings, including units without meshes."""
    if len(data) < 116 or _u32(data, 0x2c) != 10800438:
        raise ValueError("Unsupported unit header")
    table = _u32(data, 0x34)
    n = _u32(data, table)
    if table < 116 or not 0 < n <= 65535 or table+16+136*n > len(data):
        raise ValueError("Invalid unit joint bounds")
    base = table+16+128*n
    names = struct.unpack_from(f"<{n}I", data, base+4*n)
    if len(set(names)) != n or struct.unpack_from("<H", data, base+2)[0]:
        raise ValueError("Ambiguous joint names or invalid root")
    return names


def actor_bindings(data, key, names):
    """Resolve actor node keys to joint ordinals before reading any poses."""
    if (len(data) < 0x60 or
            struct.unpack_from("<QQI", data) != (id_string64("physics"), key, len(data)) or
            struct.unpack_from("<QQ4s", data, 0x38) != (key, key, b"PR  ")):
        raise ValueError("Wrong physics resource header")
    ar, mr, vr = struct.unpack_from("<III", data, 0x4c)
    if (not 0x60 <= ar < mr < vr <= len(data)-12 or data[ar:ar+4] != b"AR  " or
            data[mr:mr+4] != b"MR  " or data[vr:vr+4] != b"VR  "):
        raise ValueError("Invalid physics sections")
    n = _u32(data, ar+4)
    if ar+8+4*n > mr:
        raise ValueError("Invalid actor index")
    offsets = [ar+v for v in struct.unpack_from(f"<{n}I", data, ar+8)]
    result = []
    for start, end in zip(offsets, offsets[1:]+[mr]):
        if start % 16 or start < ar+8+4*n or start+0x3c > end or end > mr:
            raise ValueError("Invalid physics actor bounds")
        name, kind, node, flags = struct.unpack_from("<4I", data, start)
        if node not in names:
            raise ValueError("Physics actor missing from unit joints")
        count = _u32(data, start+0x38)
        minimum = 0x3c+4*count
        if not count or start+minimum > end:
            raise ValueError("Invalid shape index")
        for offset in struct.unpack_from(f"<{count}I", data, start+0x3c):
            shape = start+offset
            if offset < minimum or offset % 16 or shape+0x90 > end:
                raise ValueError("Invalid shape bounds")
            minimum = offset+0x90
            size, relative = struct.unpack_from("<II", data, shape+0x88)
            if size or relative:
                blob = shape+relative
                if relative < 0x90 or size < 4 or blob+size > end or data[blob:blob+4] != b"SH  ":
                    raise ValueError("Invalid cooked shape extent")
        result.append(dict(actor=name, kind=kind, joint=names.index(node), flags=flags,
                           shapes=count))
    return result


def _physics(keys, cfg):
    """Physics resources are optional, unlike the corresponding unit files."""
    result = {}
    for start in range(0, len(keys), 256):
        batch = keys[start:start+256]
        with TemporaryDirectory() as folder:
            run = subprocess.run([cfg["filediver"], "-g", cfg["game"], "-o", folder,
                                  "-T", "physics", "-i", _pattern(batch), "--raw-format", "main"],
                                 capture_output=True, timeout=300,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if run.returncode or b"[ERROR]" in run.stderr+run.stdout:
                raise ValueError(f"Filediver could not extract physics: {run.stderr[-400:]!r}")
            for path in Path(folder).rglob("*.physics.main"):
                data = path.read_bytes()
                if len(data) < 16:
                    raise ValueError("Truncated physics resource")
                key = _resource(path.relative_to(folder).as_posix().removesuffix(".physics.main"))
                if key not in batch or key in result:
                    raise ValueError("Unexpected or duplicate physics resource")
                result[key] = data
    return result


def classify(actors):
    if actors is None:
        return "no_physics_file"
    if not actors:
        return "no_actors"
    # Some pickups have both a static "collision" actor and a second
    # "dynamic" actor on joint zero. Do not equate the two bindings.
    dynamic = [a for a in actors if a["kind"] == _DYNAMIC]
    roots = [a["actor"] for a in dynamic if a["joint"] == 0]
    if _COLLISION in roots:
        return "dynamic_root_collision"
    if roots:
        return "other_dynamic_root"
    return "dynamic_children_only" if dynamic else "no_dynamic_actor"


def resource_classes(keys, cfg):
    """Read only the resources named by the independent output."""
    physics = _physics(sorted(keys), cfg)
    models = _extract({int(k, 16) for k in keys}, "unit", cfg)
    classes, roots = {}, {}
    actor_count = shape_count = 0
    for key in sorted(keys):
        index = int(key, 16)
        joints = joint_names(models[index][".main"])
        actors = actor_bindings(physics[key], index, joints) if key in physics else None
        classes[key] = classify(actors)
        if actors:
            actor_count += len(actors)
            shape_count += sum(a["shapes"] for a in actors)
            if classes[key] in ("dynamic_root_collision", "other_dynamic_root"):
                roots[key] = dict(root_joint=f"0x{joints[0]:08x}",
                                  actors=[a for a in actors if not a["joint"]])
    return classes, dict(models=len(keys), physics_files=len(physics), actors=actor_count,
                         shapes=shape_count, by_class=dict(Counter(classes.values())),
                         dynamic_root_resources=roots)


def _origin(unit):
    if unit["level"]:
        return "direct"
    if "prefab_hash" in unit or "root_index" in unit:  # includes vista units
        return "prefab"
    if "marker_id" in unit:
        return "marker"
    return "other"


def _collision(first, second, classes):
    """Only compare resource classes determined before opening either capture."""
    def counts(rows):
        dynamic = Counter({k: n for k, n in rows.items() if classes.get(k[1]) == "dynamic_root_collision"})
        resources = Counter()
        for (level, key, _), n in dynamic.items():
            resources[level, key] += n
        return dynamic, resources

    def summary(delta):
        return [dict(level=level, hash=key, count=n) for (level, key), n in sorted(delta.items())]

    a, ac = counts(first)
    b, bc = counts(second)
    return dict(first=a.total(), second=b.total(), exact_matches=(a & b).total(),
                matched_resource_counts=(ac & bc).total(), same_resource_counts=ac == bc,
                first_only_resources=summary(ac-bc), second_only_resources=summary(bc-ac))


def audit(units, classes, references):
    """Count exact matches once per native record, preserving duplicate roots."""
    generated = Counter()
    origins = defaultdict(set)
    for unit in units:
        row = unit["level"], *_pose(unit)
        generated[row] += 1
        origins[row].add(_origin(unit))
    result = {}
    for label, native in references.items():
        by_origin = {}
        for row, n in generated.items():
            sources = origins[row]
            origin = next(iter(sources)) if len(sources) == 1 else "ambiguous_source"
            group = by_origin.setdefault(origin, {})
            counts = group.setdefault(classes[row[1]], dict(generated=0, exact_matches=0))
            counts["generated"] += n
            counts["exact_matches"] += min(n, native[row])
        result[label] = dict(by_generated_origin=by_origin, reference=native.total(),
                             generated=generated.total(), exact_matches=(generated & native).total(),
                             native_only=(native-generated).total(), generated_only=(generated-native).total(),
                             dynamic_root_collision=_collision(generated, native, classes))
    if "repeat" in references:
        result["control_vs_repeat_dynamic_root_collision"] = _collision(
            references["control"], references["repeat"], classes)
    return result
