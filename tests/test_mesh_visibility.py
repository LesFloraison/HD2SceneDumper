"""The visibility byte belongs to an individual validated runtime mesh."""

from types import SimpleNamespace
import unittest

import numpy as np

from mesh_visibility import POND, RECT_POND, POD, visibility_rows, extra_display_parts
from mod.read_nodes import MESH, NODE


HASH = "0x0123456789abcdef"
BASE, RUBBLE = "0x11111111", "0x22222222"


class DisplayPartTest(unittest.TestCase):
    def case(self, key, records, parts):
        resource = SimpleNamespace(key=key, meshes=[SimpleNamespace(key=k, node=n) for k, n in records])
        entries = [dict(hash=key, id=7)]
        rows = np.array([(7, i, node, 7, h, 255) for i, (h, node) in enumerate(records)], MESH)
        nodes = SimpleNamespace(metadata=dict(build="25480438"), unit_meshes=lambda uid: rows)
        model = SimpleNamespace(parts=lambda kind: [(n, dict(material=m, extras=dict(slot=s)), None)
                                                   for n,m,s in parts])
        return rows, lambda: extra_display_parts(model, resource, entries, nodes)

    def test_display_copy_requires_absence_from_both_sources(self):
        name = "g_cape_standard_display"
        parts = [("g_body", 0, "0xa5bdd780"), (name, None, "0x093fc934")]
        rows, hidden = self.case("0x4d1c334d294dfa97", [(0x4c3a8f75, 102)], parts)
        self.assertEqual(hidden(), {name})
        rows["flags"] = 3
        self.assertFalse(hidden())
        rows["flags"] = 7
        parts[1] = (name, 1, "0x093fc934")
        self.assertFalse(hidden())

    def test_cape_standin_keeps_full_registered_geometry(self):
        base = "g_medium_cape"
        parts = [(base+s, 1, "0xffcdb65b") for s in ("", "_simple", "_simple_partial",
                 "_simple_backpack", "_lod0_backpack", "_lod0", "_lod1_backpack")]
        mesh = [(0xff2f36fa, 22), (0xa61438bc, 47), (0x2a928fcd, 48), (0x463c7e9c, 49)]
        rows, hidden = self.case("0x3c33cf10a26cbb3e", mesh, parts)
        self.assertEqual(hidden(), {n for n, _, _ in parts[1:]})
        rows["visibility_raw"][1] = 0
        self.assertFalse(hidden())
        rows["visibility_raw"][1] = 255
        parts.pop()
        self.assertFalse(hidden())


