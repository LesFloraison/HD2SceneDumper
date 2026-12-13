"""Expand verified static marker pairs from local unit resources, build 25480438."""
import numpy as np

from decal_bindings import _pose
from generation_alignment import _scale, quaternion
from generation_caches import CACHE_MARKER, cache_props
from generation_collision import rock_heights
from generation_contact import terrain_contact
from generation_entities import _models
from generation_samples import SAMPLE_MARKERS, allocate_samples, sample_visuals
from generation_transforms import matrix
from stingray_hash import id_string64


_FACTORY = "content/env_cyborg/gameplay/spawner_factory/cyborg_spawner_factory"
_STRUCTURES = "content/env_cyborg/gameplay_structures/"
_FACTORY_RESOURCE = id_string64(_FACTORY)

# The 25480438 sample and prop components have only ten quota slots.
# The experimental eleventh level reuses the last slot for these two
# components. Keep the actual difficulty for cache and location selection.
MARKER_QUOTA_LEVELS = 10
# Each pair is a source and destination in Filediver's game resource catalogue.
# The boolean marks a ground attachment after terrain patch merging.
_PAIRS = {
    id_string64(_FACTORY+"_marker"): (_FACTORY_RESOURCE, False),
    id_string64(_STRUCTURES+"minefield/cy_mine_marker_single"):
        (id_string64(_STRUCTURES+"cy_mine_01"), True),
    id_string64("content/markers/ammo_box_marker"):
        (id_string64("content/fac_helldivers/discoverables/ammo_box_discoverable_01/ammo_box_discoverable_01"),
         False),
    id_string64("content/markers/health_pack_marker"):
        (id_string64("content/fac_helldivers/discoverables/health_pack_discoverable_01/health_pack_discoverable_01"),
         False),
}


def marker_units(settings, units, first_id=None, *, height=None, fields=None, seed=None, entities=None,
                 generation_settings=None, forge_credits_chance=30, levels=None, level_dir=None,
                 sample_kinds=(9,)):
    """Return additional units only. Leave source markers and their IDs intact.

    Ground contacts use the final u16 terrain and, when game resources are
    available, nearby static stone hulls. Dynamic bodies are not simulated.
    Pass the mission fields and successful retry seed for sample allocation.
    Pass the static generation settings for cache rewards.
    Levels and their static files supply per-instance overrides for scene props.
    """
    if height is not None and (height.shape != (4096, 4096) or height.dtype != np.dtype("<u2")):
        raise ValueError("Expected the final 4096-square uint16 height map")
    largest = 0
    rows = []
    samples = []
    caches = []
    for unit in units:
        largest = max(largest, unit["id"])
        key = int(unit["hash"], 16)
        if key in SAMPLE_MARKERS:
            samples.append(unit)
        if key == CACHE_MARKER:
            caches.append(unit)
        pair = _PAIRS.get(key)
        if pair is not None:
            rows.append((*pair, unit["id"], _pose(unit["pose"])))
    fixed = len(rows)
    sample_scales = []
    if fields is not None and seed is not None:
        picks = list(allocate_samples(samples, min(fields["difficulty"], MARKER_QUOTA_LEVELS),
                                      seed, entities, race=fields.get("race"), sample_kinds=sample_kinds))
        visuals = sample_visuals(entities, {item for item, _ in picks})
        for item, unit in picks:
            model, scale = visuals[item]
            rows.append((model, False, unit["id"], _pose(unit["pose"])))
            sample_scales.append(scale)
        if caches and generation_settings is not None:
            for item, marker_id, pose in cache_props(caches, generation_settings, fields, seed,
                                                     forge_credits_chance, entities):
                rows.append((item, False, marker_id, pose))
    prop_start = len(rows)
    if levels is not None and fields is not None and seed is not None and entities is not None:
        from generation_props import scene_props
        fixed_models = {row[2]: row[0] for row in rows[:fixed]}
        prop_fields = dict(fields, difficulty=min(fields["difficulty"], MARKER_QUOTA_LEVELS))
        for item, marker_id, pose in scene_props(settings, units, levels, prop_fields, seed, entities, level_dir):
            # Existing explicit pickup pairs are also available in the
            # standalone metadata. Register each authored source only once.
            if fixed_models.get(marker_id) != item:
                rows.append((item, False, marker_id, pose))
    if not rows:
        return []
    if first_id is None:
        first_id = largest+1
    if first_id <= largest:
        raise ValueError("Marker instance IDs must follow all existing IDs")
    metadata = _models({resource for resource, *_ in rows}, settings)
    poses = np.stack([r[3] for r in rows]).astype(np.float32)
    poses[:, :, 3] = (0., 0., 0., 1.)
    # Props already contain final child matrices. Decomposing those again
    # after parent composition would change their single-precision basis.
    normalize = np.array([fixed <= i < prop_start or r[0] == _FACTORY_RESOURCE for i, r in enumerate(rows)])
    if normalize.any():
        rot = matrix(quaternion(poses[normalize, :3, :3]))
        scales = np.ones(len(rows), np.float32)
        scales[fixed:fixed+len(sample_scales)] = sample_scales
        poses[normalize, :3, :3] = rot*(scales[normalize, None]/_scale(rot))[:, :, None]
    if height is not None:
        ground = np.array([r[1] for r in rows], bool)
        if ground.any():
            xyz = poses[ground, 3, :3]
            if settings.get("game") and settings.get("filediver"):
                # Use a single deterministic traversal for every scene. The
                # nearest prior hull hit shortens the terrain segment.
                stone, limit = rock_heights(settings, units, xyz, fractions=True)
                z = np.maximum(stone, terrain_contact(height, xyz, limit=limit))
            else:
                z = terrain_contact(height, xyz)
            poses[ground, 3, 2] = z
    result = []
    for i, (resource, _, marker_id, _) in enumerate(rows):
        nodes, meshes = metadata[resource]
        result.append(dict(id=first_id+i, hash=f"0x{resource:016x}", unit_id="0x0000000000000000",
                           meshes=meshes, terrains=0, nodes=nodes, level=0,
                           marker_id=marker_id, pose=poses[i].ravel().tolist()))
    return result
