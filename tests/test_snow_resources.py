import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from snow_resources import _bindings, _CONTROL, _RESOURCES, _static_bindings
from speedtree_materials import apply_speedtree, bind_snow_scatter
from stingray_hash import id_string64
from terrain_materials import _resource


def environment():
    def component(binding, entity):
        name, template, fields = binding
        props = [dict(key="0x8e63db56", type=3, value=template), dict(key="0x31545b46", type=3, value=name)]
        for keys in fields.values():
            for key in keys:
                kind, value = 2, .75
                if key == 0x165e6210:
                    kind, value = 3, "content/env_shared_arctic/assets/textures/snow_pnrb_array"
                elif key == 0xcd13232f:
                    kind, value = 3, "content/art_shared/textures/glitter_tiler"
                elif key in (0xee1e0913, 0xd2887768, 0x534e0545):
                    kind, value = 4, [.7, .6, .5]
                props.append(dict(key=f"0x{key:08x}", type=kind, value=value))
        return dict(entity=entity, template=template, component_hash=_resource(name)[:10], properties=props)
    return dict(version=1, status="ok", components=[component(_CONTROL, 31), component(_RESOURCES, 47)])


class SnowResourcesTest(unittest.TestCase):
    def test_static_grading_and_full_resolution_entity(self):
        resources = id_string64("content/art_shared/shading_environments/snow_resources_fullres")
        kinds = {2: "SettingType_F32", 3: "SettingType_String", 4: "SettingType_Vector"}
        raw = {}
        for key, part in zip((17, resources), environment()["components"], strict=True):
            props = {p["key"]: dict(type=kinds[p["type"]], data=p["value"] + "\0"
                                    if p["type"] == 3 else p["value"]) for p in part["properties"]}
            component = dict(categories=["shading_environment", part["template"].split("/")[-1]],
                             thin_hashes=[part["properties"][1]["value"]], data=props)
            raw[key] = {".json": json.dumps(dict(infos=[dict(components=[component])]))}
        with patch("generation_height._extract", return_value=raw) as extract:
            result = _static_bindings("0x11", "library", "fd")
        extract.assert_called_once_with({17, resources}, "entity", dict(game="library", filediver="fd"))
        self.assertEqual(result["shader"], _bindings(environment())["shader"])
        self.assertEqual(result["control_entity"], "0x11")
        self.assertEqual(result["resource_entity"], f"0x{resources:016x}")

    def test_single_bound_fullres_texture_and_separate_color_scalars(self):
        env = environment()
        data = _bindings(env)
        self.assertEqual(data["control_entity"], 31)
        self.assertEqual(data["resource_entity"], 47)
        self.assertEqual(data["shader"]["snow_base_color"], [.7, .6, .5])
        self.assertEqual(data["settings"]["0xa3bd2ee3"], .75)
        env["components"].append(deepcopy(env["components"][0]))
        self.assertIsNone(_bindings(env))
        env = environment()
        env["components"][1]["properties"][2]["value"] = "unknown"
        self.assertIsNone(_bindings(env))
        env = environment()
        env["components"][0]["properties"].pop()
        self.assertIsNone(_bindings(env))

    def test_material_uses_live_resources_and_own_layer(self):
        snow = _bindings(environment())
        snow.update(pnrb=[f"slice{i}.png" for i in range(4)], glints="glints.png")
        report = dict(snow_scatter_instances=0)
        source = dict(filediver_material_name="0x073c15ebb30e0ebc", snow_index=[3],
                      snow_tiling=[.4], snow_normal_intensity=[.75])
        item = dict(materials=[dict(source="constant", key="old")])
        material = item["materials"][0]
        apply_speedtree(None, material, source, None)
        bind_snow_scatter(item, None, 14, report)
        self.assertEqual(material["source"], "constant")
        bind_snow_scatter(item, snow, 14, report)
        self.assertEqual(material["source"], "snow_scatter")
        self.assertNotEqual(material["key"], "old")
        self.assertEqual(material["snow_scatter"]["pnrb"], "slice3.png")
        self.assertEqual(material["snow_scatter"]["tiling"], .4)
        self.assertEqual(material["snow_scatter"]["intensity"], .75)
        self.assertEqual(report["snow_scatter_instances"], 14)
        for change in (dict(snow_index=[4]), dict(snow_index=[False]), dict(snow_tiling=[float("nan")]),
                       dict(snow_normal_intensity=[]), dict(filediver_material_name="unknown")):
            item = dict(materials=[dict(source="constant", key="old")])
            apply_speedtree(None, item["materials"][0], {**source, **change}, None)
            bind_snow_scatter(item, snow, 12, report)
            self.assertEqual(item["materials"][0]["source"], "constant")
            self.assertEqual(report["snow_scatter_instances"], 14)
