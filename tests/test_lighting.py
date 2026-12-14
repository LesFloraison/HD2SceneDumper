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

    def test_non_solar_light_can_be_opposite_the_disc_in_twilight(self):
        # An antipodal pair has no normalized midpoint. A dim but nonzero
        # primary can still be outshone by another body.
        values = dict(sun_light_direction=[0, .8, .6], flare_light_direction=[0, .8, .6],
                      atmosphere_light_direction=[0, -.8, -.6], sun_light_color=[.2, .1, 0, 1],
                      atmosphere_light_color=[1, 2, 4, 1], night_amount=.7)
        scene = dict(build=25480438, units=[self.light, self.sun, self.other])
        light = resolve_sun(scene, values)
        self.assertEqual(light["direction_source"], "light_source_and_atmosphere")
        self.assertFalse(light["solar"])
        self.assertEqual(light["sun_unit"], 21)
        self.assertEqual(light["disc_direction"], [0, -.8, .6])
        self.assertEqual(light["sun_direction"], [0, .8, -.6])
        self.assertAlmostEqual(light["separation_degrees"], 180)

    def test_non_solar_light_needs_coherent_axes_radiance_and_unique_units(self):
        scene = dict(build=25480438, units=[self.light, self.other])
        values = dict(sun_light_direction=[0, .8, .6], flare_light_direction=[0, .8, .6],
                      atmosphere_light_direction=[0, -.8, -.6], sun_light_color=[0, 0, 0, 1],
                      atmosphere_light_color=[1, 2, 4, 1])
        for change in (dict(sun_light_direction=[1, 0, 0]), dict(flare_light_direction=[0, 1, 0]),
                       dict(atmosphere_light_direction=[.1, -.8, -.6]),
                       dict(atmosphere_light_direction=[0, .8, -.6]),
                       dict(sun_light_color=[1, 2, 4, 1]), dict(sun_light_color=None),
                       dict(atmosphere_light_color=[0, 0, 0, 1]), dict(atmosphere_light_color=[1, -1, 1, 1]),
                       dict(atmosphere_light_color=[1, math.nan, 1, 1])):
            with self.subTest(change=change):
                self.assertEqual(resolve_sun(scene, values | change)["direction_source"], "preview")
        for extra in (self.light, self.other):
            duplicate = scene | dict(units=[*scene["units"], dict(extra, id=99)])
            self.assertEqual(resolve_sun(duplicate, values)["direction_source"], "preview")

    def test_sky_materials(self):
        rec = {}
        apply_sky(rec, dict(filediver_material_name="unknown"))
        self.assertFalse(rec)
        apply_sky(rec, dict(filediver_material_name="content/art_shared/skydome/materials/planets/sun_material",
                            self_emissive_intensity=[900], self_emissive_color=[1, .5, .25]))
        self.assertEqual(rec["emissive"], [900, 450, 225])
        self.assertTrue(rec["approximate"])
        self.assertGreater(rec["sky_scale"], 1)
