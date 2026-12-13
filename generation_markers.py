"""Expand verified static marker pairs from local unit resources, build 25480438."""
import numpy as np

from decal_bindings import _pose
from generation_entities import _models
from generation_scatter import _surface
from stingray_hash import id_string64


_FACTORY = "content/env_cyborg/gameplay/spawner_factory/cyborg_spawner_factory"
_STRUCTURES = "content/env_cyborg/gameplay_structures/"
# Each pair is a source and destination in Filediver's game resource catalogue.
# The boolean marks a ground attachment after terrain patch merging.
_PAIRS = {
    id_string64(_FACTORY+"_marker"): (id_string64(_FACTORY), False),
    id_string64(_STRUCTURES+"minefield/cy_mine_marker_single"):
        (id_string64(_STRUCTURES+"cy_mine_01"), True),
}


def marker_units(settings, units, first_id=None, *, height=None):
    """Return additional units only. Leave source markers and their IDs intact.

    Ground height is sampled from the final u16 terrain. This approximates
    ground contact and does not include collision with other scene geometry.
    """
    if height is not None and (height.shape != (4096, 4096) or height.dtype != np.dtype("<u2")):
        raise ValueError("Expected the final 4096-square uint16 height map")
    largest = 0
    rows = []
    for unit in units:
        largest = max(largest, unit["id"])
        pair = _PAIRS.get(int(unit["hash"], 16))
        if pair is not None:
            rows.append((*pair, unit["id"], _pose(unit["pose"])))
    if not rows:
        return []
    if first_id is None:
        first_id = largest+1
    if first_id <= largest:
        raise ValueError("Marker instance IDs must follow all existing IDs")
    metadata = _models({resource for resource, *_ in rows}, settings)
    poses = np.stack([r[3] for r in rows]).astype(np.float32)
    poses[:, :, 3] = (0., 0., 0., 1.)
    if height is not None:
        ground = np.array([r[1] for r in rows], bool)
        if ground.any():
            uv = poses[ground, 3, :2]/2048 + .5
            if np.any((uv < 0) | (uv > 1)):
                raise ValueError("Marker outside terrain")
            poses[ground, 3, 2] = _surface(height, *uv.T)[0]
    result = []
    for i, (resource, _, marker_id, _) in enumerate(rows):
        nodes, meshes = metadata[resource]
        result.append(dict(id=first_id+i, hash=f"0x{resource:016x}", unit_id="0x0000000000000000",
                           meshes=meshes, terrains=0, nodes=nodes, level=0,
                           marker_id=marker_id, pose=poses[i].ravel().tolist()))
    return result
