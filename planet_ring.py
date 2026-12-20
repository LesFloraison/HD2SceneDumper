"""Verified satellite ring bindings for the build 25480438 sky pass."""
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from assets import glb_header
from glb import write_png
from lighting import _SKY
from scene_lighting import SURFACE_SCALE
from terrain_materials import _resource, _run


DISC = "0x41e8414fb249707f"
DEFAULT = "content/art_shared/skydome/materials/planets/ring_default"


def _material(data):
    # This parent uses PS a3aa4a45. The observer planet's own rings use
    # a different shader and projection and must not use this binding.
    if (struct.unpack_from("<Q", data, 24)[0] != 0x979fb7aca4285e76 or
            struct.unpack_from("<I", data, 64)[0] != 1 or struct.unpack_from("<I", data, 104)[0] != 4):
        raise ValueError("Unsupported ring material")
    usage, texture = struct.unpack_from("<IQ", data, 136)
    if usage != 0x7a21f5d2 or not texture:  # ring_lut
        raise ValueError("Missing ring LUT")
    values = {}
    for kind, _, key, offset, _ in struct.iter_unpack("<5I", data[148:228]):
        if kind != (0 if key == 0x7fa622b1 else 2):
            raise ValueError("Invalid ring parameter type")
        values[key] = np.array(struct.unpack_from(f"<{kind+1}f", data, 228 + offset))
    direction, color = values[0x32829be8], values[0x51c4d38c]
    emission = values[0xc985395a] * values[0x7fa622b1]
    # PS a3aa4a45 uses the material's override vector and RGB whenever
    # the vector has length >= .001. The other branch needs live sun data.
    if (not np.isfinite([direction, color, emission]).all() or np.linalg.norm(direction) < .001
            or min(*color, *emission) < 0):
        raise ValueError("Invalid ring lighting override")
    return f"0x{texture:016x}", dict(light_direction=(direction * [1, -1, 1]).tolist(),
                                    light_color=color.tolist(), emission=emission.tolist())


def _lookup(data):
    # DX10 DDS, R8G8B8A8_UNORM, 2D, one slice. The artist-authored
    # transparent gaps live in alpha, including the thin outer bands.
    height, width, pitch = struct.unpack_from("<III", data, 12)
    if (data[:4] != b"DDS " or data[84:88] != b"DX10" or
            struct.unpack_from("<4I", data, 128) != (28, 3, 0, 1) or height != 1
            or not 2 <= width <= 8192 or pitch != width * 4):
        raise ValueError("Unsupported ring LUT format")
    pixels = np.frombuffer(data, np.uint8, count=pitch, offset=148).reshape(1, width, 4)
    if not np.ptp(pixels[..., 3]):
        raise ValueError("Missing ring opacity variation")
    return pixels


def _read(cfg, kind, key):
    with TemporaryDirectory() as td:
        folder = Path(td)
        suffix = ".material.main" if kind == "material" else ".dds"
        args = ("--material-format", "raw", "--raw-format", "main") if kind == "material" else (
            "--texture-format", "dds")
        _run(cfg["game"], cfg["filediver"], folder, kind, key, *args)
        for path in folder.rglob("*" + suffix):
            if _resource(path.relative_to(folder).as_posix().removesuffix(suffix)) == key:
                return path.read_bytes()
    raise ValueError(f"Missing {kind} {key}")


def _host(source, scene, cfg, root):
    from generation_config import GenerationConfig
    from generation_sky import _parameters
    from weathering_resources import _capture_fields

    if scene.get("source") == "independent_generation":
        doc = json.loads((source / "independent.json").read_bytes())
        if (str(doc["build"]) != "25480438" or
                doc["sha256"]["scene.json"] != hashlib.sha256((source / "scene.json").read_bytes()).hexdigest()):
            raise ValueError("Unverified independent scene")
        fields = doc["fields"]
    else:
        fields = _capture_fields(source, cfg, root)
        if not fields:
            raise ValueError("Unverified F9 mission")
    directory = Path(cfg.get("independent_config", root / "build/independent-config"))
    context = _parameters(GenerationConfig(directory / "data"), fields)
    matches = [o for o in context["objects"] if o.get("ring", {}).get("unit") == DISC]
    if len(matches) != 1:
        raise ValueError("No unique satellite ring in sky template")
    return matches[0]


