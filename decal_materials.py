"""Bake the verified base color and opacity terms for packaged decal overrides."""

import logging
from pathlib import Path
import re
import struct
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from glb import write_png
from terrain_materials import _pattern, _resource, _run


_LOG = logging.getLogger(__name__)
_SCORCH = "0x927f068f06c591fe"
_STANDARD = "0xec555165044bb60a"
_BLOOD = "0x5d3301599a0e6f16"
_ATLAS = "0x037ba98bc7ac9111"
_POM_BLEND = "0xbb44ea174c658f52"
_SCALED_ATLAS = "0x5a3b962d319741f2"
_LINE = "0x3d6366f721edd623"
_MAPS = {
    _SCORCH: ("color_map",),
    _STANDARD: ("base_color_metal_map", "opacity_clip_map"),
    _BLOOD: ("blood_tiler", "blood_lut", "blood_scalar_field"),
    _ATLAS: ("color_map",),
    _POM_BLEND: ("color_map",),
    _SCALED_ATLAS: ("color_map",),
    _LINE: ("color_map",),
}
_PARAMS = {
    _SCORCH: ("tex_is_greyscale", "alpha_multiplier"),
    _STANDARD: ("base_color_opacity", "uv_offset", "uv_scale", "use_parallax"),
    _BLOOD: ("base_color_opacity", "scalar_field_cutoff", "second_opacity_min", "second_opacity_start",
             "second_opacity_influence", "tiling_factor", "dryness_amount"),
    _ATLAS: ("atlas_select", "Atlas_size_ratio", "selected_scale", "selected_offset"),
    _POM_BLEND: ("atlas_select", "Atlas_size_ratio", "luminosity_opacity", "depth"),
    _SCALED_ATLAS: ("atlas_select", "Atlas_size_ratio", "selected_scale", "selected_offset"),
    _LINE: ("use_normal_map", "use_normal_map_alpha", "alpha_multiplier"),
}


def _thin(name):
    return int(_resource(name)[:10], 16)


def _material(data):
    """Read the material's own usage and parameter tables, independent of filename."""
    if len(data) < 136 or struct.unpack_from("<I", data)[0] != 0x120:
        raise ValueError("Unsupported decal material header")
    base = f"0x{struct.unpack_from('<Q', data, 24)[0]:016x}"
    if base not in _MAPS:
        raise ValueError(f"Unrecognized decal shader {base}")
    n = struct.unpack_from("<I", data, 64)[0]
    count = struct.unpack_from("<I", data, 104)[0]
    size = struct.unpack_from("<I", data, 120)[0]
    start = 136 + n*12
    values = start + count*20
    if values + size > len(data):
        raise ValueError("Truncated decal material tables")
    usages = struct.unpack_from(f"<{n}I", data, 136)
    ids = struct.unpack_from(f"<{n}Q", data, 136 + n*4)
    maps = {}
    for name in _MAPS[base]:
        usage = _thin(name)
        if usages.count(usage) != 1 or not ids[usages.index(usage)]:
            raise ValueError(f"Missing or ambiguous {name}")
        maps[name] = f"0x{ids[usages.index(usage)]:016x}"

    keys = {_thin(name): name for name in _PARAMS[base]}
    params = {}
    for kind, _, key, offset, _ in struct.iter_unpack("<5I", data[start:values]):
        if key not in keys:
            continue
        name = keys[key]
        width = 2 if name in ("uv_offset", "uv_scale", "selected_scale", "selected_offset") else 1
        if kind != width - 1 or offset + 4*width > size or name in params:
            raise ValueError(f"Invalid {name} field")
        v = struct.unpack_from(f"<{width}f", data, values + offset)
        if not all(np.isfinite(v)):
            raise ValueError(f"Nonfinite {name}")
        params[name] = v[0] if width == 1 else v
    if len(params) != len(keys):
        raise ValueError("Missing decal parameters")
    return base, maps, params


