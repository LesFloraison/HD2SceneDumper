"""Filediver GLB 2.0 to the compact, local UE commandlet interchange format."""

import hashlib
import io
import json
import re
import shutil
import struct
from pathlib import Path

import numpy as np
from PIL import Image

# Filediver v0.7.74 --model-no-bones leaves unit vertices Z-up, but converts
# SpeedTree vertex data to glTF Y-up. Each basis has determinant -1.
BASIS = {"unit": np.diag([1., -1., 1.]), "speedtree": np.eye(3)[[0, 2, 1]]}
TYPES = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/vnd-ms.dds": ".dds"}
SHARED_IMAGE = re.compile(r"images/[0-9a-f]{32}\.(?:png|jpg|dds)")
# These materials share the same opaque sampler name but use different channels.
FENCE_SDF = "0x92597fc144778a38"  # art_shared/textures/fence_01_sdf
WALL_NAC = {"0x2a02290a0cda5cd7", "0xc49a8252539ca3c7"}  # big_wall_kit, se_wall_medium_set


def local_matrix(node):
    if "matrix" in node:
        return np.array(node["matrix"], dtype=float).reshape(4, 4).T
    x, y, z, w = node.get("rotation", (0, 0, 0, 1))
    m = np.eye(4)
    m[:3, :3] = np.array([
        [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
        [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
        [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]
    ]) * node.get("scale", (1, 1, 1))
    m[:3, 3] = node.get("translation", (0, 0, 0))
    return m


def normalize(rows):
    return rows / np.maximum(np.linalg.norm(rows, axis=-1, keepdims=True), 1e-10)


def fence_uv(uv, params):
    # fence_01 VS 0x57fc9271. The optional branch uses two dot products
    # against (-s, s) and (s, s) with s = sign(rotation_45deg)/sqrt(2).
    uv = uv * params["size"] + params["offset"]
    rotation = params["rotation"]
    if 2 * rotation * rotation > 1e-6:
        u, v = uv.T
        uv = np.column_stack((v-u, u+v)) * np.copysign(2**-0.5, rotation)
    return uv


def write_png(pixels, directory):
    payload = io.BytesIO()
    Image.fromarray(pixels).save(payload, format="PNG", compress_level=1)
    data = payload.getvalue()
    path = directory / (hashlib.sha256(data).hexdigest()[:32] + ".png")
    if not path.exists():
        path.write_bytes(data)
    return str(path)


def palette_albedo(lut, masks):
    """Base layer from the bundled HD2 shader's slot masks, excluding wear and decals."""
    if lut.shape[1] != 23 or not 1 <= len(lut) <= 8 or masks.shape[2] != 4:
        raise ValueError("Unsupported HD2 palette layout")
    # Slot 1 is the background. GBA select slots 2..4, then the vertically
    # stacked second texture's RGBA selects slots 5..8. Later layers win.
    if masks.shape[0] == masks.shape[1] * 2:
        a, b = np.split(masks, 2)
        channels = [*a.transpose(2, 0, 1)[1:], *b.transpose(2, 0, 1)]
    else:
        channels = masks.transpose(2, 0, 1)[1:]
    indices = np.zeros(channels[0].shape, dtype="u1")
    for slot, channel in enumerate(channels[:len(lut)-1], 1):
        indices[channel >= 127] = slot  # shader threshold 0.496
    return lut[indices, 0, :3]


class Model:
    def __init__(self, path):
        self.path = path
        raw = path.read_bytes()
        if len(raw) < 28:
            raise ValueError("Truncated GLB")
        magic, version, length, size, tag = struct.unpack_from("<4sIII4s", raw)
        if size > len(raw) - 28 or (magic, version, length, tag) != (b"glTF", 2, len(raw), b"JSON"):
            raise ValueError("Bad GLB header")
        self.doc = json.loads(raw[20:20+size])
        n, tag = struct.unpack_from("<I4s", raw, 20+size)
        self.bin = memoryview(raw)[28+size:]
        if tag != b"BIN\0" or n != len(self.bin):
            raise ValueError("Invalid GLB payload")

    def view(self, index):
        bv = self.doc["bufferViews"][index]
        if bv.get("buffer", 0):
            raise ValueError("External buffers unsupported")
        offset = bv.get("byteOffset", 0)
        if offset < 0 or bv["byteLength"] < 0 or offset + bv["byteLength"] > len(self.bin):
            raise ValueError("GLB view outside buffer")
        return self.bin[offset:offset+bv["byteLength"]]

    def array(self, index):
        a = self.doc["accessors"][index]
        if "sparse" in a:
            raise ValueError("Unsupported sparse accessor")
        size = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
        dtype = np.dtype(TYPES[a["componentType"]])
        view = a["bufferView"]
        stride = self.doc["bufferViews"][view].get("byteStride", size * dtype.itemsize)
        result = np.ndarray((a["count"], size), dtype=dtype, buffer=self.view(view),
                            offset=a.get("byteOffset", 0), strides=(stride, dtype.itemsize))
        if a.get("normalized", False):
            return np.maximum(result.astype("f") / np.iinfo(dtype).max, -1.)
        return result

    def texture(self, index, directory):
        bound = getattr(self, "_bound_images", {}).get(index)
        if bound is not None:
            path = directory / bound.name
            if not path.exists():
                shutil.copyfile(bound, path)
            return str(path)
        image = self.doc["images"][self.doc["textures"][index]["source"]]
        if "uri" in image:
            # Only the local content-addressed cache populated by compact_model.
            if not SHARED_IMAGE.fullmatch(image["uri"]):
                raise ValueError("Unsupported external GLB image")
            source = self.path.parent / image["uri"]
            path = directory / source.name
            if not path.exists():
                shutil.copyfile(source, path)
            return str(path)
        data = self.view(image["bufferView"])
        ext = IMAGE_TYPES[image["mimeType"]]
        path = directory / (hashlib.sha256(data).hexdigest()[:32] + ext)
        if not path.exists():
            path.write_bytes(data)
        return str(path)

    def _read_image(self, index):
        bound = getattr(self, "_bound_images", {}).get(index)
        if bound is not None:
            with Image.open(bound) as img:
                return np.asarray(img)
        image = self.doc["images"][self.doc["textures"][index]["source"]]
        if "uri" in image:
            if not SHARED_IMAGE.fullmatch(image["uri"]):
                raise ValueError("Unsupported external GLB image")
            src = self.path.parent / image["uri"]
        else:
            src = io.BytesIO(self.view(image["bufferView"]))
        with Image.open(src) as img:
            return np.asarray(img)

    def _palette(self, extra, directory):
        lut = self._read_image(extra["material_lut"])
        masks = self._read_image(extra["id_masks_array"])
        if lut.ndim != 3 or masks.ndim != 3:
            return None
        try:
            color = palette_albedo(lut, masks)
        except ValueError:
            return None
        return write_png(color, directory)

    def _custom_surface(self, rec, pbr, extra, directory):
        """Static base terms for shaders absent from Filediver's glTF PBR block."""
        index = extra.get("texture_map_319d3bb5")
        image = (self.doc["images"][self.doc["textures"][index]["source"]].get("name")
                 if type(index) is int else None)
        if image == FENCE_SDF and all(isinstance(extra.get(k), list) and len(extra[k]) >= n for k, n in
                                      (("fence_size", 2), ("fence_offset", 2), ("rotation_45deg", 1),
                                       ("color", 3), ("thickness", 1))):
            # fence_01 PS 0x4d8e29a7 discards SDF.r < 1 - thickness.
            # Store the linear distance in alpha so UE's sRGB decode skips it.
            # View-dependent parallax, normal derivatives and wetness are omitted.
            pixels = self._read_image(index)
            rgba = np.full((*pixels.shape[:2], 4), 255, dtype="u1")
            rgba[:, :, 3] = pixels if pixels.ndim == 2 else pixels[:, :, 0]
            rec.update(source="fence_sdf", approximate=True, albedo=write_png(rgba, directory),
                       masked=True, two_sided=True, cutoff=1 - extra["thickness"][0],
                       fence_uv=dict(size=extra["fence_size"][:2], offset=extra["fence_offset"][:2],
                                     rotation=extra["rotation_45deg"][0]))
            if "baseColorFactor" not in pbr:
                rec["color"] = [*extra["color"][:3], 1]
        elif "baseColorFactor" not in pbr:
            for key in ("concrete_basecolor", "albedo_color", "albedo"):
                value = extra.get(key)
                if isinstance(value, list) and len(value) >= 3:
                    rec.update(source=key, color=[*value[:3], 1], approximate=True)
                    break
        if image in WALL_NAC and "normal" not in rec:
            # UE normal compression keeps RG (normal XY), ignoring AO & curvature.
            rec.update(normal=self.texture(index, directory), approximate=True)
        for key, names in (("roughness", ("roughness", "base_roughness")),
                           ("metallic", ("metallic", "metalness"))):
            if key + "Factor" in pbr:
                continue
            for name in names:
                value = extra.get(name)
                if isinstance(value, list) and len(value) == 1:
                    rec[key] = value[0]
                    break
        # Fixed-color lamps use emissive_intensity.x. Keep UV-driven, animated
        # and masked emitters out of this approximation.
        rgb, strength = extra.get("emissive_color"), extra.get("emissive_intensity")
        if (rec["source"] in ("albedo_color", "albedo") and isinstance(rgb, list) and len(rgb) >= 3
                and isinstance(strength, list) and strength and strength[0] > 0
                and not any(strength[1:]) and extra.get("emissive_on", [1]) == [1]
                and not any(any(extra.get(k, [])) for k in
                            ("use_uv_for_coloring", "pulse_intensity", "glitch_intensity"))):
            rec["emissive"] = [c * strength[0] for c in rgb[:3]]

    def _rock(self, rec, extra, directory, rocks, grades=None):
        def image_id(key):
            tex = self.doc["textures"][extra[key]]
            return self.doc["images"][tex["source"]].get("name")
        vista = all(type(extra.get(k)) is int for k in ("base_normal_ao", "ground_albedo", "ground_nar",
                                                       "vista_detail_albedo", "vista_detail_nar"))
        base = "base_normal_ao" if vista else "base_normal_ao_dirt"
        if not all(type(extra.get(k)) is int for k in ("triplanar_detail_albedo", "triplanar_detail_data",
                                                       "detail_mask_", base)):
            return
        ids = image_id("triplanar_detail_albedo"), image_id("triplanar_detail_data")
        placeholders = ids == ("0x97d390d15d499b0c", "0xcdf23c25ccab7a90")
        replacement = rec.get("material_override")
        if placeholders or (replacement and rocks):
            if not rocks:
                rec["unresolved_rock"] = True
                return
            from terrain_materials import _resource
            h = _resource(extra.get("filediver_material_name", ""))
            if replacement:
                # A full replacement GLB already has its own constants. Keep
                # the original ID for provenance and the snow-cover branch.
                rec["rock_override_material"] = replacement["source"]
                params = {} if placeholders else dict(rock_textures=dict(
                    albedo=_resource(ids[0]), normal=_resource(ids[1])))
            else:
                params = rocks["params"].get(h,{})
                if params:
                    rec["rock_override_material"] = h
                    extra = extra | params
            arrays = rocks["material_arrays"](params).copy()
            rec["planet_override"] = True
        else:
            from rock_materials import slices
            try:
                arrays = dict(albedo=slices(rec["albedo"],directory),
                              normal=slices(self.texture(extra["triplanar_detail_data"],directory),directory))
            except (ValueError, OSError):
                return
        arrays["base"] = self.texture(extra[base], directory)
        arrays["mask"] = self.texture(extra["detail_mask_"], directory)
        arrays["tiler"] = extra.get("triplanar_detail_tiler", rec.pop("tiler"))
        if not vista and rec.get("rock_override_material"):
            from asset_grading import bind_grade
            bind_grade(arrays, grades, extra, "grading_secondary_group_id")
            if rocks.get("snow"):
                from arctic_weather import bind_cover
                bind_cover(arrays, extra, rocks["snow"])
        for param, default in (("triplanar_mask_sharpen",8),("base_normal_intensity",1),
                               ("triplanar_normal_intensity",1),("triplanar_vertex_normal_lerp",.5),
                               ("base_ao_intensity",1),("tiler_ao_intensity",1),("albedo_intensity",1)):
            arrays[param] = extra.get(param,[default])[0]
        if vista:
            arrays["tiler"] = [extra.get("triplanar_tiling", [1])[0]] * 3
            arrays["albedo_intensity"] = extra.get("albedo_intensity_rock", [1])[0]
            arrays["vista"] = {key:self.texture(extra[key],directory) for key in
                               ("ground_albedo", "ground_nar", "vista_detail_albedo", "vista_detail_nar")}
            for key in ("tiling_ground","tiling_vista_detail","albedo_intensity_ground",
                        "albedo_intensity_vista_detail","normal_intensity_ground",
                        "normal_intensity_vista_detail","overlay_mask_amount"):
                arrays["vista"][key] = extra.get(key,[1])[0]
        rec.update(rock=arrays, albedo=arrays["albedo"][0], source="vista" if vista else "rock_array")

    def material(self, idx, directory, rocks=None, *, speedtree=None, redirects=None, grades=None, weathering=None,
                 foliage_cache=None):
        m = self.doc["materials"][idx] if idx is not None else {}
        pbr, extra = m.get("pbrMetallicRoughness", {}), m.get("extras", {})
        color = pbr.get("baseColorFactor")
        if color is None:
            base = extra.get("base_color")
            color = [*base[:3], 1] if isinstance(base, list) and len(base) >= 3 else [1, 1, 1, 1]
        rec = dict(color=color, name=m.get("name", ""), masked=m.get("alphaMode") == "MASK",
                   cutoff=m.get("alphaCutoff", 0.5), two_sided=m.get("doubleSided", False),
                   metallic=pbr.get("metallicFactor", 0), roughness=pbr.get("roughnessFactor", 0.75),
                   ao=False, source="constant")
        if redirects:
            rec.update(redirects)
        for key, ref in (("albedo", pbr.get("baseColorTexture")), ("normal", m.get("normalTexture")),
                         ("orm", pbr.get("metallicRoughnessTexture"))):
            if ref is not None:
                rec[key] = self.texture(ref["index"], directory)
                if key == "albedo":
                    rec["source"] = "pbr"
                if key == "orm":
                    rec["ao"] = ref["index"] == m.get("occlusionTexture", {}).get("index")
        if "albedo" not in rec:
            for name in ("albedo", "albedo_tex", "base_color", "diffuse", "triplanar_detail_albedo",
                         "detail_albedo", "albedo_blend_tex", "albedo_0", "tex0"):
                if isinstance(extra.get(name), int):
                    rec["albedo"] = self.texture(extra[name], directory)
                    rec["source"] = name
                    break
        if rec["source"] == "triplanar_detail_albedo":
            rec["tiler"] = extra.get("triplanar_detail_tiler", [1] * 3)
            rec["approximate"] = True
            self._rock(rec, extra, directory, rocks, grades)
        if "albedo" not in rec and "baseColorFactor" not in pbr and "cape_lut" in extra:
            from cape_material import apply_cape
            apply_cape(self, rec, extra, directory)
        if "albedo" not in rec and all(type(extra.get(k)) is int
                                       for k in ("material_lut", "id_masks_array")):
            albedo = self._palette(extra, directory)
            if albedo:
                rec.update(albedo=albedo, source="material_lut_base", approximate=True)
                if "normal" not in rec and type(extra.get("base_data")) is int:
                    rec["normal"] = self.texture(extra["base_data"], directory)
        if "albedo" not in rec:
            from colony_materials import apply_colony
            from platform_materials import apply_platform
            from illuminate_materials import apply_illuminate
            if (not apply_colony(self, rec, extra, directory) and not apply_platform(self, rec, extra, directory)
                    and not apply_illuminate(self, rec, extra, directory)):
                self._custom_surface(rec, pbr, extra, directory)
        if speedtree is None:
            speedtree = self.path.name.endswith(".speedtree.glb")
        # Destructible foliage is exported as a unit. Select the decoder
        # from the final material, including planet-specific substitutions.
        has_srasm_slots = ("tex2" in extra
                           and extra["tex2"] == pbr.get("metallicRoughnessTexture", {}).get("index")
                           and extra.get("tex1") == m.get("normalTexture", {}).get("index")
                           and ("tex0" not in extra or extra["tex0"] == pbr.get("baseColorTexture", {}).get("index")))
        if has_srasm_slots or (speedtree and "tex2" not in extra):  # snow has no texture atlas
            from speedtree_materials import apply_speedtree
            apply_speedtree(self, rec, extra, directory, grades=grades, decoded_maps=foliage_cache)
        if not speedtree:
            from lighting import apply_sky
            apply_sky(rec, extra)
        if "platform" in rec and rocks and rocks.get("weather"):
            from arctic_weather import bind_cover
            bind_cover(rec["platform"], extra, rocks["weather"], platform=True)
        if "emissive_f_stop_10_intensity_map" in extra:
            self._lamp(rec, extra, directory)
        if weathering:
            weathering.bind(rec, extra, grades)
        rec["key"] = "M_" + hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()[:24]
        return rec

    def _lamp(self, rec, extra, directory):
        # PS 0x65fef780, linear RGB with no bit mask or projected coordinates.
        from platform_materials import _image_id
        from terrain_materials import _resource
        lamps = {"0xd4f948e08d514078": "0xe1a06f51bcf1f84b", "0x7200fdc250137eef": "0x3ea31182d007bec7"}
        key = _resource(extra.get("filediver_material_name", ""))
        index = extra["emissive_f_stop_10_intensity_map"]
        strength = extra.get("temporary_emissive_remap_range")
        if (key in lamps and _image_id(self, index) == lamps[key] and extra.get("tiling") == [1, 1]
                and extra.get("bitmask_toggle_enabled") == [0] and extra.get("use_world_space_coords") == [0]
                and isinstance(strength, list) and len(strength) == 1 and type(strength[0]) in (float, int)
                and 0 < strength[0] <= 1024):
            rec.update(emissive=strength * 3, emissive_map=self.texture(index, directory), approximate=True)

    def parts(self, kind):
        def visit(index, parent, trail):
            if index in trail:
                raise ValueError("Cyclic GLB node tree")
            node = self.doc["nodes"][index]
            world = parent @ local_matrix(node)
            if "mesh" in node:
                for p in self.doc["meshes"][node["mesh"]]["primitives"]:
                    if p.get("mode", 4) == 4 and "POSITION" in p["attributes"]:
                        yield node.get("name", ""), p, world
            for child in node.get("children", []):
                yield from visit(child, world, trail | {index})

        basis = np.eye(4)
        basis[:3, :3] = BASIS[kind]
        roots = self.doc["scenes"][self.doc.get("scene", 0)]["nodes"]
        parts, best = [], {}
        for root in roots:
            for name, p, world in visit(root, basis, set()):
                if "material" in p:
                    mat = self.doc["materials"][p["material"]]
                    path = mat.get("extras", {}).get("filediver_material_name", "")
                    if path.rsplit("/", 1)[-1] in {"m_collision", "m_shadow"}:
                        continue
                match = re.fullmatch(r"(.+?)_lod_?(\d+)", name.lower())
                base, lod = (match[1], int(match[2])) if match else (name.lower(), 0)
                best[base] = min(lod, best.get(base, lod))
                parts.append((name, p, world, base, lod))
        for name, p, world, base, lod in parts:
            if lod > best[base]:
                continue
            # Some shadow nodes have a custom shader. Only suppress these names
            # when a separate visible counterpart actually exists in this unit.
            shadow = re.fullmatch(r"(.+?)_shadow(?:_?mesh)?", base)
            if shadow and shadow[1] in best:
                continue
            yield name, p, world


def compact_model(source: Path, target: Path):
    """Write a GLB with the same accessors and images but no unused group data.

    Filediver can serialize the full geometry group for each individual prop.
    Gather only the referenced rows, preserving raw integer/float representations.
    Share byte-identical images via glTF external image URIs relative to the GLB.
    """
    model = Model(source)
    doc = model.doc
    if doc.get("skins") or doc.get("animations") or len(doc["buffers"]) != 1:
        raise ValueError("Only static Filediver GLBs can be compacted")
    views, binary = [], bytearray()
    for a in doc["accessors"]:
        if "sparse" in a or a["count"] <= 0:
            raise ValueError("Sparse or empty accessor")
        channels = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
        width = np.dtype(TYPES[a["componentType"]]).itemsize * channels
        view = doc["bufferViews"][a["bufferView"]]
        stride = view.get("byteStride", width)
        rows = np.ndarray((a["count"], width), dtype="u1", buffer=model.view(a["bufferView"]),
                          offset=a.get("byteOffset", 0), strides=(stride, 1))
        new_view = dict(buffer=0, byteOffset=len(binary))
        if "target" in view:
            new_view["target"] = view["target"]
        if view.get("target") == 34962 and width % 4:
            new_view["byteStride"] = width + (-width % 4)
            rows = np.pad(rows, ((0, 0), (0, -width % 4)))
        new_view["byteLength"] = rows.nbytes
        binary.extend(rows.tobytes())
        binary.extend(bytes(-len(binary) % 4))
        a["bufferView"] = len(views)
        a.pop("byteOffset", None)
        views.append(new_view)
    for image in doc.get("images", []):
        payload = model.view(image.pop("bufferView"))
        filename = hashlib.sha256(payload).hexdigest()[:32] + IMAGE_TYPES[image["mimeType"]]
        image["uri"] = "images/" + filename
        path = target.parent / image["uri"]
        if not path.exists() or path.stat().st_size != len(payload):
            path.parent.mkdir(exist_ok=True)
            temp = source.parent / (filename + ".tmp")
            temp.write_bytes(payload)
            temp.replace(path)
    doc["bufferViews"] = views
    doc["buffers"] = [{"byteLength": len(binary)}]
    body = json.dumps(doc, separators=(",", ":")).encode()
    body += b" " * (-len(body) % 4)
    temp = source.with_suffix(".compact")
    with temp.open("wb") as f:
        f.write(struct.pack("<4sIII4s", b"glTF", 2, 28 + len(body) + len(binary), len(body), b"JSON"))
        f.write(body)
        f.write(struct.pack("<I4s", len(binary), b"BIN\0"))
        f.write(binary)
    temp.replace(target)


def convert_model(path: Path, kind: str, key: str, folder: Path, rocks=None, *,
                  model=None, part_names=None, planet=None, grades=None, weathering=None, foliage_cache=None):
    from mesh_tangents import tangents
    if model is None:
        model = Model(path)
    materials, verts, tris, names, slots = [], [], [], [], {}
    attributes, tangent_stats = [], {}
    parts = [p for p in model.parts(kind) if part_names is None or p[0] in part_names]
    uv_count = max([1] + [i+1 for _, p, _ in parts for i in range(1, 4)
                          if f"TEXCOORD_{i}" in p["attributes"]])
    has_colors = any("COLOR_0" in p["attributes"] for _, p, _ in parts)
    offset = 0
    repaired_uv_vertices = 0
    for name, primitive, world in parts:
        mat = primitive.get("material")
        a = primitive["attributes"]
        pos = model.array(a["POSITION"]).astype(float)
        if not len(pos):
            continue
        faces = (model.array(primitive["indices"]).ravel() if "indices" in primitive
                 else np.arange(len(pos))).astype(np.int64).reshape(-1, 3)
        faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) &
                      (faces[:, 0] != faces[:, 2])]
        if not len(faces):
            continue
        if faces.max() >= len(pos) or faces.min() < 0:
            raise ValueError("Index outside vertex buffer")
        # Submeshes often share an accessor for a much larger mesh. Unused
        # vertices otherwise bloat the import and can skew calculated bounds.
        used, remap = np.unique(faces, return_inverse=True)
        pos = pos[used]
        faces = remap.reshape(-1, 3)
        if mat not in slots:
            slots[mat] = len(materials)
            options = {}
            if grades:
                options["grades"] = grades
            if weathering:
                options["weathering"] = weathering
            if foliage_cache is not None:
                options["foliage_cache"] = foliage_cache
            materials.append(planet.material(model, mat, folder, rocks, kind, **options) if planet and mat is not None
                             else model.material(mat, folder, rocks, **options))
        slot = slots[mat]
        xyz = (pos @ world[:3, :3].T + world[:3, 3]) * 100
        normals = (model.array(a["NORMAL"])[used] @ np.linalg.inv(world[:3, :3])
                   if "NORMAL" in a else np.zeros_like(xyz))
        # UE faces have clockwise winding. Validate Filediver winding against vertex normals.
        av, bv, cv = xyz[faces.T]
        fn = np.cross(bv-av, cv-av)
        if np.sum(fn * normals[faces[:, 0]]) > 0:
            faces = faces[:, [0, 2, 1]]
            fn = -fn
        missing = np.linalg.norm(normals, axis=1) < 1e-8
        if missing.any():
            for column in faces.T:
                np.add.at(normals, column[missing[column]], -fn[missing[column]])
        normals = normalize(normals)
        uv = model.array(a["TEXCOORD_0"])[used] if "TEXCOORD_0" in a else np.zeros((len(xyz), 2))
        if "tiler" in materials[slot]:
            # Bake dominant-axis planar UVs for Filediver's rock/log triplanar materials.
            axis = np.argmax(np.abs(normals), axis=1)
            coord = xyz * np.asarray(materials[slot]["tiler"]) / 100.
            uv = np.column_stack((np.where(axis == 0, coord[:, 1], coord[:, 0]),
                                  np.where(axis == 2, coord[:, 1], -coord[:, 2])))
        elif "fence_uv" in materials[slot]:
            uv = fence_uv(uv, materials[slot]["fence_uv"])
        # A few source meshes contain infinities in one UV coordinate. Replace
        # only those components from the adjacent triangle corners and disclose
        # the repair. Never alter positions or drop affected triangles.
        bad = ~np.isfinite(uv)
        if bad.any():
            uv = uv.copy()
            repaired_uv_vertices += int(bad.any(axis=1).sum())
            for vertex in np.flatnonzero(bad.any(axis=1)):
                adjacent = np.unique(faces[(faces == vertex).any(axis=1)])
                for channel in np.flatnonzero(bad[vertex]):
                    valid = adjacent[~bad[adjacent, channel]]
                    if len(valid):
                        uv[vertex, channel] = uv[valid, channel].mean()
        vertices = np.column_stack((xyz, normals, uv)).astype("<f4")
        if not np.isfinite(vertices).all():
            raise ValueError("Non-finite geometry")
        original = None
        if "TANGENT" in a and not ("tiler" in materials[slot] or "fence_uv" in materials[slot]):
            original = model.array(a["TANGENT"])[used, :3] @ world[:3, :3].T
        basis = tangents(xyz, normals, uv, faces, original, stats=tangent_stats)
        colors = np.ones((len(used), 4), dtype="<f4")
        if "COLOR_0" in a:
            raw = model.array(a["COLOR_0"])[used]
            # Filediver uses unnormalized byte accessors for the original RGBA.
            colors[:, :raw.shape[1]] = raw
            if raw.dtype.kind in "iu":
                colors[:, :raw.shape[1]] /= np.iinfo(raw.dtype).max
        more_uv = [model.array(a[name_uv])[used] if name_uv in a else np.zeros_like(uv)
                   for name_uv in (f"TEXCOORD_{i}" for i in range(1, uv_count))]
        attrs = np.column_stack([basis, colors, *more_uv]).astype("<f4")
        if not np.isfinite(attrs).all():
            raise ValueError("Non-finite secondary mesh attributes")
        attributes.append(attrs)
        verts.append(vertices)
        tris.append(np.column_stack((faces+offset, np.full(len(faces), slot))).astype("<u4"))
        names.append(name)
        offset += len(pos)
    if not offset:
        raise ValueError("No triangles")
    geometry = folder / (key + ".mesh")
    attribute_path = folder / (key + ".attributes")
    with attribute_path.open("wb") as output:
        for array in attributes:
            array.tofile(output)
    with geometry.open("wb") as output:
        output.write(struct.pack("<II", offset, sum(map(len, tris))))
        for array in verts + tris:
            array.tofile(output)
    primary = names[max(range(len(tris)), key=lambda i: len(tris[i]))]
    return dict(key=key, geometry=str(geometry), materials=materials, parts=names,
                attributes=str(attribute_path), uv_channels=uv_count, vertex_colors=has_colors,
                tangent_stats=tangent_stats,
                repaired_uv_vertices=repaired_uv_vertices,
                label=(primary + "_" + key[-10:]) if primary else key,
                group="SpeedTree" if kind == "speedtree" else "Units")
