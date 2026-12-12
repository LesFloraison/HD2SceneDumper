import math
from types import SimpleNamespace
import unittest

from camera_projection import resolve_projection


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        pose = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -6, 4, 5, 1]
        self.scene = dict(build="25480438", camera=pose)
        self.camera = dict(index=0, node=0, near=.05, far=5000, projection_type=1,
                           frustum_mode=0, vertical_fov=.9599310755729675,
                           matches_last_render=True, pose=pose.copy())
        self.group = dict(unit=11, count=1, cameras=[self.camera])
        self.metadata = dict(build="25480438", camera_source="MainWorld.last_render_pose",
                             camera_getter_available=True, validated_camera_count=1,
                             camera_units=[self.group], back_buffer_size=[3440, 1440])
        self.nodes = SimpleNamespace(metadata=self.metadata)

    def result(self):
        return resolve_projection(self.scene, self.nodes)

    def test_vertical_fov_in_radians_and_back_buffer_only(self):
        result = self.result()
        self.assertAlmostEqual(result["vertical_fov_degrees"], 55, places=5)
        self.assertEqual(result["aspect_ratio"], 3440 / 1440)
        self.assertEqual(result["aspect_ratio_source"], "default_back_buffer")
        self.assertFalse(result["viewport_size_verified"])
        self.assertFalse(result["active_camera_verified"])
        self.assertEqual((result["camera_unit"], result["camera_index"]), (11, 0))

    def test_missing_or_invalid_size_never_assumes_widescreen(self):
        for size in (None, [], [0, 1080], [True, 1080], [1920, 65536], [1920, 1080.0]):
            with self.subTest(size=size):
                self.metadata["back_buffer_size"] = size
                self.assertIn("vertical_fov_degrees", self.result())
                self.assertNotIn("aspect_ratio", self.result())

    def test_only_an_exact_unique_pose(self):
        self.camera["pose"][12] += 1e-4
        self.assertEqual(self.result(), {})
        self.camera["matches_last_render"] = False
        self.assertEqual(self.result(), {})
        other = dict(self.camera, index=1, pose=self.scene["camera"], matches_last_render=True)
        self.group.update(count=2, cameras=[self.camera, other])
        self.metadata["validated_camera_count"] = 2
        self.assertEqual(self.result()["camera_index"], 1)
        self.camera.update(pose=other["pose"], matches_last_render=True, projection_type=0)
        self.assertEqual(self.result(), {})
        self.group["cameras"] = [other]
        self.metadata["validated_camera_count"] = 1
        self.assertEqual(self.result(), {})

    def moving_camera(self, shift=.002, degrees=.04):
        rad = math.radians(degrees)
        live = self.scene["camera"].copy()
        live[:2] = math.cos(rad), math.sin(rad)
        live[4:6] = -math.sin(rad), math.cos(rad)
        live[12] += shift
        self.camera.update(pose=live, matches_last_render=False)
        self.scene["units"] = [dict(id=11, hash="0x465f4895f3dc98d1", pose=live.copy())]

    def test_single_moving_root_supplies_lens_only(self):
        archived = self.scene["camera"].copy()
        self.moving_camera()
        result = self.result()
        self.assertEqual(result["projection_source"], "nearby_single_camera")
        self.assertFalse(result["exact_match"] or result["active_camera_verified"])
        self.assertAlmostEqual(result["pose_delta_degrees"], .04)
        self.assertAlmostEqual(result["pose_delta_mm"], 2.)
        self.assertAlmostEqual(result["vertical_fov_degrees"], 55, places=5)
        self.assertEqual(self.scene["camera"], archived)

    def test_distant_overhead_camera_does_not_discard_unique_perspective_lens(self):
        self.moving_camera(shift=4.8e-7, degrees=0)
        top = dict(self.camera, projection_type=0, frustum_mode=1, near=1, far=1001,
                   pose=[1, 0, 0, 0, 0, 0, -1, 0, 0, 1, 0, 0, 0, 0, 501, 1])
        self.metadata["camera_units"].insert(0, dict(unit=17, count=1, cameras=[top]))
        self.metadata["validated_camera_count"] = 2
        result = self.result()
        self.assertEqual(result["projection_source"], "nearby_unique_perspective")
        self.assertEqual(result["excluded_orthographic_cameras"], 1)
        self.assertEqual(result["camera_unit"], 11)
        self.assertAlmostEqual(result["pose_delta_mm"], .00048)
        self.assertAlmostEqual(result["vertical_fov_degrees"], 55, places=5)
        self.assertFalse(result["active_camera_verified"])
        for kind, mode in ((1, 0), (0, 2), (None, 1), (False, 1)):
            top.update(projection_type=kind, frustum_mode=mode)
            self.assertEqual(self.result(), {})
        top.update(projection_type=0, frustum_mode=1, pose=self.camera["pose"])
        self.assertEqual(self.result(), {})
        top.update(matches_last_render=True, pose=self.scene["camera"])
        self.assertEqual(self.result(), {})

    def test_reject_far_foreign_and_nonroot_camera(self):
        for shift, degrees in [(.0052, 0), (0, .11)]:
            self.moving_camera(shift, degrees)
            self.assertEqual(self.result(), {})
        for field, v in [("hash", "other"), ("id", 12), ("pose", self.scene["camera"])]:
            self.moving_camera()
            self.scene["units"][0][field] = v
            self.assertEqual(self.result(), {})
        self.moving_camera()
        self.camera["node"] = 1
        self.assertEqual(self.result(), {})
        self.camera["node"] = 0
        self.camera["pose"][10] = self.scene["units"][0]["pose"][10] = 1.001
        self.assertEqual(self.result(), {})

    def test_explicit_frusta_unknown_types_and_invalid_fov(self):
        for key, values in (("projection_type", (0, 2, True, None)),
                            ("frustum_mode", (1, 2, False, None)),
                            ("vertical_fov", (math.nan, math.inf, -1, 0, True, math.pi, 55)),
                            ("near", (-.01, 0, 5000)), ("far", (0, math.inf))):
            old = self.camera[key]
            for value in values:
                with self.subTest(key=key, value=value):
                    self.camera[key] = value
                    self.assertEqual(self.result(), {})
            self.camera[key] = old
        del self.camera["frustum_mode"]
        self.assertEqual(self.result(), {})

    def test_legacy_wrong_build_and_unavailable_sources(self):
        self.assertEqual(resolve_projection(self.scene, None), {})
        for key, value in (("build", "foreign"), ("camera_getter_available", False),
                           ("camera_source", "unknown"), ("skipped_units", 1)):
            with self.subTest(key=key):
                nodes = SimpleNamespace(metadata={**self.metadata, key: value})
                self.assertEqual(resolve_projection(self.scene, nodes), {})
        self.scene["camera"] = None
        self.assertEqual(self.result(), {})
