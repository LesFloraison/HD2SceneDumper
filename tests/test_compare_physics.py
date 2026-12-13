from collections import Counter
import struct
import unittest
from unittest.mock import patch

from compare_generation import _pose
from compare_physics import actor_bindings, audit, classify, joint_names, resource_classes
from stingray_hash import id_string64


def _thin(name):
    return id_string64(name) >> 32


def _unit():
    data = bytearray(0x80+16+2*136)
    struct.pack_into("<I4xI", data, 0x2c, 10800438, 0x80)
    struct.pack_into("<I", data, 0x80, 2)
    struct.pack_into("<2I", data, 0x90+2*132, 123, 456)
    return data


def _physics():
    data = bytearray(0x15c)
    struct.pack_into("<QQI", data, 0, id_string64("physics"), 42, len(data))
    struct.pack_into("<QQ4sIII", data, 0x38, 42, 42, b"PR  ", 0x60, 0x140, 0x150)
    struct.pack_into("<4sII", data, 0x60, b"AR  ", 1, 0x10)
    struct.pack_into("<4I", data, 0x70, _thin("collision"), _thin("dynamic"), 123, 1)
    struct.pack_into("<II", data, 0xa8, 1, 0x40)
    data[0x140:0x144] = b"MR  "
    data[0x150:0x154] = b"VR  "
    return data


class ActorBindingTests(unittest.TestCase):
    def test_resources_are_classified_without_native_records(self):
        first, second = ("0x000000000000002a", "0x000000000000002b")
        models = {k: {".main": _unit()} for k in (42, 43)}
        with (patch("compare_physics._physics", return_value={first: _physics()}),
              patch("compare_physics._extract", return_value=models)):
            classes, resources = resource_classes({first, second}, {})
        self.assertEqual(classes, {first: "dynamic_root_collision", second: "no_physics_file"})
        self.assertEqual(resources["models"], 2)
        self.assertEqual(resources["physics_files"], 1)
        self.assertEqual(resources["actors"], 1)
        self.assertEqual(resources["shapes"], 1)
        self.assertEqual(resources["dynamic_root_resources"][first]["root_joint"], "0x0000007b")

    def test_collision_binding_uses_root_name_and_actor_type(self):
        names = joint_names(_unit())
        root, = actor_bindings(_physics(), 42, names)
        self.assertEqual((root["joint"], root["shapes"]), (0, 1))
        self.assertEqual(classify([root]), "dynamic_root_collision")
        self.assertEqual(classify(actor_bindings(_physics(), 42, names[::-1])), "dynamic_children_only")
        static = dict(root, kind=_thin("static"))
        self.assertEqual(classify([static]), "no_dynamic_actor")
        alternate = dict(root, actor=_thin("dynamic"), flags=0)
        self.assertEqual(classify([static, alternate]), "other_dynamic_root")
        self.assertEqual(classify([]), "no_actors")
        self.assertEqual(classify(None), "no_physics_file")

    def test_rejects_malformed_joint_and_actor_references(self):
        unit = _unit()
        with self.assertRaises(ValueError):
            joint_names(unit[:-1])
        struct.pack_into("<I", unit, len(unit)-4, 123)
        with self.assertRaises(ValueError):
            joint_names(unit)
        for pos, value in ((8, 41), (0x64, 1 << 30), (0x68, 0), (0x78, 789),
                           (0xa8, 0), (0xac, 0x50), (0x13c, 0x90)):
            data = _physics()
            struct.pack_into("<I", data, pos, value)
            with self.subTest(field=pos), self.assertRaises(ValueError):
                actor_bindings(data, 42, (123, 456))

    def test_duplicate_roots_and_unavailable_native_sources(self):
        key = "0x000000000000002a"
        item = dict(hash=key, level=0, root_index=1,
                    pose=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
        zero = (0, *_pose(item))
        one = (1, *_pose(item))
        moved = (1, *_pose(dict(item, pose=item["pose"][:12]+[0, 0, 1, 1])))
        units = [item, item, dict(item, level=1)]
        control = Counter([zero, one])
        repeat = Counter([zero, moved])
        stats = audit(units, {key: "dynamic_root_collision"}, dict(control=control, repeat=repeat))
        self.assertEqual(stats["control"]["by_generated_origin"]["prefab"]["dynamic_root_collision"],
                         dict(generated=2, exact_matches=1))
        self.assertEqual(stats["repeat"]["exact_matches"], 1)
        self.assertEqual(stats["repeat"]["native_only"], 1)
        self.assertEqual(stats["repeat"]["generated_only"], 2)
        self.assertEqual(stats["control_vs_repeat_dynamic_root_collision"],
                         dict(first=2, second=2, exact_matches=1, matched_resource_counts=2,
                              same_resource_counts=True, first_only_resources=[], second_only_resources=[]))
        self.assertEqual(stats["control"]["dynamic_root_collision"]["first_only_resources"],
                         [dict(level=0, hash=key, count=1)])
        marker = dict(hash=key, level=0, pose=item["pose"], marker_id=3)
        ambiguous = audit([item, marker], {key: "no_physics_file"}, dict(control=control))
        self.assertEqual(ambiguous["control"]["by_generated_origin"]["ambiguous_source"],
                         dict(no_physics_file=dict(generated=2, exact_matches=1)))
        self.assertEqual(ambiguous["control"]["exact_matches"], 1)
