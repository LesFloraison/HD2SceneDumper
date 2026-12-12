"""Static world-projected pattern and surface layers used by the platform kit."""

from pathlib import Path

from PIL import Image


_SURFACE = "0x97ee41341417ad13"
_SIDE = "0xc26474849ec3ac17"
_TOP = "0xd4436dd934a3ca1c"
_PATTERN = {_SIDE: "0xcb392a9d4a514c7f", _TOP: "0xa67fb3d865259796"}

# Guard the constants in PlatformProjection.inl against unverified overrides.
_COMMON = dict(material_surface=[0], pattern_tiling=[.25], surface_tiling=[.125],
               pattern_value_tint=[-.2], base_roughness=[.75], wetness=[0])
_PARAMS = {
    _SIDE: dict(base_color=[.1608, .1451, .1255], secondary_color=[.2392, .2196, .2157],
                tertiary_color=[.0784, .0784, .0784], roughness_pattern=[.25], roughness_surface=[.25]),
    _TOP: dict(base_color=[.10980392, .101960786, .09019608], secondary_color=[.21176471, .19215687, .1882353],
               tertiary_color=[0, 0, 0], roughness_pattern=[.5], roughness_surface=[.5]),
}


def _image_id(model, index):
    textures, images = model.doc.get("textures", []), model.doc.get("images", [])
    if type(index) is int and 0 <= index < len(textures):
        source = textures[index].get("source")
        if type(source) is int and 0 <= source < len(images):
            return images[source].get("name")


def apply_platform(model, rec, extra, directory):
    """Attach linear data textures for the verified platform projection shader."""
    material = extra.get("filediver_material_name")
    if "albedo" in rec or material not in _PARAMS:
        return False
    if any(extra.get(k) != v for k, v in (_COMMON | _PARAMS[material]).items()):
        return False
    if (_image_id(model, extra.get("pattern_data")) != _PATTERN[material]
            or _image_id(model, extra.get("surface_data_array")) != _SURFACE):
        return False

    # PS 0x7cf2e6ec uses the raw zero-based material_surface. Filediver
    # stores array slices vertically, with slice 0 in the upper square.
    directory = Path(directory)
    surface = directory / f"platform_surface_{_SURFACE}_0.png"
    if not surface.is_file():
        stack = model._read_image(extra["surface_data_array"])
        if stack.ndim != 3 or stack.shape[2] != 4 or stack.shape[0] != 2 * stack.shape[1]:
            return False
        Image.fromarray(stack[:stack.shape[1]]).save(surface, compress_level=1)
    pattern = model.texture(extra["pattern_data"], directory)
    with Image.open(pattern) as image:
        if image.mode != "RGBA" or image.height != image.width:
            return False
    # Albedo is procedural. Neither packed data texture is an sRGB color map.
    rec.update(source="platform_pattern", approximate=True, metallic=0, roughness=extra["base_roughness"][0],
               color=[*extra["base_color"], 1],
               platform=dict(pattern=pattern, surface=str(surface), side=material == _SIDE))
    return True
