"""Static SpeedTree atlas decoding for shaders verified in local missions."""

import numpy as np


# Group by matching pixel shader bytecode, not resource names or sampler names.
# In particular the spore cluster uses the bush PS despite "scatter" in its name.
_SCATTER = {  # PS 0xd622685d
    "0xc0805d208adddec5", "0x932a529f69533fd2", "0x6bce0ae1de964e30", "0xf69a0c572abbf487",
    "0xf61dd4a7a918d02c", "0xfe4a470826cdbd65",  # grassland bush atlas and bark
    "0x538664a93823ec62", "0x777989c6378ab295",  # dry branches, ground clovers
    "0xf5332944fc830c00", "0x45efda5a903e6e8e",  # red grass, primordial coral
    "0x5d9cea2ac2211853",  # bug cluster
}
_BUSH = {
    # PS 0xcd8099aa
    "0x1fa306b6eec6f68f", "0x1717af61077dedfd",  # heather and pine atlases
    "0xe2fe87c6bae113a1", "0x6163ebc13383a1fa",  # spore cluster, bug goo
    # PS 0xa6fcf827
    "0x6a455be89d1f98b4", "0x2875c594059a0cec",  # heather and pine bark
}
_PEBBLE = {"0xa475eab91492a3eb", "0x2175d89f335fad99", "0x78ad54fd30d7f4ae"}  # PS 0x0802c350


def _orm(pixels, strength):
    """Undo Filediver's interpretation of SRASM alpha as metallic."""
    # Filediver v0.7.74 stores the original B, G, A bytes as R, G, B.
    # The shader uses the upper six alpha bits for subsurface intensity.
    data = np.empty((*pixels.shape[:2], 4), dtype=np.uint8)
    data[:, :, :2] = pixels[:, :, :2]
    data[:, :, 2] = 0
    subsurface = (pixels[:, :, 2] >> 2) * (strength / 63.)
    data[:, :, 3] = np.rint(255 * np.clip(subsurface, 0, 1)).astype(np.uint8)
    return data


def _normal(pixels, intensity, flip_x):
    """Decode the source hemispherical octahedral map into UE tangent normals."""
    # Filediver preserves R and inverts G. The game's XY after the inverse
    # 45-degree rotation are therefore (R-G, R+G-1) in Filediver UNORM.
    rg = pixels[:, :, :2].astype(np.float32) / 255
    x, y = rg[:, :, 0] - rg[:, :, 1], rg[:, :, 0] + rg[:, :, 1] - 1
    z = np.maximum(0, 1 - np.abs(x) - np.abs(y))
    # Only the scatter foliage shader negates local X before the TBN transform.
    xyz = np.stack(((-intensity if flip_x else intensity) * x, intensity * y, z), axis=2)
    length = np.linalg.norm(xyz, axis=2, keepdims=True)
    xyz /= np.maximum(length, 1e-8)
    xyz[:, :, 2] = np.where(length[:, :, 0] > 1e-8, xyz[:, :, 2], 1)
    return np.rint(np.clip(xyz * 127.5 + 127.5, 0, 255)).astype(np.uint8)


def apply_speedtree(model, rec, extra, directory):
    """Patch a verified GLB SpeedTree material before computing the UE key."""
    from glb import write_png
    from terrain_materials import _resource

    name = extra.get("filediver_material_name")
    if not name or not rec.get("normal") or not rec.get("orm") or not rec.get("ao"):
        return False
    material = _resource(name)
    if material not in _SCATTER | _BUSH | _PEBBLE:
        return False
    if not all(type(extra.get(k)) is int for k in ("tex1", "tex2")):
        return False
    if extra.get("normal_pull_up", [0]) != [0]:
        return False
    strength = extra.get("ss_intensity_mult", [1])[0]
    intensity = extra.get("normal_intensity", [1])[0]
    normal = model._read_image(extra["tex1"])
    orm = model._read_image(extra["tex2"])
    if any(a.ndim != 3 or a.shape[2] < 3 or a.dtype != np.uint8 for a in (normal, orm)):
        return False
    packed = _orm(orm, strength)
    decoded = _normal(normal, intensity, material in _SCATTER)
    rec.update(orm=write_png(packed, directory), normal=write_png(decoded, directory),
               metallic=0, source="speedtree_srasm", approximate=True)
    if material not in _PEBBLE and rec.get("two_sided") and np.any(packed[:, :, 3]):
        rec["foliage_ss"] = True
    return True
