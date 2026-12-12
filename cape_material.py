"""Default fabric values for the observed standard medium cape material."""

import numpy as np


_MATERIAL = "content/fac_helldivers/capes/materials/m_standard_medium_cape"
_IMAGES = {
    "material_lut": "0xa52382a8e96628da",
    "id_masks_array": "0x9c5191fb9eea4bf7",
    "base_data": "0x92a291fe4a66fca9",
    "cape_scalar_fields": "0xd1114c147542963a",
    "cape_gradient": "0xf37a4e756300ab32",
}


def apply_cape(model, rec, extra, directory):
    """Use the selected LUT swatch only for the uncustomized placeholder maps."""
    from glb import write_png

    if (extra.get("filediver_material_name") != _MATERIAL or "albedo" in rec
            or extra.get("palette_slot") != [0] or "base_color" in extra):
        return False
    textures, images = model.doc.get("textures", []), model.doc.get("images", [])
    for key, name in _IMAGES.items():
        index = extra.get(key)
        if type(index) is not int or not 0 <= index < len(textures):
            return False
        source = textures[index].get("source")
        if type(source) is not int or not 0 <= source < len(images) or images[source].get("name") != name:
            return False
    masks = model._read_image(extra["id_masks_array"])
    lut = model._read_image(extra["material_lut"])
    fields = model._read_image(extra["cape_scalar_fields"])
    gradient = model._read_image(extra["cape_gradient"])
    if (masks.shape != (1, 1, 3) or not np.all(masks == 255)
            or fields.shape != (4, 4, 3) or fields.any()
            or gradient.shape != (1, 1, 4) or gradient.any()
            or lut.shape != (5, 23, 4) or lut.dtype != np.uint8
            or not np.array_equal(lut[0, 0], [60, 60, 60, 255])):
        return False
    # The RGB placeholder has no layer-selection alpha. Preserve the LUT's
    # sRGB bytes for UE. Dynamic insignia, wear and tearing remain unknown.
    if "normal" not in rec:
        rec["normal"] = model.texture(extra["base_data"], directory)
    rec.update(albedo=write_png(lut[:1, :1], directory), source="cape_lut_base", approximate=True)
    return True