def _bilinear(image, u, v, wrap=False):
    """Normalized UVs, with pixel centers at (i + .5) / size."""
    height, width = image.shape[:2]

    def axis(t, length):
        pos = t*length - .5
        first = np.floor(pos).astype(np.int32)
        weight = (pos - first).astype("f")
        if image.ndim == 3:
            weight = weight[..., None]
        if wrap:
            return first % length, (first + 1) % length, weight
        return first.clip(0, length - 1), (first + 1).clip(0, length - 1), weight

    x, xx, wx = axis(u, width)
    y, yy, wy = axis(v, height)
    return ((image[y, x]*(1-wx) + image[y, xx]*wx)*(1-wy)
            + (image[yy, x]*(1-wx) + image[yy, xx]*wx)*wy)


def _blood(field, tiler, lut, params):
    # PS 0x567fd812 and 0xde839103. Field R controls both opacity ramps.
    # G addresses the gradient rows; the gradient's alpha is not opacity.
    if (field.shape[2] < 2 or tiler.shape[2] < 2 or lut.shape != (2, 64, 4)
            or not 0 <= params["second_opacity_start"] < 1 or params["tiling_factor"] <= 0):
        raise ValueError("Unsupported blood decal layout")
    distance = field[..., 0].astype("f") / 255
    coverage = np.clip((distance - params["scalar_field_cutoff"])*20, 0, 1)
    start = params["second_opacity_start"]
    falloff = 1 - np.clip((distance - start) / (1-start), 0, 1)
    opacity = coverage * (1 + falloff * params["second_opacity_influence"] * (params["second_opacity_min"]-1))
    h, w = field.shape[:2]
    tile = params["tiling_factor"]
    u = (np.arange(w, dtype="f")[None, :] + .5) * (tile/w)
    v = (np.arange(h, dtype="f")[:, None] + .5) * (tile/h)
    detail = _bilinear(tiler[..., 1], u, v, wrap=True)
    # Static mip-zero approximation. The native DDS gradient is RGBA8_UNORM.
    tint = _bilinear(lut[..., :3], detail*(2/255)-1, .25 + field[..., 1]*(.5/255))
    linear = np.power(tint / 255, 1 + .33*params["dryness_amount"])
    rgb = np.where(linear <= .0031308, linear*12.92, 1.055*linear**(1/2.4) - .055)
    return rgb, opacity


