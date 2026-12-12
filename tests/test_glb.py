import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import assets
import glb
from check_capture import compare_attributes


def triangle(path):
    """Shared vertex group with an unused prefix and one unreferenced vertex."""
    png = io.BytesIO()
    Image.new("RGB", (1, 1), (40, 60, 80)).save(png, format="PNG")
    image = png.getvalue()
    vertices = np.array([[0, 0, 0, 0, 0], [1, 0, 0, 1, 0], [0, 1, 0, 0, 1],
                         [100, 100, 100, 0, 0]], dtype="<f4")
    binary = bytes(4096) + vertices.tobytes() + image
    binary += bytes(-len(binary) % 4)
    doc = {
        "asset": {"version": "2.0"}, "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "extras": {"hash": "0x0000000000000001.unit"}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1},
                                   "material": 0, "indices": 2}]}],
        "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}],
        "textures": [{"source": 0}], "images": [{"mimeType": "image/png", "bufferView": 1}],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteLength": 4176, "byteStride": 20, "target": 34962},
                        {"buffer": 0, "byteOffset": 4176, "byteLength": len(image)},
                        {"buffer": 0, "byteLength": 6, "target": 34963}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 4, "byteOffset": 4096,
                       "type": "VEC3"},
                      {"bufferView": 0, "componentType": 5126, "count": 4, "byteOffset": 4108,
                       "type": "VEC2"},
                      {"bufferView": 2, "componentType": 5123, "count": 3, "type": "SCALAR"}],
    }
    body = json.dumps(doc).encode()
    body += b" " * (-len(body) % 4)
    binary = struct.pack("<3H", 0, 1, 2) + binary[6:]
    header = struct.pack("<4sIII4s", b"glTF", 2, len(body)+len(binary)+28, len(body), b"JSON")
    path.write_bytes(header + body + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


class GlbTest(unittest.TestCase):
    def test_cache_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original, packed = root / "raw.glb", root / "model.glb"
            triangle(original)
            glb.compact_model(original, packed)
            glb.compact_model(original, root / "model2.glb")
            self.assertLess(packed.stat().st_size, original.stat().st_size)
            self.assertEqual(len(list((root / "images").iterdir())), 1)
            a, b = glb.Model(original), glb.Model(packed)
            for i in range(3):
                np.testing.assert_array_equal(a.array(i), b.array(i))
            item = glb.convert_model(packed, "unit", "fixture", root)
            mesh = Path(item["geometry"]).read_bytes()
            self.assertEqual(struct.unpack_from("<II", mesh), (3, 1))
            v = np.frombuffer(mesh, dtype="<f4", offset=8, count=24).reshape(-1, 8)
            np.testing.assert_array_equal(v[:, :3], [[0, 0, 0], [100, 0, 0], [0, -100, 0]])
            np.testing.assert_array_equal(v[:, 6:], [[0, 0], [1, 0], [0, 1]])
            self.assertEqual(Path(item["materials"][0]["albedo"]).read_bytes(), a.view(1))
            issues = []
            result = compare_attributes(root, dict(assets=[item]), issues)
            self.assertEqual(result["vertices"], 3)
            self.assertFalse(issues)
            attrs = np.fromfile(item["attributes"], dtype="<f4").reshape(3, 8)
            np.testing.assert_array_equal(attrs[:, 4:], np.ones((3, 4)))
            attrs[1, 3] = 0
            attrs.tofile(item["attributes"])
            self.assertEqual(compare_attributes(root, dict(assets=[item]), issues)["mismatched"], ["fixture"])
            self.assertTrue(issues)
            self.assertEqual(assets._identity(packed), ("unit", "0x0000000000000001"))
            (root / b.doc["images"][0]["uri"]).unlink()
            self.assertIsNone(assets._identity(packed))

    def test_secondary_uv_and_unnormalized_color(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "raw.glb"
            triangle(path)
            model = glb.Model(path)
            attrs = model.doc["meshes"][0]["primitives"][0]["attributes"]
            attrs.update(COLOR_0=3, TEXCOORD_1=1)
            colors = np.array([[255, 0, 1, 128], [9, 23, 15, 74], [18, 53, 1, 91]], dtype="u1")
            get = model.array
            with patch.object(glb, "Model", return_value=model), patch.object(
                    model, "array", side_effect=lambda i: colors if i == 3 else get(i)):
                item = glb.convert_model(path, "unit", "fixture", root)
            self.assertEqual(item["uv_channels"], 2)
            self.assertTrue(item["vertex_colors"])
            packed = np.fromfile(item["attributes"], dtype="<f4").reshape(3, 10)
            np.testing.assert_allclose(packed[:, 4:8], colors / 255.)
            np.testing.assert_array_equal(packed[:, 8:], [[0, 0], [1, 0], [0, 1]])

    def test_palette_layer_priority(self):
        lut = np.zeros((8, 23, 4), dtype="u1")
        lut[:, 0, 0] = np.arange(8)
        masks = np.zeros((4, 2, 4), dtype="u1")
        masks[0, 1, 1] = 127
        masks[1, 0, :] = 255
        masks[1, 1, :] = 255
        masks[3, 1, 3] = 255
        result = glb.palette_albedo(lut, masks)
        np.testing.assert_array_equal(result[:, :, 0], [[0, 1], [3, 7]])

    def test_fence_sdf_and_vertex_transform(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "raw.glb"
            triangle(path)
            m = glb.Model(path)
            m.doc["images"][0]["name"] = glb.FENCE_SDF
            m.doc["materials"][0] = {"extras": {
                "texture_map_319d3bb5": 0, "color": [0.2, 0.3, 0.4, 0], "thickness": [0.25],
                "metalness": [1], "roughness": [0.52], "fence_size": [2, 3],
                "fence_offset": [0.1, 0.2], "rotation_45deg": [0]}}
            rec = m.material(0, root)
            self.assertTrue(rec["masked"] and rec["two_sided"] and rec["approximate"])
            self.assertEqual((rec["cutoff"], rec["metallic"], rec["roughness"]), (0.75, 1, 0.52))
            self.assertEqual(rec["color"], [0.2, 0.3, 0.4, 1])
            with Image.open(rec["albedo"]) as img:
                self.assertEqual(img.getpixel((0, 0)), (255, 255, 255, 40))
            uv = np.array([[1., 1.]])
            params = rec["fence_uv"]
            np.testing.assert_allclose(glb.fence_uv(uv, params), [[2.1, 3.2]])
            params["rotation"] = 1
            np.testing.assert_allclose(glb.fence_uv(uv, params), np.array([[1.1, 5.3]]) / np.sqrt(2))
            m.doc["images"][0]["name"] = "other"
            self.assertNotIn("albedo", m.material(0, root))

    def test_concrete_and_lamp_uniforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "raw.glb"
            triangle(path)
            m = glb.Model(path)
            m.doc["images"][0]["name"] = "0x2a02290a0cda5cd7"
            m.doc["materials"][0] = {"extras": {
                "concrete_basecolor": [0.3, 0.2, 0.1], "color": [0, 0, 0],
                "roughness": [0.4], "texture_map_319d3bb5": 0}}
            wall = m.material(0, root)
            self.assertEqual(wall["color"], [0.3, 0.2, 0.1, 1])
            self.assertEqual(Path(wall["normal"]).read_bytes(), m.view(1))
            self.assertFalse(wall["masked"])
            self.assertNotIn("albedo", wall)
            light = {"albedo_color": [1, 0, 0], "emissive_color": [1, 0.25, 0.125],
                     "emissive_intensity": [64, 0, 0, 0], "metallic": [1], "roughness": [0]}
            m.doc["materials"][0] = {"extras": light, "pbrMetallicRoughness": {"metallicFactor": 0}}
            lamp = m.material(0, root)
            self.assertEqual(lamp["color"], [1, 0, 0, 1])
            self.assertEqual(lamp["emissive"], [64, 16, 8])
            self.assertEqual((lamp["metallic"], lamp["roughness"]), (0, 0))
            light["pulse_intensity"] = [1, 0, 0, 0]
            self.assertNotIn("emissive", m.material(0, root))

    def test_label_uses_dominant_part_without_reordering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "raw.glb"
            triangle(path)
            m = glb.Model(path)
            m.doc["nodes"][0]["name"] = "attachment"
            m.doc["nodes"].append({"name": "body", "mesh": 1})
            m.doc["scenes"][0]["nodes"].append(1)
            m.doc["meshes"].append({"primitives": [dict(m.doc["meshes"][0]["primitives"][0], indices=3)]})
            m.doc["accessors"].append(dict(m.doc["accessors"][2], count=6, bufferView=3))
            m.doc["bufferViews"].append({"buffer": 0, "byteLength": 12, "target": 34963})
            m.bin = memoryview(struct.pack("<6H", 0, 1, 2, 2, 3, 0) + m.bin[12:])
            with patch("glb.Model", return_value=m):
                rec = glb.convert_model(path, "unit", "sample", root)
            self.assertEqual(rec["label"], "body_sample")
            self.assertEqual(rec["parts"], ["attachment", "body"])

    def test_repair_only_non_finite_uv_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "raw.glb"
            triangle(path)
            raw = bytearray(path.read_bytes())
            binary = 28 + struct.unpack_from("<I", raw, 12)[0]
            struct.pack_into("<ff", raw, binary + 4108, -np.inf, 0.25)
            path.write_bytes(raw)
            item = glb.convert_model(path, "unit", "sample", root)
            self.assertEqual(item["repaired_uv_vertices"], 1)
            out = Path(item["geometry"]).read_bytes()
            self.assertEqual(struct.unpack_from("<II", out), (3, 1))
            self.assertEqual(struct.unpack_from("<ff", out, 8 + 24), (0.5, 0.25))

    def test_all_lods_keep_only_finest_visual_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.glb"
            triangle(path)
            m = glb.Model(path)
            m.doc["materials"].append({"extras": {"filediver_material_name": "base/m_shadow"}})
            m.doc["meshes"].append({"primitives": [{"material": 1, "attributes": {"POSITION": 0}}]})
            names = ["g_body_shadow_LOD1", "g_body_shadow", "g_body_LOD1", "g_body",
                     "g_other_lod_1", "g_other_lod_2", "g_panel", "g_panel_shadowmesh"]
            m.doc["nodes"] = [{"mesh": int(i < 2), "name": name} for i, name in enumerate(names)]
            m.doc["scenes"][0]["nodes"] = list(range(len(names)))
            self.assertEqual([name for name, _, _ in m.parts("unit")],
                             ["g_body", "g_other_lod_1", "g_panel"])
