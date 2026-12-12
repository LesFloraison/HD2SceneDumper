import math
import unittest

from lighting import apply_sky, resolve_sun


def _unit(resource, unit, axis, position, level=0):
    pose = [1, 0, 0, 0, *axis, 0, 0, 0, 1, 0, *position, 1]
    return dict(id=unit, hash=resource, pose=pose, level=level)


class LightingTest(unittest.TestCase):
    def setUp(self):
        self.light = _unit("0x6c86c7947576caf8", 10, [0, -8, -6], [0, 0, 0])
        self.sun = _unit("0xe6beed40eb8deb78", 20, [0, 1, 0], [0, 800, 600])
        self.other = _unit("0xe6beed40eb8deb78", 21, [0, 1, 0], [0, -800, -600])

    def test_direction_and_axis_reflection(self):
        actual = resolve_sun(dict(build=25480438, units=[self.light, self.other, self.sun]))
        self.assertEqual(actual["sun_unit"], 20)
        self.assertEqual(actual["sun_direction"], [0., .8, -.6])
        self.assertAlmostEqual(actual["separation_degrees"], 0.)
        self.assertFalse(actual["photometry_captured"])

    def test_reject_uncorroborated_ambiguous_or_invalid_light(self):
        for units in ([], [self.light], [self.sun], [self.light, self.other],
                      [self.sun, self.light, self.light], [self.sun, dict(self.light, level=1)],
                      [self.sun, dict(self.light, pose=[math.nan]*16)]):
            with self.subTest(units=units):
                self.assertNotIn("sun_direction", resolve_sun(dict(build="25480438", units=units)))
        self.assertNotIn("sun_direction", resolve_sun(dict(build="other", units=[self.light,self.sun])))

    def test_sky_materials(self):
        rec = {}
        apply_sky(rec, dict(filediver_material_name="unknown"))
        self.assertFalse(rec)
        apply_sky(rec, dict(filediver_material_name="content/art_shared/skydome/materials/planets/sun_material",
                            self_emissive_intensity=[900], self_emissive_color=[1, .5, .25]))
        self.assertEqual(rec["emissive"], [900, 450, 225])
        self.assertTrue(rec["approximate"])
        self.assertGreater(rec["sky_scale"], 1)
