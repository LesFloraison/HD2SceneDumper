"""Static currency and sample props from ordinary exploration caches."""
from pathlib import Path
import struct

import numpy as np

from generation_samples import _entity_table
from generation_transforms import compose, matrix
from mission_objectives import _advance
from stingray_hash import id_string64


CACHE_MARKER = id_string64("content/markers/exploration_markers/cache_loot_marker")
_CREDITS = 0x818603ed54533506
_GUARANTEED = id_string64("Guaranteed") >> 32
# Build 25480438 entity -> visual unit, table 4437574d. Other cache groups
# still consume their draws and marker slots, but do not produce scene props.
_PROPS = {
    0x147bd99513726f88: 0x773c4184e4bad0df,
    0x6b72305013c2833f: 0xda3c547d0e0e442f,
    _CREDITS: 0xbd6f4de16b9aedcd,
    0xdefe062c2567c23d: 0xdefe062c2567c23d,
}


def _models(entities):
    if not entities or not Path(entities).is_file():
        return _PROPS
    data = _entity_table(entities, 0x4437574d)
    if len(data) != 0x45640:
        raise ValueError("Unexpected entity model table size")
    result = {}
    for key, index in struct.iter_unpack("<QQ", data[:0xd360]):
        if key in _PROPS:
            if index >= 1692:
                raise ValueError("Invalid cache model index")
            result[key] = struct.unpack_from("<Q", data, 0xd360+index*0x88)[0]
    if result.keys() != _PROPS.keys() or not all(result.values()):
        raise ValueError("Missing cache model")
    return result


def _groups(settings, difficulty, race, chance):
    """+F3A82D. Apply the HellForge launch setting before difficulty filters."""
    if type(chance) is not int or not 0 <= chance <= 100:
        raise ValueError("Expected a Forge Credits chance from 0 to 100")

    def eligible(row):
        low, high = row.u32(8), row.u32(12)
        return (low == 0xffffffff or low <= difficulty) and difficulty <= high

    groups = []
    for group in settings.array(0x90, 0x28):
        if not eligible(group):
            continue
        entries = group.array(0x18, 0x30)
        if group.u32(0) == _GUARANTEED:
            if entries:
                raise ValueError("Guaranteed cache entries are unsupported")
            continue
        weight = group.u32(4)
        # hellforge_modloader +99DDC..+99E7E. Preserve negative automatic
        # weights, scale positive weights before distributing the remainder.
        if any(item.u64(0) == _CREDITS for item in entries):
            weight = chance
        elif chance == 100:
            continue
        elif weight & 0x80000000:
            weight -= 1 << 32
        else:
            weight = weight*(100-chance)//100
        items = [item for item in entries if eligible(item) and item.u32(0x10) in (0, race)]
        groups.append((weight, items[:group.u32(0x10)]))
    remainder = 100 - sum(max(0, w) for w, _ in groups)
    automatic = [i for i, (w, _) in enumerate(groups) if w < 0]
    total = -sum(groups[i][0] for i in automatic)
    if remainder < 0 or (remainder and not automatic):
        raise ValueError("Invalid cache weights")
    left = remainder
    for i in automatic:
        weight, items = groups[i]
        share = left if i == automatic[-1] else -weight*remainder//total
        groups[i] = (share, items)
        left -= share
    return sorted(groups, key=lambda g: g[0])


def _offset(item):
    # +7A0710. Convert local degrees to float half angles before double
    # trigonometry. These rotations compose in Z, Y, X row-vector order.
    angles = np.array([item.f32(0x20+4*k) for k in range(3)], np.float32)
    half = (angles*np.float32(np.pi/180)*np.float32(.5)).astype(np.float64)
    x, y, z = np.sin(half)
    c, d, e = np.cos(half)
    pose = np.eye(4, dtype=np.float32)
    pose[:3, :3] = matrix([e*(d*x)+z*(y*c), e*(y*c)-z*(d*x),
                           z*(d*c)+e*(y*x), e*(d*c)-z*(y*x)])
    pose[3, :3] = [item.f32(0x14+4*k) for k in range(3)]
    return pose


def cache_props(markers, settings, fields, seed, chance, entities=None):
    """Yield model, marker id and root pose before registration."""
    groups = _groups(settings, fields["difficulty"], fields["race"], chance)
    models = _models(entities)
    # Marker selection and reward selection use independent copies of the
    # accepted layout seed. +F3AD20 draws on [0,100] including both ends.
    order = sorted(markers, key=lambda u: u["level"]-1 if u["level"] else u["stamp_index"])
    shuffle = seed
    for i in range(len(order)):
        shuffle = _advance(shuffle)
        j = i + (((shuffle >> 32)*(len(order)-i)) >> 32)
        order[i], order[j] = order[j], order[i]
        seed = _advance(seed)
        roll = ((seed >> 32)*101) >> 32
        for weight, items in groups:
            roll -= weight
            if roll > 0 or not items:
                continue
            seed = _advance(seed)
            item = items[((seed >> 32)*len(items)) >> 32]
            model = models.get(item.u64(0))
            if model is not None:
                marker = order[i]
                pose = compose(_offset(item), np.reshape(marker["pose"], (4, 4)))
                yield model, marker["id"], pose
            break
