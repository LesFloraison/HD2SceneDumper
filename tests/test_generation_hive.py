"""Hive-world mode and cluster-bound exploration checks."""
from pathlib import Path
import unittest

import numpy as np

from generation_clusters import Cluster
from generation_config import GenerationConfig
from generation_exploration import _within_cluster
from generation_height import Patch, Terrain, render_patches
from generation_routes import predict_routes
from generation_projectors import projectors
from generation_seed import derive_fields


BUILD = Path(__file__).resolve().parents[1] / "build"


class HiveWorldTests(unittest.TestCase):
    def test_poisson_routes_keep_the_stream(self):
        opts = dict(mission_fraction=.38, margin=20, world=256, spacing=20)
        self.assertEqual(predict_routes(13, map_type=3, **opts),
                         predict_routes(13, map_type=0, **opts))

    def test_cluster_reach_includes_the_rim_and_filters_region(self):
        groups = [Cluster(6, 8, 5, 4), Cluster(1, 1, 30, 1)]
        self.assertTrue(_within_cluster(groups, 4, 5., 0., 0.))
        self.assertFalse(_within_cluster(groups, 4, 4.999, 0., 0.))
        self.assertFalse(_within_cluster(groups, 3, 50., 0., 0.))
        self.assertFalse(_within_cluster([], 4, 50., 0., 0.))

    @unittest.skipUnless((BUILD / "independent-config/mission_rules.json").exists(),
                         "Local unpacked build 25480438 tables unavailable")
    def test_both_hive_variants_and_blitz_radius(self):
        config = GenerationConfig(BUILD / "independent-config/data")
        for seed, variant in ((1, "02"), (3, "01")):
            recipe = dict(planet_settings=0x501c5c63, operation_seed=seed, mission_index=0,
                          mission_id=3527134014, flag_c5=0, difficulty=2, effect_ids=[])
            fields = derive_fields(recipe, config=config)
            params = config.parameters(fields)
            self.assertEqual(params["region_name"], "region_bug_hiveworld_" + variant)
            self.assertEqual((params["map_type"], params["region_flag"]), (3, 4))
            self.assertIn("hive_world_scenario_projector", projectors(config, fields))
            self.assertAlmostEqual(params["mission_fraction"], .38*.8)
            blitz = derive_fields(dict(recipe, mission_id=3054938936), config=config)
            self.assertAlmostEqual(config.parameters(blitz)["mission_fraction"], .38*.8*.75)
            self.assertAlmostEqual(config.parameters(blitz, restarts=10)["mission_fraction"], .38*.8)

    @unittest.skipUnless((BUILD / "generation_height_patch_gpu.exe").exists(), "Optional D3D11 helper")
    def test_larger_leaf_mesh(self):
        # 85 quadtree nodes, eight leaves per side, 75 cells per leaf.
        height = np.full((600, 600), 65535, "<u2")
        material = np.zeros((600, 600), "<u4")
        mips = b"".join(height[:600 >> i, :600 >> i].tobytes() for i in range((600).bit_length()))
        patch = Patch(Terrain(1, height, material, mips), np.eye(4))
        result = render_patches(np.zeros((4096, 4096), "<f4"), [patch],
                                BUILD / "generation_height_patch_gpu.exe")
        np.testing.assert_array_equal(result[1748:2348, 1748:2348], 500.)
        self.assertEqual(np.count_nonzero(result), 600**2)
