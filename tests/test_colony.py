from pathlib import Path
import re
import struct
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import colony_materials as colony


class TrimModel:
    def __init__(self):
        self.doc = dict(textures=[], images=[])
        self.extra = dict(filediver_material_name=colony._MATERIAL, global_detail_tile=[4],
                          global_surface_tile=[2], wear_multiply=[0], wear_shift=[0])
        for index, (key, resource) in enumerate(colony._MAPS.items()):
            self.extra[key] = index
            self.doc["textures"].append({"source": index})
            self.doc["images"].append({"name": resource})
        for index, row in enumerate(colony._ROWS, 1):
            prefix = f"material_{index}_"
            for key, value in zip(("roughness_base", "metallic", None, "surface", "surface_normal",
                                   "surface_value", "surface_roughness"), row):
                self.extra[prefix + key if key else f"material_{index:02}_tile_multiplier"] = [value]
            self.extra[prefix + "wear_cavity_edge"] = list(row[7:10])
            self.extra[prefix + "roughness_build_up"] = list(row[10:])
        self.images = {
            "texture_lut": np.broadcast_to(np.arange(8, dtype="u1")[:, None, None], (8, 4, 3)).copy(),
            "NAC": np.tile(np.asarray([21, 38, 249, 72], dtype="u1"), (8, 2, 1)),
            "Detail_Data": np.ones((2, 2, 4), dtype="u1"),
            "surface_data_array": np.arange(32, dtype="u1").reshape(4, 2, 4),
        }

    def _read_image(self, index):
        return self.images[list(colony._MAPS)[index]]

    def texture(self, index, directory):
        target = directory / f"{index}.png"
        Image.fromarray(self._read_image(index)).save(target)
        return str(target)

    def building(self, suffix):
        self.extra["filediver_material_name"] = (
            "content/env_super_earth/colonies/buildings/materials/colonies_" + suffix)
        base = suffix == "base_01"
        self.doc["images"][0]["name"] = "0xe23ee59528a8ec8d" if base else "0x9d136aadc5cfad5e"
        self.extra.update(material_4_surface=[1], material_4_roughness_base=[.719 if base else .55],
                          material_04_tile_multiplier=[.3 if base else .55],
                          material_4_surface_normal=[.9 if base else 1],
                          material_4_surface_value=[.4 if base else .15],
                          material_4_surface_roughness=[.6 if base else .25],
                          material_4_wear_cavity_edge=[-2, -1, 1] if base else [-2, 0, 0],
                          material_4_roughness_build_up=[.2, 0, .05, .05] if base else [.2, 0, .1, .1])
        if base:
            lut = np.repeat(self.images["texture_lut"], 8, axis=1)
            lut[:3, 0] = [[113, 121, 92], [74, 74, 74], [64, 64, 64]]
            lut[:3, 1] = [[201, 197, 197], [95, 114, 114], [89, 107, 107]]
            self.images["texture_lut"] = lut
        return self

    def city(self):
        self.building("base_01")
        self.extra.update(filediver_material_name=colony._CITY, global_detail_tile=[8],
                          global_surface_tile=[8], material_04_tile_multiplier=[1])
        self.doc["images"][0]["name"] = "0xe01bc6da4363fc85"
        self.doc["images"][1]["name"] = "0xefc703114bb487f5"
        self.images["texture_lut"][3, 0] = [242, 242, 241]
        return self


