"""Reference fingerprints for the standard medium cape in build 25480438.

Geometry group 0xc6a69260cc389bcd, layout 4. For these three parts we
verified the original uint16 triangles, half-float weights, remapped
joint IDs and float32 positions against the GPU resource. Filediver adds
the mesh node translation to POSITION, while the game's palette is in
unit space. Node 22 is a collision box, not the bounds of the fabric.
"""

import hashlib

import numpy as np


RESOURCE = "0x3c33cf10a26cbb3e"
MAIN_SHA256 = "ab107a68289fc7c39a37c1e058290087f1fc18805124268dc87d37d2f6bbfcc3"
_BIND_SHA256 = "da7ad0617ddc6cea09a9ed247daf53134e4a55edca2a7e731d68ffb457109583"
_PARTS = {
    "g_medium_cape": (47, "71c41e13d73a892da73226d0139f15b6f31d6c127921dadb3c07b1a59b18cb49"),
    "g_medium_cape_simple_partial": (48, "ec2af06a5afbdd79ce77214a97470caed197e2617a36876f7a8d0ce1a4d2de9d"),
    "g_medium_cape_simple": (49, "8c171f73618ac31fc8ea35c88e64d27226292c8bf18a28b9bf845c8d00b9e92f"),
}


def verified_node(resource, name, mesh):
    return (resource.key == RESOURCE and name in _PARTS and mesh.node == _PARTS[name][0]
            and mesh.aabb_node == 22 and mesh.slots == (0xffcdb65b,)
            and hashlib.sha256(resource.main).hexdigest() == MAIN_SHA256)


def verified_streams(model, name, primitive):
    if name not in _PARTS or primitive.get("extras", {}).get("slot") != "0xffcdb65b":
        return False
    digest = hashlib.sha256(model.array(primitive["indices"]).tobytes())
    for key, index in sorted(primitive["attributes"].items()):
        digest.update(key.encode())
        digest.update(model.array(index).tobytes())
    return digest.hexdigest() == _PARTS[name][1]


def verified_bind(name, node, joints, mesh):
    if (name not in _PARTS or node != _PARTS[name][0] or mesh.shape != (4, 4)
            or not np.array_equal(mesh[:3], np.eye(4)[:3]) or mesh[3, 3] != 1):
        return False
    digest = hashlib.sha256(joints.astype("<f4").tobytes())
    digest.update(mesh.astype("<f4").tobytes())
    return digest.hexdigest() == _BIND_SHA256