class SurfaceHelperTest(unittest.TestCase):
    def fixture(self, key, records, names, slots, materials):
        bind = np.tile(np.eye(4), (max(n for h, n in records)+1, 1, 1))
        resource = SimpleNamespace(key=key, bind=bind, meshes=[SimpleNamespace(key=h, node=n) for h,n in records])
        entries = [dict(hash=key, pose=np.eye(4).ravel(), id=7)]
        rows = np.array([(7, i, n, 7, h, 255) for i,(h,n) in enumerate(records)], MESH)
        graph = np.zeros(len(bind), NODE)
        graph["world"], graph["flags"] = bind, 1
        nodes = SimpleNamespace(metadata=dict(build="25480438"), unit_meshes=lambda uid: rows,
                                unit_nodes=lambda uid: graph)
        doc = dict(materials=[dict(extras=dict(filediver_material_name=m)) for m in materials])
        parts = [(n, dict(material=i, extras=dict(slot=slots[i]), attributes=dict(POSITION=i),
                          indices=2), np.eye(4)) for i,n in enumerate(names)]
        arrays = [np.zeros((32,3)), np.zeros((32,3)), np.arange(90)%32]
        model = SimpleNamespace(parts=lambda kind: parts, doc=doc, array=lambda index: arrays[index])
        self.rows, self.graph, self.arrays = rows, graph, arrays
        self.hidden = lambda: extra_display_parts(model, resource, entries, nodes)

    def test_water_requires_coincident_surfaces_and_matching_poses(self):
        self.fixture(POND, [(0xcb22a1ad, 2), (0xb75e6b5f, 3)], ["0xcb22a1ad", "Circle"],
                     ["0x18ec8ec3", "0x772fdbbf"], ["0x39cf7cb7bc93335a", "0xce2befb49cf24c0a"])
        self.assertEqual(self.hidden(), {"0xcb22a1ad"})
        self.arrays[0][1,2] = .01
        self.assertFalse(self.hidden())
        self.arrays[0][1,2] = 0
        self.graph["world"][2,3,0] += 1
        self.assertFalse(self.hidden())

    def test_pod_only_separates_the_cutter(self):
        self.fixture(POD, [(0x55077c75, 80)], ["g_hellpod", "g_black_hole"],
                     ["0x63f5aacd", "0x88d9d34d"], ["main", "content/fac_helldivers/hellpod/hellpod/hellpod_cutter"])
        self.assertEqual(self.hidden(), {"g_black_hole"})
        self.rows["visibility_raw"] = 0
        self.assertFalse(self.hidden())

    def test_rectangular_pond_requires_the_two_matching_triangles(self):
        self.fixture(RECT_POND, [(0xc48cc50a, 2), (0xbc734954, 3)], ["0xc48cc50a", "Plane"],
                     ["0x18ec8ec3", "0x772fdbbf"], ["0x39cf7cb7bc93335a", "0xce2befb49cf24c0a"])
        self.assertFalse(self.hidden())
        self.arrays[2] = np.array([0, 1, 2, 0, 2, 3])
        self.assertEqual(self.hidden(), {"0xc48cc50a"})
        self.rows["visibility_raw"][1] = 0
        self.assertFalse(self.hidden())


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.doc = dict(scenes=[dict(nodes=[0])],
                        nodes=[dict(extras=dict(hash=HASH+".unit")),
                               dict(name=BASE, mesh=0), dict(name=RUBBLE, mesh=1),
                               dict(name="unknown_extra", mesh=2)])
        # The two material sections of BASE belong to one node.
        self.parts = [(name, {"extras": {"slot": f"0x{slot:08x}"}}, np.eye(4))
                      for name, slot in [(BASE, 1), (BASE, 2), (RUBBLE, 1), ("unknown_extra", 1)]]
        self.model = SimpleNamespace(doc=self.doc, parts=lambda kind: self.parts)
        self.disk = SimpleNamespace(key=HASH, bind=np.tile(np.eye(4), (3, 1, 1)),
                                    names=[10, int(BASE, 16), int(RUBBLE, 16)],
                                    meshes=[SimpleNamespace(key=int(BASE, 16), node=1, slots=(1, 2)),
                                            SimpleNamespace(key=int(RUBBLE, 16), node=2, slots=(1,))])
        self.units, self.graph, self.meshes = [], {}, {}
        for uid, mask, alternate in [(50, 0, 255), (2, 255, 0), (300, 254, 255)]:
            root = np.eye(4)
            root[3, 0] = uid
            self.units.append(dict(id=uid, hash=HASH, pose=root.ravel().tolist()))
            graph = self.graph[uid] = np.zeros(3, NODE)
            graph["flags"], graph["world"] = 1, root
            # Runtime ordinal, disk ordinal and transform index all differ.
            self.meshes[uid] = np.array([(uid, 0, 2, 7, int(RUBBLE, 16), alternate),
                                         (uid, 1, 1, 7, int(BASE, 16), mask)], MESH)
        self.data = SimpleNamespace(metadata={"build": "25480438"}, unit_nodes=self.graph.get,
                                    unit_meshes=self.meshes.get)

    def hidden(self):
        return visibility_rows(self.model, self.disk, self.units, self.data)

    def test_mixed_instances_are_keyed_by_scene_order(self):
        self.assertEqual(self.hidden(), {BASE: {0}, RUBBLE: {1}})
        self.units.reverse()
        self.assertEqual(self.hidden(), {BASE: {2}, RUBBLE: {1}})
        # Posed models delegate their geometry to a static source.
        self.model = SimpleNamespace(source=self.model, parts=self.model.parts)
        self.assertEqual(self.hidden(), {BASE: {2}, RUBBLE: {1}})

    def test_only_zero_with_explicit_flags(self):
        self.units = self.units[:1]
        for flag in [0, 1, 2, 3, 4, 5, 6]:
            with self.subTest(flag=flag):
                self.meshes[50]["flags"][1] = flag
                self.assertFalse(self.hidden())
        self.meshes[50]["flags"][1] = 7
        for mask in [1, 2, 128, 254, 255]:
            with self.subTest(mask=mask):
                self.meshes[50]["visibility_raw"][1] = mask
                self.assertFalse(self.hidden())

    def test_missing_or_foreign_metadata(self):
        self.assertFalse(visibility_rows(self.model, None, self.units, self.data))
        self.assertFalse(visibility_rows(self.model, self.disk, self.units, None))
        self.data.metadata["build"] = "24826606"
        self.assertFalse(self.hidden())
        self.data.metadata["build"] = "25480438"
        self.doc["nodes"][0]["extras"]["hash"] = "foreign.unit"
        self.assertFalse(self.hidden())

    def test_rejects_ambiguous_glb_or_disk_mapping(self):
        self.units = self.units[:1]
        for sequence, extra in [(self.doc["nodes"], dict(name=BASE, mesh=3)),
                                (self.disk.names, int(BASE, 16)),
                                (self.disk.meshes, self.disk.meshes[0])]:
            with self.subTest(extra=extra):
                sequence.append(extra)
                self.assertFalse(self.hidden())
                sequence.pop()
        self.disk.meshes[0].node = 2
        self.assertFalse(self.hidden())
        self.disk.meshes[0].node = 1
        self.parts[1][1]["extras"]["slot"] = "0xbad"
        self.assertFalse(self.hidden())

    def test_runtime_conflicts_leave_other_units_alone(self):
        for column, index, value in [
            (self.meshes[50]["name_key"], 0, int(BASE, 16)),
            (self.meshes[50]["node"], 1, 2),
            (self.graph[50]["flags"], 1, 0),
            (self.graph[50]["world"], (0, 3, 0), 2.),
            (self.units[0], "hash", "foreign"),
        ]:
            with self.subTest(index=index, value=value):
                old, column[index] = column[index], value
                self.assertEqual(self.hidden(), {RUBBLE: {1}})
                column[index] = old
        self.meshes[50] = self.meshes[50][:1]
        self.assertEqual(self.hidden(), {RUBBLE: {1}})
