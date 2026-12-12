import unittest

from generation_passes import pass_seed, retry_seed, verify_trace


def example():
    return dict(initial=0x2392a894, attempts=[
        dict(seed=0x2392a894, restarts=0, passes=[
            dict(op=0, name="apply_zone_delta_settings", state=0xa7a7ea51),
            dict(op=0x19, name="seed", state=0xd5eb2851),
            dict(op=0x90, name="setup_region", state=0x29c77e85),
            dict(op=7, name="generate_routes", state=0x15182beb),
        ]),
        dict(seed=0x5ef27d97, restarts=1, passes=[
            dict(op=0x19, name="seed", state=0x114afd54),
            dict(op=0xbb, name="initialize_scatter", state=0xeabaf496),
        ]),
    ])


class TestGenerationPasses(unittest.TestCase):
    def test_retry_restarts_from_high_half(self):
        self.assertEqual(retry_seed(0), 0x14057b7e)
        self.assertEqual(retry_seed(0xffffffff), 0x0849067e)
        self.assertEqual(retry_seed(retry_seed(0x2392a894)), 0xa587eaa0)
        for value in (-1, 1 << 32, True, 1.0):
            with self.assertRaises(ValueError):
                retry_seed(value)

    def test_pass_wrap_and_duplicate_names(self):
        self.assertEqual(pass_seed(0, "generate_routes"), 0xf1858357)
        self.assertEqual(pass_seed(0xffffffff, "generate_routes"), 0xf1858356)
        trace = example()
        passes = trace["attempts"][0]["passes"]
        passes.append(passes[1].copy())
        report = verify_trace(trace)
        self.assertTrue(report["verified"])
        self.assertEqual(report["passes_checked"], 7)

    def test_effective_seed_after_two_real_restarts(self):
        trace = example()
        trace["attempts"].append(dict(seed=0xa587eaa0, restarts=2, passes=[
            dict(op=37, name="load_voronoi_diagram", state=0x28b3db4a),
            dict(op=21, name="generate_mission_stamps", state=0x6ce5259b),
            dict(op=187, name="initialize_scatter", state=0x3150619f),
        ]))
        report = verify_trace(trace)
        self.assertTrue(report["verified"])
        self.assertEqual(report["passes_checked"], 9)

    def test_does_not_use_observed_retry_as_input(self):
        trace = example()
        attempt = trace["attempts"][1]
        attempt["seed"] += 1
        for row in attempt["passes"]:
            row["state"] += 1
        report = verify_trace(trace)
        self.assertFalse(report["verified"])
        self.assertEqual(report["state_mismatches"], 2)
        self.assertEqual(report["mismatches"][0]["expected"], 0x114afd54)

    def test_no_truncation_of_state(self):
        trace = example()
        trace["attempts"][0]["passes"][0]["state"] += 1 << 32
        report = verify_trace(trace)
        self.assertFalse(report["verified"])
        self.assertEqual(report["state_mismatches"], 1)

    def test_invalid_trace(self):
        for trace in ({}, dict(initial=0, attempts=[]), dict(initial=0, attempts=[None])):
            self.assertFalse(verify_trace(trace)["verified"])
        for field, value in (("passes", []), ("restarts", 2), ("seed", -1)):
            trace = example()
            trace["attempts"][1][field] = value
            self.assertFalse(verify_trace(trace)["verified"])
        for field, value in (("name", ""), ("name", "雪"), ("name", "seed\0"),
                             ("op", 188), ("state", 1 << 64), ("state", True)):
            trace = example()
            trace["attempts"][0]["passes"][0][field] = value
            self.assertFalse(verify_trace(trace)["verified"])
