import unittest

import numpy as np

from glb import BASIS
from mesh_tangents import tangents


class TangentTest(unittest.TestCase):
    def setUp(self):
        self.xyz = np.array([[0.,0,0],[1.,0,0],[0,1.,0]])
        self.uv = self.xyz[:, :2].copy()
        self.n = np.tile([0.,0.,1.], (3,1))
        self.faces = np.array([[0,1,2]])

    def test_signed_binormal_after_unit_and_tree_reflection(self):
        for kind, matrix in BASIS.items():
            with self.subTest(kind=kind):
                n = self.n @ matrix.T
                source = np.tile([2.,0.,.25], (3,1)) @ matrix.T
                xyz = self.xyz @ matrix.T
                result = tangents(xyz, n, self.uv, self.faces, source)
                self.assertEqual(result.dtype, np.float32)
                np.testing.assert_allclose(result[:, :3], np.tile(matrix[:,0], (3,1)))
                np.testing.assert_array_equal(result[:, 3], -np.ones(3))
                b = np.cross(n, result[:, :3]) * result[:, 3:4]
                np.testing.assert_allclose(b, np.tile(matrix[:,1], (3,1)))
                reversed_faces = self.faces[:, ::-1]
                np.testing.assert_allclose(tangents(xyz,n,self.uv,reversed_faces,None), result)

    def test_mirrored_uv_and_nonfinite_or_parallel_inputs(self):
        original = np.array([[0.,0.,1.],[0.,0.,0.],[np.inf,np.nan,0.]])
        stats = {}
        result = tangents(self.xyz,self.n,self.uv*[1,-1],self.faces,original,stats=stats)
        np.testing.assert_allclose(result, np.tile([1.,0.,0.,-1.],(3,1)))
        self.assertEqual(stats["uv_generated"], 3)
        self.assertEqual(stats["sign_fallback"], 0)

    def test_fallback_axis_and_authored_direction(self):
        stats = {}
        original = np.array([[0.,-2.,3.],[0.,0.,1.],[0.,0.,0.]])
        for _ in range(2):
            result = tangents(self.xyz, self.n, self.uv*0, self.faces, original, stats=stats)
            np.testing.assert_allclose(result[0], [0.,-1.,0.,1.])
            np.testing.assert_allclose(np.linalg.norm(np.cross(self.n,result[:,:3]),axis=1), 1)
        self.assertEqual(stats, dict(original=2, uv_generated=0, axis_fallback=4,
                                     sign_fallback=6, conflicting_signs=0))

    def test_large_well_conditioned_face_wins_over_mirrored_sliver(self):
        xyz = np.vstack([self.xyz, [-.01,0.,0.],[0.,-.01,0.]])
        uv = np.vstack([self.uv, [-1.,0.],[0.,1.]])
        n = np.tile([0.,0.,1.], (5,1))
        for triangles in ([[0,1,2],[0,3,4]], [[0,3,4],[0,1,2]]):
            stats = {}
            result = tangents(xyz,n,uv,triangles,None,stats=stats)
            np.testing.assert_array_equal(result[:,3], [1.,1.,1.,-1.,-1.])
            self.assertEqual(stats["conflicting_signs"], 1)

    def test_rejects_invalid_normals_and_out_of_bounds_faces(self):
        for invalid in (0., np.inf, np.nan):
            normals = self.n.copy()
            normals[1,2] = invalid
            with self.assertRaisesRegex(ValueError,"nonzero normals"):
                tangents(self.xyz, normals, self.uv, self.faces, None)
        with self.assertRaisesRegex(ValueError,"triangle indices"):
            tangents(self.xyz, self.n, self.uv, [[0,1,4]], None)