def _atlas_tile(color, params):
    # PS 0x2e5cf419 / 0xdb0856fe: repeat U at select/4, V at
    # floor(select/4)/4. The ratio is a span in cells, not a tile count.
    select, span = params["atlas_select"], params["Atlas_size_ratio"]
    h, w = color.shape[:2]
    if (color.shape[2] != 4 or h % 4 or w % 4 or select not in range(16) or span not in range(1, 5)):
        raise ValueError("Unsupported decal atlas layout")
    row, col = divmod(int(select), 4)
    size = int(span)
    if row + size > 4 or col + size > 4:
        raise ValueError("Wrapped decal atlas selection")
    return color[row*(h//4):(row + size)*(h//4), col*(w//4):(col + size)*(w//4)]


def _scaled_atlas(color, params):
    """Bake repeated projected UVs into the clamped UE decal rectangle."""
    # PS 0x796b2a41 / 0xd45ea317. Offset precedes scale, and the
    # complete atlas wraps. Even an integer offset can shift the image.
    h, w = color.shape[:2]
    select, span = params["atlas_select"], params["Atlas_size_ratio"]
    sx, sy = params["selected_scale"]
    ox, oy = params["selected_offset"]
    if (color.shape[2] != 4 or w % 4 or h % 4 or select not in range(16)
            or span not in range(1, 5) or not (0 < sx <= 8 and 0 < sy <= 8)
            or not (abs(ox) <= 64 and abs(oy) <= 64)):
        raise ValueError("Unsupported repeated decal projection")

    # Round up at native texel density so the resulting UE texture gets
    # a mip chain, even for thin strips and fractional repeats.
    def size(length, scale):
        n = max(1, round(length * span * .25 * scale))
        return 1 << (n - 1).bit_length()

    width, height = size(w, sx), size(h, sy)
    if max(width, height) > 8192 or width * height > 1 << 24:
        raise ValueError("Oversized repeated decal projection")
    u = (np.arange(width, dtype="f")[None, :] + .5) / width
    v = (np.arange(height, dtype="f")[:, None] + .5) / height
    u = (u * (span * .25) + select * .25 + ox) * sx
    v = (v * (span * .25) + (select // 4) * .25 + oy) * sy
    # Follow the other color atlases' sRGB assumption. Filter RGB in
    # linear space and alpha independently, as in a texture sample.
    ramp = np.arange(256, dtype="f") / 255
    linear = np.where(ramp <= .04045, ramp / 12.92, ((ramp + .055) / 1.055)**2.4)
    source = np.empty(color.shape, dtype="f")
    source[..., :3] = linear[color[..., :3]]
    source[..., 3] = color[..., 3] / 255.
    result = np.empty((height, width, 4), dtype="u1")
    for start in range(0, height, 32):
        sample = _bilinear(source, u, v[start:start+32], wrap=True)
        rgb = sample[..., :3]
        sample[..., :3] = np.where(rgb <= .0031308, rgb*12.92, 1.055*rgb**(1/2.4) - .055)
        result[start:start+32] = np.rint(255 * np.clip(sample, 0, 1))
    return result


def _bake(base, images, params):
    """Return straight RGBA. UE decodes the RGB bytes as sRGB and alpha as linear."""
    notes = ["normal_and_surface_response_omitted"]
    if base == _SCORCH:
        # Instanced VS 0x8af808d4 supplies white. PS 0x4c87fcfa chooses
        # color_map.a when tex_is_greyscale is off. RGB is black for scorch_02.
        color = images["color_map"]
        if params["tex_is_greyscale"] != 0 or color.shape[2] != 4:
            raise ValueError("Unsupported scorch map")
        rgb, alpha = color[..., :3] / 255, color[..., 3] / 255
        strength = params["alpha_multiplier"]
        notes.append("angle_and_depth_fade_omitted")
    elif base == _LINE:
        # PS 0xa7b6ef46 / 0x60b9fe2e. Instanced VS 0xa1875855 supplies
        # white tint. Per-instance opacity can supersede the disk default.
        color = images["color_map"]
        if (color.shape[2] != 4 or params["use_normal_map"] != 0 or
                params["use_normal_map_alpha"] != 0 or params["alpha_multiplier"] != 1):
            raise ValueError("Unsupported line decal variant")
        notes += ["base_color_srgb_assumed", "angle_and_depth_fade_omitted",
                  "instance_opacity_default"]
        return color, notes
    elif base == _SCALED_ATLAS:
        notes += ["base_color_srgb_assumed", "wrapped_projection_mip_zero"]
        return _scaled_atlas(images["color_map"], params), notes
    elif base == _STANDARD:
        # PS 0x88208a26 / 0x66f89e15 uses the clip map's R independently
        # of base_color_metal_map.a, which contains metallic.
        if params["uv_offset"] != (0, 0) or params["uv_scale"] != (1, 1):
            raise ValueError("Unsupported decal UV override")
        color, mask = images["base_color_metal_map"], images["opacity_clip_map"]
        h, w = max(len(color), len(mask)), max(color.shape[1], mask.shape[1])
        rgb = Image.fromarray(color[..., :3]).resize((w, h), Image.Resampling.BILINEAR)
        alpha = Image.fromarray(mask[..., 0]).resize((w, h), Image.Resampling.BILINEAR)
        rgb, alpha = np.asarray(rgb) / 255, np.asarray(alpha) / 255
        strength = params["base_color_opacity"]
        notes.append("base_color_srgb_assumed")
        if params["use_parallax"]:
            notes.append("view_dependent_parallax_omitted")
    elif base == _BLOOD:
        rgb, alpha = _blood(images["blood_scalar_field"], images["blood_tiler"], images["blood_lut"], params)
        strength = params["base_color_opacity"]
        notes += ["tiler_mip_zero", "linear_clamped_gradient_assumed"]
    elif base in (_ATLAS, _POM_BLEND):
        tile = _atlas_tile(images["color_map"], params)
        rgb, alpha = tile[..., :3].astype("f") / 255, tile[..., 3].astype("f") / 255
        notes.append("base_color_srgb_assumed")
        if base == _ATLAS:
            # Integer offsets disappear under repeat addressing. The separate
            # normal_opacity affects the normal target only, not color.
            if params["selected_scale"] != (1, 1) or any(v % 1 for v in params["selected_offset"]):
                raise ValueError("Unsupported decal atlas UV override")
            strength = 1
        else:
            # PS 0xdb0856fe writes luminance rather than the colored source
            # and scales the color target's alpha by luminosity_opacity.
            linear = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055)**2.4)
            gray = linear @ np.array([.212, .715, .072], dtype="f")
            rgb = np.where(gray <= .0031308, gray*12.92, 1.055*gray**(1/2.4) - .055)[..., None]
            strength = params["luminosity_opacity"]
            if params["depth"]:
                notes.append("view_dependent_parallax_omitted")
    else:
        raise ValueError("Unsupported shader")
    rgba = np.empty((*alpha.shape, 4), dtype="u1")
    rgba[..., :3] = np.rint(255*np.clip(rgb, 0, 1))
    rgba[..., 3] = np.rint(255*np.clip(alpha*strength, 0, 1))
    return rgba, notes


def prepare_decals(cfg, folder, decals):
    """Return material ID -> UE decal inputs for verified and nonempty maps."""
    keys = {row["material"] for row in decals["bindings"] if row.get("slot") == "0x130f2a92"
            and re.fullmatch(r"0x[0-9a-f]{16}", row["material"])}
    if not keys:
        return {}
    materials, paths, result = {}, {}, {}
    with TemporaryDirectory() as tmp:
        out = Path(tmp)
        _run(cfg["game"], cfg["filediver"], out, "material", _pattern(keys),
             "--material-format", "raw", "--raw-format", "main")
        for path in out.rglob("*.material.main"):
            key = _resource(path.relative_to(out).as_posix().removesuffix(".material.main"))
            if key not in keys:
                continue
            try:
                materials[key] = _material(path.read_bytes())
            except ValueError as exc:
                _LOG.warning("Skipping decal %s: %s", key, exc)
        ids = {ref for _, maps, _ in materials.values() for ref in maps.values()}
        if not ids:
            return {}
        _run(cfg["game"], cfg["filediver"], out, "texture", _pattern(ids), "--texture-format", "png")
        for path in out.rglob("*.png"):
            paths[_resource(path.relative_to(out).as_posix().removesuffix(".png"))] = path
        for key, (base, maps, params) in materials.items():
            try:
                images = {}
                for name, ref in maps.items():
                    with Image.open(paths[ref]) as im:
                        if im.mode not in ("RGB", "RGBA", "L"):
                            raise ValueError(f"Unsupported {name} mode")
                        images[name] = np.asarray(im.convert("RGB") if im.mode == "L" else im)
                rgba, notes = _bake(base, images, params)
                if not rgba[..., 3].any():
                    _LOG.info("Decal %s has zero coverage", key)
                    continue
                result[key] = dict(key="M_Decal_" + key[2:], albedo=write_png(rgba, Path(folder)),
                                   color=[1, 1, 1], opacity=1.0, approximate=True,
                                   base_material=base, textures=maps, limitations=notes)
            except (OSError, KeyError, ValueError) as exc:
                _LOG.warning("Skipping decal %s: %s", key, exc)
    return result
