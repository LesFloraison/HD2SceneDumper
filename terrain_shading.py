"""Translate confirmed terrain pixel-shader inputs to UE Landscape parameters."""
from __future__ import annotations

import logging

_LOG = logging.getLogger(__name__)


def _program(offset, size, sha256, variants):
    return dict(package="18235e0c9ec0e636.gpu_resources", offset=offset, size=size,
                sha256=sha256, pixel_program_offsets=variants, repeats_per_metre=.1875)


# Build 25480438. All 56 pixel programs start at 3/16 repeats per world metre
# (or 384 per 2048 m). The projector's nominal tile size is not this UV scale.
# Further sampling operations such as animated magma flow are not reproduced.
_SHADERS_25480438 = {
    "0x0d646381cbbb56d7": _program(114821504, 252128,
        "f0f4e7b0bee1dd7992c32f11932f9482850333ff0d8acf7d9ecae0022c9f7621",
        [28416, 59824, 98104, 134944, 169776, 203120, 233440]),
    "0x425699a3f03d7b6f": _program(141366336, 202848,
        "479b03bdb719008c90aea399ed75c8cc9f7293c114fe5b77c09d522729cf4939",
        [25792, 51376, 82992, 113656, 142024, 167224, 191720]),
    "0x5cc6188d7bb2a9b6": _program(179921920, 204928,
        "2732be27bddcb96e4f57342f676110fe5c27d33a60ebf62ec1b159ce37f34b68",
        [25856, 54664, 86600, 114832, 143488, 166232, 193952]),
    "0x6c92ea5b8a3bf467": _program(187735488, 202240,
        "1d5bb17b449ed41d8db072de42511d0007ae1ddd94072180bae113f78771cfb6",
        [26176, 52256, 84384, 114064, 142928, 167120, 192112]),
    "0x87c0fa70076258a0": _program(222696640, 236608,
        "c653126f7f4af84f5a56b314627abf19f74d241793cd81a1fd2283c89cc65229",
        [28096, 58240, 94432, 129400, 162328, 191976, 221032]),
    "0xc0c99acdeb6bce07": _program(295831040, 186816,
        "a860d4c510ebaf1896d14eee3b59d769c2cf225ba212a2a5db8bbf2f9d018049",
        [26176, 52256, 80544, 106384, 131376, 151704, 176696]),
    "0xf3c4524650eca6f5": _program(353012224, 221184,
        "5bdd6870a8f968345ae8b13c9d269bc67a048eecf9d75e9c3fb1642fef842d95",
        [28096, 58240, 90584, 121704, 150760, 176544, 205600]),
    "0xfb8c5ec0882a9c43": _program(363521344, 195744,
        "2f155c4016596889981d4d21769aa3f6a0a2dec5e96bb11a6dad4aac636fb600",
        [25792, 50344, 80952, 110632, 137968, 162160, 185624]),
}

# Snow surface repeats come from snow_tile or snow_tile_01, separately
# from the .1875 prepass displacement coordinates.
_SNOW_25480438 = {
    "0x96eb0557e68fabdc": _program(244514112, 117104,
        "0d3c369638ba60f73f3dfcd8fd71ae1743ba93d78607c3377689cb5a099f6f1f",
        [18512, 39960, 62696, 84664, 105024]),
    "0x856baaff700e93ce": _program(222237504, 108256,
        "1f6da25b4c7cd9ee4e68476f0177a76212553885689658d2d3c104b749b7ee66",
        [18664, 38104, 59008, 79552, 97904]),
}


def apply_shading(layer, item, cfg, folder, report):
    """Apply verified UV and NAR conventions. Keep original source textures.

    Displacement B and A mask the three per-material grading groups. Those
    indices do not contain the per-frame asset_color_grading_lut matrices.
    """
    slot = str(layer["slot"])
    shading = item.get("shading") or {}
    base = shading.get("base_material")
    program = _SHADERS_25480438.get(base) if str(report.get("build")) == "25480438" else None
    if str(report.get("build")) == "25480438" and base in _SNOW_25480438 and item.get("snow"):
        program = dict(_SNOW_25480438[base], repeats_per_metre=item["snow"]["repeats_per_metre"])
    evidence = report.setdefault("terrain_shading", {
        "programs": {}, "warnings": {}, "asset_color_grading_applied": False,
        "sampling_variant_verified": False, "trample_and_wetness_captured": False,
    })
    if not program or item.get("minimap") or not item.get("verified"):
        warning = ("Unverified terrain shader or binding, retaining supplied UV settings "
                   f"(build={report.get('build')}, base={base})")
        evidence["warnings"][slot] = warning
        _LOG.warning("Layer %s: %s", slot, warning)
        item["tiling_verified"] = False
    else:
        evidence["programs"][base] = program
        if base in _SNOW_25480438:
            evidence["snow_subsurface_applied"] = False
        item.setdefault("projector_tiling", item["tiling"])
        # UE world Y mirrors Stingray Y. Flipping V cancels that reflection.
        # The shader negates tangent normal Y, so the UE green channel stays
        # unchanged. B is AO and roughness is 0.045 + 0.955 * saturate(A).
        params = dict(tiling=program["repeats_per_metre"], flip_v=True,
                      nar_roughness=True, tiling_verified=True)
        layer.update(params)
        item.update(params)
    report.setdefault("terrain_materials", {}).setdefault(slot, {}).update(item)
