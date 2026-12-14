import unittest
from types import SimpleNamespace

from arctic_weather import _BINDING, _NAMES, bindings, bind_cover
from glb import Model
from terrain_materials import _resource


class ArcticWeatherTests(unittest.TestCase):
    def test_only_complete_unique_arctic_environment(self):
        name, template, fields = _BINDING
        props = [dict(key="0x8e63db56", type=3, value=template)]
        for key, (code,) in fields.items():
            props.append(dict(key=hex(code), type=3 if key in _NAMES else 2, value=_NAMES.get(key, .25)))
        row = dict(entity=16, template=template, component_hash=_resource(name)[:10], properties=props)
        env = dict(version=1, status="ok", components=[row])
        self.assertEqual(bindings(env)["values"]["weathering_tile"], .25)
        self.assertIsNone(bindings(env | dict(components=[row, row])))
        self.assertIsNone(bindings(env | dict(components=[row | dict(skipped_properties=1)])))
        props[1]["value"] = "other"
        self.assertIsNone(bindings(env))
        props[1]["value"] = _NAMES["covering_albedo"]
        props.pop()
        self.assertIsNone(bindings(env))

    def test_rock_uses_bound_snow_slice_even_if_unused_amount_is_zero(self):
        extra = dict(weathering_variant=[1], weathering_coverage=[.201], weathering_ao_amount=[11.693],
                     weathering_ao_cutoff=[.566], weathering_tiling=[.1875], weathering_thickness=[1],
                     snow_amount=[0], snow_index0=[1])
        snow = dict(shader=dict(snow_roughness=.8), pnrb=list("abcd"), glints="tile")
        rec = {}
        bind_cover(rec, extra, snow)
        self.assertEqual(rec["cover"]["pnrb"], "b")
        self.assertEqual(rec["cover"]["coverage"], .201)
        for change in (dict(snow_index0=[4]), dict(weathering_variant=[0]), dict(weathering_tiling=[0]),
                       dict(weathering_ao_amount=[float("nan")]), dict(weathering_coverage=[])):
            rec = {}
            bind_cover(rec, extra | change, snow)
            self.assertFalse(rec)

    def test_platform_uses_covering_and_own_mask(self):
        rec = {}
        extra = dict(weathering_variant=[1], weathering_coverage=[.5], weathering_masking=[.2],
                     weathering_dynamic_tiling=[1])
        bind_cover(rec, extra, {}, platform=True)
        self.assertFalse(rec)
        bind_cover(rec, extra, dict(covering_albedo="color", covering_normal="nar"), platform=True)
        self.assertEqual(rec["cover"]["masking"], .2)
        self.assertNotIn("pnrb", rec["cover"])

    def test_rock_zone_and_cavities_come_from_independent_inputs(self):
        from pathlib import Path
        import json
        params = json.loads((Path(__file__).resolve().parents[1]/"rock_params.json").read_bytes())
        extra = params["arctic"]["0xbd1c34f3442e89da"]
        snow = dict(shader={}, pnrb=list("0123"), glints="tile")
        rock = {}
        bind_cover(rock, extra, snow)
        self.assertNotIn("zone", rock["cover"])
        self.assertEqual(rock["cover"]["dirt"]["dirt_ao"], .65)
        self.assertEqual(rock["cover"]["dirt"]["weathering_on_dirt_amount"], 2)
        bind_cover(rock, extra | dict(top_dirt_value=[1]), snow | dict(zone="zone.png"))
        self.assertNotIn("dirt", rock["cover"])
        self.assertEqual(rock["cover"]["zone"], "zone.png")
        self.assertEqual(rock["cover"]["coverage_multiplier"], .1)

    def test_lamp_uses_only_verified_linear_map_and_untoggled_uvs(self):
        model = SimpleNamespace(doc=dict(textures=[dict(source=0)], images=[dict(name="0xe1a06f51bcf1f84b")]),
                                texture=lambda index, folder: "emission.png")
        extra = dict(filediver_material_name="content/env_super_earth/habs/utilities/materials/habs_lamp_wall_01",
                     emissive_f_stop_10_intensity_map=0, temporary_emissive_remap_range=[73.302],
                     tiling=[1, 1], bitmask_toggle_enabled=[0], use_world_space_coords=[0])
        record = {}
        Model._lamp(model, record, extra, None)
        self.assertEqual(record["emissive_map"], "emission.png")
        self.assertEqual(record["emissive"], [73.302]*3)
        for change in (dict(emissive_f_stop_10_intensity_map=1), dict(bitmask_toggle_enabled=[1]),
                       dict(use_world_space_coords=[1]), dict(temporary_emissive_remap_range=[-1])):
            rec = {}
            Model._lamp(model, rec, extra | change, None)
            self.assertFalse(rec)