class ColonyTest(unittest.TestCase):
    def test_rubble_keeps_trim_and_masks_only_recognized_auxiliary_slot(self):
        from glb import Model

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            model = Model.__new__(Model)
            model.path = directory / "ruin.unit.glb"
            root = {"hash": "0x82ec46e6ea6dedc6.unit"}
            mask = {"filediver_material_name": "0xc3eade135b53a48f"}
            trim = {"filediver_material_name": colony._MATERIAL}
            model.doc = dict(scenes=[dict(nodes=[0])], nodes=[dict(extras=root)],
                             materials=[dict(extras=mask), dict(extras=trim)])
            rec = model.material(0, directory)
            self.assertEqual(rec["source"], "ruin_mask_helper")
            self.assertTrue(rec["masked"])
            self.assertEqual(rec["cutoff"], .5)
            with Image.open(rec["albedo"]) as img:
                self.assertEqual(img.getpixel((0, 0))[3], 0)
            self.assertFalse(colony.apply_colony(model, dict(albedo="real.png"), mask, directory))
            self.assertFalse(colony.apply_colony(model, {}, mask | dict(texture_map=1), directory))
            root["hash"] = "unknown.unit"
            self.assertEqual(model.material(0, directory)["source"], "constant")
            root["hash"] = "0x8129ebed6765f2d5.unit"
            model.doc["materials"].pop()
            self.assertEqual(model.material(0, directory)["source"], "constant")

    def test_original_ao_and_second_surface_slice(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            model = TrimModel()
            original = model.images["NAC"].copy()
            original[:, :, 2] = 185
            Image.fromarray(original).save(directory / colony._NAC)
            rec = {}
            self.assertTrue(colony.apply_colony(model, rec, model.extra, directory))
            self.assertEqual(rec["source"], "colony_trim")
            self.assertTrue(rec["approximate"])
            maps = rec["colony"]
            self.assertTrue(maps["original_ao"])
            self.assertNotIn("rows", maps)
            self.assertNotIn("surface0", maps)
            self.assertNotIn("palette_selection", maps)
            for key, expected in (("nac", original), ("lut", model.images["texture_lut"]),
                                  ("surface", model.images["surface_data_array"][2:]),
                                  ("detail", model.images["Detail_Data"])):
                with Image.open(maps[key]) as im:
                    np.testing.assert_array_equal(np.asarray(im), expected)

    def test_prop_variants_reuse_existing_second_slice_and_add_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            trim, old = TrimModel(), {}
            self.assertTrue(colony.apply_colony(trim, old, trim.extra, directory))
            for suffix in ("props_01", "props_01_decal"):
                with self.subTest(suffix=suffix):
                    model, rec = TrimModel().building(suffix), {}
                    self.assertTrue(colony.apply_colony(model, rec, model.extra, directory))
                    self.assertEqual(rec["source"], "colony_trim")
                    self.assertTrue(rec["approximate"])
                    maps = rec["colony"]
                    self.assertEqual(maps["surface"], old["colony"]["surface"])
                    self.assertNotIn("palette_selection", maps)
                    self.assertEqual([len(row) for row in maps["rows"]], [14] * 8)
                    self.assertEqual(maps["rows"][3],
                                     [.55,0,.55,1,1,.15,.25,-2,0,0,.2,0,.1,.1])
                    for key, offset in (("surface0", 0), ("surface", 2)):
                        with Image.open(maps[key]) as im:
                            np.testing.assert_array_equal(
                                np.asarray(im), model.images["surface_data_array"][offset:offset+2])

    def test_building_palette_keeps_variable_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            model, rec = TrimModel().building("base_01"), {}
            self.assertTrue(colony.apply_colony(model, rec, model.extra, Path(tmp)))
            maps = rec["colony"]
            self.assertTrue(rec["approximate"])
            self.assertEqual(maps["palette_selection"], "column_mean")
            self.assertEqual(maps["rows"][3], [.719,0,.3,1,.9,.4,.6,-2,-1,1,.2,0,.05,.05])
            with Image.open(maps["lut"]) as im:
                np.testing.assert_array_equal(np.asarray(im), model.images["texture_lut"])
            with Image.open(maps["surface0"]) as im:
                np.testing.assert_array_equal(np.asarray(im), model.images["surface_data_array"][:2])

    def test_city_stairs_have_distinct_nac_and_projection_periods(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            trim, city = TrimModel(), TrimModel().city()
            Image.fromarray(trim.images["NAC"]).save(directory / colony._NAC)
            base, stairs = {}, {}
            self.assertTrue(colony.apply_colony(trim, base, trim.extra, directory))
            self.assertTrue(colony.apply_colony(city, stairs, city.extra, directory))
            self.assertNotIn("city_tiles", base["colony"])
            maps = stairs["colony"]
            self.assertTrue(maps["city_tiles"])
            self.assertEqual(maps["palette_selection"], "column_mean")
            self.assertEqual(maps["surface"], base["colony"]["surface"])
            self.assertFalse(maps["original_ao"])
            self.assertNotEqual(maps["nac"], base["colony"]["nac"])
            self.assertEqual(maps["rows"][3][2:4], [1, 1])
            for key in ("global_surface_tile", "global_detail_tile"):
                self.assertFalse(colony.apply_colony(city, {}, city.extra | {key: [4]}, directory))
            city.images["texture_lut"][4, 1] = 158
            self.assertFalse(colony.apply_colony(city, {}, city.extra, directory))
            city.images["texture_lut"][4, 1] = 4
            city.doc["images"][1]["name"] = colony._MAPS["NAC"]
            self.assertFalse(colony.apply_colony(city, {}, city.extra, directory))

    @patch("terrain_materials._run")
    @patch.object(colony, "_NAC_SIZE", (2, 8))
    @patch.object(colony, "_CITY_NAC_SIZE", (1, 4))
    def test_stage_city_and_colony_nac_independently(self, run):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game" / "data").mkdir(parents=True)
            cfg = dict(game=root / "game", filediver=root / "fd.exe")
            models = {}
            for index, name in enumerate((colony._CITY, colony._BASE)):
                path = root / f"{index}.glb"
                body = name.encode()
                path.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, len(body)+20, len(body), b"JSON") + body)
                models["unit", index] = path

            def extract(game, fd, out, kind, resource, *args):
                size = (1, 4) if resource == "0xefc703114bb487f5" else (2, 8)
                Image.new("RGBA", size).save(out / "trim_nac.png")

            run.side_effect = extract
            self.assertTrue(colony.prepare_colony(root, cfg, root, models))
            self.assertEqual(run.call_count, 2)
            city, rec = TrimModel().city(), {}
            self.assertTrue(colony.apply_colony(city, rec, city.extra, root))
            self.assertTrue(rec["colony"]["original_ao"])
            with Image.open(rec["colony"]["nac"]) as im:
                self.assertEqual(im.size, (1, 4))

    def test_skip_unsupported_building_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = TrimModel().building("props_01")
            for change in (dict(material_1_wear_cavity_edge=[1, 2]), dict(material_2_surface=[3]),
                           dict(material_3_surface_value=[float("nan")]), dict(global_surface_tile=[3]),
                           dict(material_04_tile_multiplier=["0.5"]), dict(texture_lut=1)):
                self.assertFalse(colony.apply_colony(model, {}, model.extra | change, Path(tmp)))
            model.images["texture_lut"][1, 3] = 75
            self.assertFalse(colony.apply_colony(model, {}, model.extra, Path(tmp)))
            model = TrimModel().building("base_01")
            model.images["texture_lut"][3, 1] = 100
            self.assertFalse(colony.apply_colony(model, {}, model.extra, Path(tmp)))
            model.images["texture_lut"] = TrimModel().images["texture_lut"]
            self.assertFalse(colony.apply_colony(model, {}, model.extra, Path(tmp)))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_missing_original_uses_neutral_ao_and_retains_xy_and_curvature(self):
        with tempfile.TemporaryDirectory() as tmp:
            model, rec = TrimModel(), {}
            self.assertTrue(colony.apply_colony(model, rec, model.extra, Path(tmp)))
            self.assertFalse(rec["colony"]["original_ao"])
            with Image.open(rec["colony"]["nac"]) as im:
                self.assertEqual(im.getpixel((0, 0)), (21, 38, 255, 72))
            self.assertEqual(model.images["NAC"][0, 0, 2], 249)

    def test_skip_unverified_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = TrimModel()
            for change in (dict(filediver_material_name="other"), dict(material_2_surface=[1]),
                           dict(NAC=3), dict(wear_shift=[0.1]), dict(global_detail_tile=[5])):
                rec = {"source": "constant"}
                self.assertFalse(colony.apply_colony(model, rec, model.extra | change, Path(tmp)))
                self.assertEqual(rec, {"source": "constant"})
            model.images["texture_lut"][5, 2] = 250
            self.assertFalse(colony.apply_colony(model, {}, model.extra, Path(tmp)))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    @patch("terrain_materials._run")
    @patch.object(colony, "_NAC_SIZE", (2, 8))
    def test_prepare_only_for_matching_glb_and_cache_by_build(self, run):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game" / "data").mkdir(parents=True)
            cfg = dict(game=root / "game", filediver=root / "fd.exe")
            glb = root / "trim.glb"
            glb.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 20, 0, b"JSON"))
            models = {("unit", "0x1"): glb}
            self.assertFalse(colony.prepare_colony(root, cfg, root, models))
            run.assert_not_called()
            def extract(game, fd, out, kind, resource, *args):
                self.assertEqual((kind, resource), ("texture", "0xc685c77325d7f596"))
                Image.new("RGBA", (2, 8)).save(out / "colonies_trim_nac.png")

            run.side_effect = extract
            for name in (colony._MATERIAL, colony._PROPS, colony._PROPS + "_decal", colony._BASE):
                body = name.encode()
                glb.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, len(body)+20, len(body), b"JSON") + body)
                self.assertTrue(colony.prepare_colony(root, cfg, root, models))
                self.assertTrue((root / colony._NAC).is_file())
                (root / colony._NAC).unlink()
            run.assert_called_once()

    def test_shader_parameter_rows_match_the_guard(self):
        path = Path(__file__).resolve().parents[1] / "UE/Source/SceneDumper/ColonyProjection.inl"
        source = path.read_text(encoding="utf-8")
        rows = [[] for _ in range(8)]
        for table in ("props", "response", "wear", "buildUp"):
            data = source.split(table + "[8] = {", 1)[1].split("};", 1)[0]
            values = re.findall(r"float[34]\(([^)]+)\)", data)
            self.assertEqual(len(values), 8)
            for row, vector in zip(rows, values):
                row.extend(map(float, vector.split(",")))
        self.assertEqual(tuple(map(tuple, rows)), colony._ROWS)
