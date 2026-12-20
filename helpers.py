"""Identify engine helpers whose raw mesh must not render as ordinary opaque art."""

import json
import logging
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from assets import _cache_version


# Unnamed resources in Filediver v0.7.74. Both Plane nodes use galaxy_material
# (fog volume / emissive pass), and the two effect bounds use primitive_material.
_UNNAMED = {"0x8c32a3b5c1c02873", "0x1060e16f6d54705f",
            "0x16408c46bd7f5f7b", "0xf6a57cff62af9d8b",
            "0xbe100e137a1b7672"}  # single mesh, content/markers/m_cyborg_marker


# Build 25480438. Only whole units whose non-collision parts exclusively
# carry these passes. Retain them under Hidden helpers with the original
# transforms. This suppresses opaque substitutes; it does not recreate FX.
_PASS_ONLY = {
    # PS 0x6f5cf829 writes saturate(water_height*.001+.5), here -500 m.
    "0x9ae6acc3e4785a55": "content/art_shared/meshes/water_remove_plane",
    # PS 0x8c6c2fd0 writes a single 1-texture.r mask. Other units can
    # carry this material alongside real geometry, e.g. rubble piles.
    "0x7bad9494107a4e9b": "inverted_scalar_mask_plane",
    # PS 0x257be3b6 needs linear depth and the fog volume texture.
    "0x11ee988c27bf8040": "depth_fog_plane",
    # skydome_custom only has a selection pass and a zero-alpha constant.
    "0x5a1af10627dab49c": "custom_sky_proxy",
    # Hidden unless planet_ring.bind_ring verifies the satellite and its LUT.
    "0x41e8414fb249707f": "planet_ring_pass",
    # PS 0x8e18fc24 uses animated smoke, distortion and scene depth.
    "0x17ce3bf66798cdef": "vista_smoke_pass_01",
    "0x603e0c4c068a8782": "vista_smoke_pass_02",
    # Separate energy shells, not the ship or character under them. The
    # snapshot lacks the active shield state, hit buffers and depth pass.
    "0x84ccf61fdbd15291": "landed_ship_shield_pass",
    "0x7ea558204d0ffc29": "champion_shield_pass",
}


def _helper(name: str) -> bool:
    if name in {
        "core/units/camera", "core/units/light_source", "core/units/wwise_source",
        "core/stingray_renderer/helper_units/decals/decal_box",
        "content/art_shared/meshes/water_remove_circular_plane",
        "content/art_shared/meshes/water_remove_plane",
        "content/env_shared/assets/kill_volume/kill_volume",
        "content/env_shared/assets/hellpod_avoidance_volume/hellpod_avoidance_volume",
        "content/env_shared/assets/exploration_rewards/cache_interactable_box",
        "content/env_shared/assets/tutorial_trigger_area/tutorial_trigger_area",
        "content/env_shared/assets/trigger_box/trigger_box",
        "content/effects/trample/blob", "content/effects/trample/blob_water",
        "content/effects/env_shared/ambient/units/flies_flying",
        "content/effects/env_shared/smoke/units/smoke_plume_thin_dark_embers_01",
        "content/effects/env_shared/sparks/units/sparks_medium",
    }:
        return True
    leaf = name.rsplit("/", 1)[-1]
    return (name.startswith("content/markers/") or "/samples/markers/" in name or
            ("/samples/" in name and "_sample_marker_" in leaf) or
            (name.startswith("content/objectives/") and
             (leaf.startswith("obj_marker_") or leaf.endswith("_test_marker"))))


def classify(game: Path, filediver: Path, cache: Path) -> dict[str, str]:
    """Return confirmed helper paths, retaining the original hash for unnamed units."""
    game, filediver, cache = Path(game), Path(filediver), Path(cache)
    # These two known paths live outside the usual marker directories. Each
    # contains a single primitive with a content/markers/*_marker material.
    named_markers = {"0x5bfc213facf94697", "0x412d4da144cc6f8b"}
    result = {h: h + ".unit" for h in sorted(_UNNAMED)}
    result.update(_PASS_ONLY)
    # The sun flare pass needs the renderer's noise textures. Do not draw
    # the opaque quad over the emissive sun when those inputs are absent.
    result["0xe857e91975dbb999"] = "sun_flare_billboard"
    # Only one primitive, material 0xc49585fe6ae10382. Its 88 triangles
    # are an open light cone (80) and four flare/beam quads (8).
    result["0x07d297c39e0e01f1"] = "beam_flare_volume"
    # A single Plane carrying galaxy_material 0x7a196abb45d2244b.
    # Its inputs describe a fog volume, not a white opaque 60 m square.
    result["0x620769fb47f74906"] = "fog_volume_plane"
    known_count = len(result)
    try:
        index = cache / _cache_version(game, filediver) / "helpers-v2.json"
        if index.is_file():
            return json.loads(index.read_text(encoding="utf-8")) | result
        run = subprocess.run([str(filediver), "-g", str(game), "-T", "unit",
                              "-lf", "%n|%N", "-i", "*"], check=True,
                             capture_output=True, encoding="utf-8", errors="replace", timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in run.stdout.splitlines():
            h, _, name = line.partition("|")
            if re.fullmatch(r"[0-9a-fA-F]{16}", h) and (_helper(name) or "0x" + h.lower() in named_markers):
                result["0x" + h.lower()] = name
        if len(result) > known_count:
            index.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=index.parent) as tmp:
                temp = Path(tmp) / index.name
                temp.write_text(json.dumps(result, indent=2), encoding="utf-8")
                temp.replace(index)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        logging.warning("Cannot read helper catalogue: %s", exc)
    return result