def _frame(scene, host):
    """Require one same-centre, same-axis ring at the configured radius."""
    matrices = {}
    for row in scene["units"]:
        key = row["hash"]
        if key in (host["unit"], DISC) and row.get("level") == 0 and row["meshes"]:
            matrices.setdefault(key, []).append(np.array(row["pose"], dtype=float).reshape(4, 4))
    ring, = matrices[DISC]
    center = ring[3, :3]
    body, = [m for m in matrices[host["unit"]] if np.linalg.norm(m[3, :3] - center) < .001]
    radius = host["radius"]
    if not math.isfinite(radius) or radius <= 0 or np.linalg.norm(center) <= radius:
        raise ValueError("Invalid orbital radius")
    a = body[:3, :3] / radius
    b = ring[:3, :3] / (radius * host["ring"]["scale"])
    if (not all(np.allclose(q @ q.T, np.eye(3), atol=1e-4) for q in (a, b))
            or not np.allclose(a[2], b[2], atol=1e-4)):
        raise ValueError("Ring and satellite transforms disagree")
    return dict(center=(center * [1, -1, 1]).tolist(), radius=radius,
                axis=(b[2] * [1, -1, 1]).tolist())


def bind_ring(item, model, scene, source, cfg, root, resolved, folder, report):
    """Promote a hidden helper only after verifying its geometry, variant and raw sampler."""
    info = report["lighting"]["planet_ring"] = dict(status="hidden")
    try:
        if str(scene["build"]) != "25480438" or len(item["parts"]) != 2:
            raise ValueError("Unsupported ring mesh")
        slot, = item["materials"]
        material, = model.doc["materials"]
        if material["extras"]["filediver_material_name"] != DEFAULT or slot["source"] != "constant":
            raise ValueError("Unexpected ring base material")
        host = _host(source, scene, cfg, root)
        frame = _frame(scene, host)
        parent, = glb_header(resolved["unit", host["unit"]])["materials"]
        kind, scale = _SKY[parent["extras"]["filediver_material_name"]]
        if kind not in ("moon", "gas_giant"):
            raise ValueError("Unsupported ring host")
        target = host["ring"]["material"]
        texture, lighting = _material(_read(cfg, "material", target))
        # Preserve the original linear values and LUT alpha. UE applies
        # one factor to the sum of reflection, ambient and emission.
        profile = report["lighting"].get("sky_colors_preview") or {}
        adaptation = profile.get("exposure_adaptation")
        factor = 1. if adaptation is None else SURFACE_SCALE * adaptation
        if not math.isfinite(factor) or factor <= 0:
            raise ValueError("Invalid ring radiance scale")
        image = write_png(_lookup(_read(cfg, "texture", texture)), folder)
    except (KeyError, TypeError, IndexError, ValueError, OSError, struct.error, subprocess.SubprocessError) as exc:
        info["reason"] = str(exc)
        return False
    info.update(status="bound", host_slot=host["index"], material=target, texture=texture,
                scale=host["ring"]["scale"], radiance_scale=factor, shadow="host_only", approximate=True)
    slot.update(source="planet_ring", approximate=True, two_sided=True, sky_scale=scale,
                albedo=image, planet_ring=frame | lighting | dict(material=target, texture=texture,
                                                                 radiance_scale=factor))
    slot.pop("key", None)
    slot["key"] = "M_" + hashlib.sha256(json.dumps(slot, sort_keys=True).encode()).hexdigest()[:24]
    return True
