from pathlib import Path
import unittest

from special_weathering import bind_special


MAPS = dict(weathering_dirt=Path("dirt.png"), weathering_special="special.png")


class SpecialWeatheringTests(unittest.TestCase):
    def setUp(self):
        self.params = dict(weathering_dirt_weights_positive=[0, 0, 0],
                           weathering_dirt_weights_negative=[0, 0, 0],
                           weathering_special_weights_positive=[0, 0, 0],
                           weathering_special_weights_negative=[0, 0, 0],
                           weathering_tile_factor=[8], weathering_special_case=[0])

    def test_explicit_zeroes_are_editable_but_neutral(self):
        rec = {"source": "cape_lut_base", "albedo": "cape.png"}
        self.assertEqual(bind_special(rec, self.params, MAPS), "zero_weights")
        self.assertEqual(rec["albedo"], "cape.png")
        data = rec["special_weathering"]
        self.assertFalse(data["runtime_state_captured"])
        self.assertEqual(data["dirt"], "dirt.png")
        self.assertEqual(data["special"], "special.png")
        self.assertEqual(data["tile_factor"], 8)
        self.assertEqual(data["special_case"], 0)
        self.assertEqual(data["dirt_negative"], [0, 0, 0])

    def test_weights_keep_their_axes_and_polarity(self):
        params = dict(self.params, weathering_special_case=[1],
                      weathering_special_weights_negative=[.8, 0, .1],
                      weathering_dirt_weights_positive=[.3, .7, 0])
        rec = {}
        self.assertEqual(bind_special(rec, params, MAPS), "bound")
        data = rec["special_weathering"]
        self.assertEqual(data["special_negative"], [.8, 0, .1])
        self.assertEqual(data["dirt_positive"], [.3, .7, 0])
        self.assertEqual(data["special_positive"], [0, 0, 0])
        self.assertEqual(data["dirt_negative"], [0, 0, 0])

    def test_unknown_weights_or_unsupported_inputs_do_not_change_material(self):
        rec = {}
        for bad in (None, [], [0, 1], [0, 0, True], [float("nan"), 0, 1], [-.01, 1, 1]):
            self.assertEqual(bind_special(rec, dict(self.params, weathering_dirt_weights_positive=bad), MAPS),
                             "unknown_weights")
        self.assertEqual(bind_special(rec, dict(self.params, weathering_tile_factor=[0]), MAPS),
                         "invalid_parameters")
        self.assertEqual(bind_special(rec, dict(self.params, weathering_special_case=[2]), MAPS),
                         "unsupported_case")
        self.assertEqual(bind_special(rec, self.params, dict(MAPS, weathering_dirt="")), "missing_textures")
        self.assertEqual(bind_special(rec, self.params, None), "missing_textures")
        self.assertFalse(rec)
