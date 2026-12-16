"""Portable resource and precedence checks. No game data or UE installation."""
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from generation_seed import decode_seed, load_seed
from scene_library import _digest
from weathering_resources import ROOT, WeatheringResources


MOUNTAIN = "0x6509e3958ec7efe1"
MOOR = "0x93dd476d472ae97f"
FOREST = ("0xca3d1aa07169a1a3", "0xa7678f4c2e29f9ff")
MOOR_PAIR = ("0x72a25ccd3ee6cab1", "0xe78f987c49cc8cf8")
PLACEHOLDERS = ("0xfa037bd69a75b2cb", "0xe5bc35dee3c29f6f")
NAMES = ("weathering_albedo", "weathering_nar")


def pair(row):
    return tuple(row["samplers"][k] for k in NAMES)


class WeatheringResourcesTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "captures" / "20261216_115819_874"
        self.source.mkdir(parents=True)

    def resources(self, rock_hint=None, **terrain):
        self.report = {"build": "25480438", "rock_binding": {"planet": rock_hint}}
        (self.source / "terrain.json").write_text(json.dumps(terrain))
        return WeatheringResources(self.source, self.report, root=self.root)

    def test_capture_with_projector_only_matches_generated_overrides(self):
        f9 = self.resources(projectors=["moor_planet_generic_projector",
                                         "moor_tundra_planet_specific_projector"])
        self.assertEqual((f9.origin, f9.biome), ("f9_biome", "moor_tundra"))
        generated = self.resources(resource_overrides=dict(material=f9.materials, texture=f9.textures))
        self.assertEqual(generated.origin, "resource_overrides")
        extra = dict(weathering_coverage=[0], unused_source_param=[99])
        old = dict(weathering_albedo="0xf37a4e756300ab32", weathering_nar="0xbf281073a422022c")
        row = f9.resolve(MOUNTAIN, extra, old)
        self.assertEqual(row, generated.resolve(MOUNTAIN, extra, old))
        self.assertEqual(row["family"], "rock")
        self.assertEqual((row["material"], row["parent"]), (MOOR, "0x5a5677966cb2bc29"))
        self.assertEqual(pair(row), MOOR_PAIR)
        self.assertEqual(row["params"]["weathering_coverage"], [.25])
        self.assertNotIn("unused_source_param", row["params"])
        # The same GLB and catalogue can be used by successive jobs.
        row["params"]["weathering_coverage"][0] = 1
        self.assertEqual(f9.resolve(MOUNTAIN, {}, {})["params"]["weathering_coverage"], [.25])
        self.assertEqual(extra["weathering_coverage"], [0])

    def test_repeated_redirect_and_explicit_texture_precedence(self):
        dry = self.resources("moor_arid")
        self.assertEqual(dry.textures[MOOR_PAIR[0]], "0x36fdd3550d6d9711")
        self.assertEqual(pair(dry.resolve(MOUNTAIN, {}, {})),
                         ("0x36fdd3550d6d9711", "0xabb4745385d13807"))
        swamp = self.resources("swamp")
        self.assertNotEqual(swamp.textures[PLACEHOLDERS[0]], FOREST[0])
        self.assertEqual(pair(swamp.resolve(MOUNTAIN, {}, {})), FOREST)

    def test_logs_pillows_and_bark_use_final_constants(self):
        log = "0x848644c683133bce"
        refs = dict(zip(NAMES, PLACEHOLDERS))
        params = dict(grading_group_id_weathering=[1], weathering_coverage=[.724])
        tundra = self.resources("moor_tundra")
        direct = tundra.resolve(log, params, refs)
        self.assertEqual((direct["origin"], pair(direct)), ("glb", MOOR_PAIR))
        pillow = tundra.resolve("0x67176cc4ef54f3cc", params, refs)
        self.assertEqual((pillow["family"], pair(pillow)), ("rock", MOOR_PAIR))
        forest = self.resources("deciduous")
        replaced = forest.resolve(log, params, refs)
        self.assertEqual((replaced["material"], pair(replaced)), ("0xe138ffda1b32be01", FOREST))
        self.assertEqual(replaced["params"]["grading_group_id_weathering"], [4])
        self.assertEqual(replaced["params"]["weathering_coverage_multiplier"], [1.097])
        bark = forest.resolve("0x406e9360b6432ff0", dict(weathering_amount=[0]), {})
        self.assertEqual((bark["family"], pair(bark)), ("vegetation", FOREST))
        self.assertEqual(bark["params"]["weathering_amount"], [.9])

    def test_parent_controls_classification_not_field_names(self):
        scene = self.resources()
        for key, family in (("0x17427650b7770bd4", "global"), ("0x098a83c872680580", "special"),
                            ("0x0000000000000000", None)):
            self.assertEqual(scene.resolve(key, dict(weathering_amount=[1]), {})["family"], family)

    def test_city_overrides_do_not_apply_to_factory(self):
        key = "0xa104557ceda9b5fb"
        city = self.resources("arctic", projectors=["super_earth_city_scenario_projector"])
        factory = self.resources("arctic", projectors=["factory_city_scenario_projector"])
        self.assertEqual(city.materials[key], "0xc84e204dbccc4a5b")
        self.assertNotIn(key, factory.materials)

    def test_shared_projector_uses_only_common_redirects_even_with_rock_hint(self):
        for stem, names in (
            ("arctic_coldrocky", ("arctic_coldrocky", "cyberstan")),
            ("primordial_dead", ("primordial_dead", "primordial_blue", "primordial_purple")),
            ("deciduous", ("deciduous", "coniferous", "rift_active")),
        ):
            with self.subTest(stem=stem):
                variants = [self.resources(name) for name in names]
                projectors = [stem + "_planet_specific_projector"]
                scene = self.resources(stem, projectors=projectors,
                                       projector_overrides=["default_se_faction_projector"])
                self.assertEqual((scene.origin, scene.biome), ("f9_common", None))
                self.assertTrue(scene.materials)
                for field in ("materials", "textures"):
                    shared = set.intersection(*(set(getattr(v, field).items()) for v in variants))
                    self.assertEqual(getattr(scene, field), dict(shared))
                self.assertEqual(self.resources(projectors=projectors).materials, scene.materials)
                if stem == "arctic_coldrocky":
                    # City slot 28 uses mixed snow on Coldrocky and pure snow on Cyberstan.
                    self.assertNotIn("0x9a5cb3ffb2771740", scene.materials)

    def test_trusted_biome_can_refine_a_shared_projector(self):
        expected = self.resources("cyberstan")
        generic = ["arctic_coldrocky_planet_generic_projector"]
        self.assertEqual(self.resources("arctic_coldrocky", projectors=generic).origin, "f9_common")
        explicit = self.resources("arctic_coldrocky", biome="cyberstan", projectors=generic)
        self.assertEqual((explicit.origin, explicit.biome), ("f9_biome", "cyberstan"))
        self.assertEqual(explicit.materials, expected.materials)
        projector = "arctic_coldrocky_planet_specific_projector"
        self.resources("arctic_coldrocky", projectors=[projector], species=[{"id": "test"}])
        cfg = dict(game=self.root/"game")
        with patch("terrain_materials._biome", return_value="cyberstan") as identify:
            exact = WeatheringResources(self.source, self.report, cfg, root=self.root)
        identify.assert_called_once()
        self.assertEqual((exact.origin, exact.biome), ("f9_biome", "cyberstan"))
        self.assertEqual(exact.materials, expected.materials)
        self.assertEqual(exact.materials["0x9a5cb3ffb2771740"], "0xc67989b95145d9ce")
        with patch("terrain_materials._biome", return_value="moor"):
            shared = WeatheringResources(self.source, self.report, cfg, root=self.root)
        self.assertEqual((shared.origin, shared.biome), ("f9_common", None))
        self.assertNotIn("0x9a5cb3ffb2771740", shared.materials)

    def test_confirmed_world_projector_precedes_loaded_and_rock_hint(self):
        self.resources("primordial_dead", projectors=["moor_planet_specific_projector"])
        self.report["terrain_materials"] = {"1": dict(verified=True,
                                                      projector="primordial_dead_planet_specific_projector")}
        confirmed = WeatheringResources(self.source, self.report, root=self.root)
        self.assertEqual((confirmed.origin, confirmed.biome), ("f9_common", None))
        self.assertNotIn("0x163aa00f384b7d83", confirmed.textures)

    def test_unavailable_material_and_ambiguous_variation(self):
        scene = self.resources("deciduous_autumn")
        self.assertNotIn("0xb4f2bde16563a50f", scene.materials)  # Crimson variation only.
        scene = self.resources("moor", resource_overrides={"material": {MOUNTAIN: "0x1111111111111111"}})
        missing = scene.resolve(MOUNTAIN, dict(weathering_variant=[0]), dict(zip(NAMES, MOOR_PAIR)))
        self.assertIsNone(missing["family"])
        self.assertFalse(missing["params"] or missing["samplers"])
        scene = self.resources("moor", resource_overrides={"texture": {"broken": "invalid"}})
        self.assertIn("weathering_redirect_error", self.report)
        self.assertFalse(scene.textures or scene.materials)

    def test_capture_seed_requires_a_matching_link_and_digest(self):
        link = dict(build="25480438", session="a"*32, mission_start="123-Operation_Mission_Start.json")
        (self.source / "scene.json").write_text(json.dumps(link))
        seed = load_seed(ROOT / "examples/seeds/20261212_212823_395.json")
        record = dict(capture_id=self.source.name, seed=seed, fields=decode_seed(seed), source=link)
        cache = self.root / "build/scene-studio/sources" / (self.source.name + ".json")
        cache.parent.mkdir(parents=True)
        cache.write_text(json.dumps(dict(record, cache_sha256=_digest(record))))
        matched = self.resources("primordial_dead", projectors=["primordial_dead_planet_specific_projector"])
        self.assertEqual((matched.origin, matched.biome), ("f9_seed", "moor_tundra"))
        cache.write_text(json.dumps(dict(record, cache_sha256="mismatch")))
        self.assertFalse(self.resources().materials)
        link["session"] = "b"*32
        cache.write_text(json.dumps(dict(record, cache_sha256=_digest(record))))
        self.assertFalse(self.resources().materials)
        with patch("generation_seed.extract_seed", return_value=record) as read:
            session = WeatheringResources(self.source, {}, dict(game=self.root/"game"), root=self.root)
        read.assert_called_once()
        self.assertEqual(session.biome, "moor_tundra")

    def test_every_portable_rock_override_uses_the_correct_pair(self):
        table = json.loads((ROOT / "rock_params.json").read_bytes())
        counts = Counter()
        snow = 0
        for name, entries in table.items():
            scene = self.resources(name)
            for source, params in entries.items():
                row = scene.resolve(source, {}, {})
                self.assertEqual(row["family"], "rock")
                self.assertEqual(row["params"]["weathering_variant"], params["weathering_variant"])
                if params["weathering_variant"] == [1]:
                    self.assertIn(name, ("arctic", "arctic_coldrocky", "cyberstan"))
                    snow += 1
                    continue
                counts[pair(row)] += 1
        self.assertEqual(snow, 273)
        self.assertEqual(counts, {
            FOREST: 276, MOOR_PAIR: 162,
            ("0x172256b51bd3cd23", "0x9c4b87212a9cd66d"): 216,
            ("0x17576e7675ad27af", "0x2a0b1899d65ee565"): 150,
            ("0x4fed2c02596c29f3", "0xb0962ac46e245558"): 55,
            ("0x36fdd3550d6d9711", "0xabb4745385d13807"): 54,
        })
