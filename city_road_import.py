"""Static UE geometry for the two op 168 road shaders in build 25480438.

UVs depend on world placement, and each curved curb has four unique control
points. Keep the scene units intact and bake one mesh per road resource only
when writing a generated import job. No such controls exist in captures.
"""
import hashlib
import json
from pathlib import Path
import struct

import numpy as np

from glb import normalize, write_png
from mesh_tangents import tangents


_MARKINGS = {"lane_mark", "crossing", "stop_line", "center_line"}
_CURBS = {"curb", "curb_corner"}


def _corner(local, corners):
    """Curb VS 0xb59da94840e044e4. Inputs are reflected UE metres."""
    p0, p1 = corners.reshape(2, 2, 2)
    # The game rotates the width vector left. Reflecting Y reverses the turn.
    width = corners[1::2]-corners[::2]
    direction = normalize(width[:, ::-1]*[1, -1])
    length = np.linalg.norm(p1-p0, axis=1, keepdims=True)*1.25
    u, v = direction[:, None, :]*length
    t = local[:, :1]*.5+.5
    s = local[:, 1:2]*.5+.5
    t2 = t*t
    t3 = t2*t
    # Evaluate both edge splines, then interpolate across the road surface.
    curves = ((2*t3-3*t2+1)[:, None]*p0 + (t3-2*t2+t)[:, None]*u
              + (3*t2-2*t3)[:, None]*p1 + (t3-t2)[:, None]*v)
    xy = curves[:, 0]+(curves[:, 1]-curves[:, 0])*s
    derivative = ((6*t2-6*t)*(p0-p1).mean(axis=0) + (3*t2-4*t+1)*u.mean(axis=0)
                  + (3*t2-2*t)*v.mean(axis=0))
    return xy, normalize(derivative), 1-t[:, 0]*length.mean()


def _marking_material(model, extra, material, directory):
    # PS 0x76211ef8a1435cbc clips the raw albedo A at 0.5. Filediver
    # otherwise discards it and connects it to the metallic channel.
    raw = extra["base_color_metal_map"]
    data = model._read_image(extra["normal_xy_ao_rough_map"])
    if data.ndim != 3 or data.shape[2] != 4 or model._read_image(raw).shape != data.shape:
        raise ValueError("Expected paired RGBA city marking textures")
    orm = np.zeros_like(data[:, :, :3])
    orm[:, :, :2] = data[:, :, 2:]
    material.update(albedo=model.texture(raw, directory), masked=True, cutoff=.5, metallic=0,
                    orm=write_png(orm, directory), ao=True, source="city_marking", approximate=True)
    material.pop("key", None)
    material["key"] = "M_" + hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:24]


def _bake(item, units, transforms, role, tile):
    geometry = Path(item["geometry"])
    attrs = Path(item["attributes"])
    data = geometry.read_bytes()
    n, m = struct.unpack_from("<II", data)
    source = np.frombuffer(data, "<f4", n*8, 8).reshape(n, 8)
    triangles = np.frombuffer(data, "<u4", m*4, 8+n*32).reshape(m, 4)
    attributes = np.fromfile(attrs, "<f4").reshape(n, 8+2*(item["uv_channels"]-1))
    count = len(units)
    meshes = np.tile(source, (count, 1, 1))
    local = source[:, :3].astype(float)*.01
    matrices = transforms[:, :3, :3].astype(float)
    xyz = local @ matrices + transforms[:, None, 3, :3]*.01
    if role == "curb_corner":
        for i, unit in enumerate(units):
            points = np.asarray(unit["curb_corners"], float)*[1, -1]
            xy, axis, u = _corner(local, points)
            xyz[i, :, :2] = xy
            meshes[i, :, 6] = u/tile
            # A level bend uses the average curve's tangent frame.
            nx, ny = source[:, 3:5].T
            meshes[i, :, 3:5] = nx[:, None]*axis + ny[:, None]*axis[:, ::-1]*[-1, 1]
    else:
        # Straight curbs use 1-dot(P,X). Marking meshes have a quarter-turn
        # at bind node 3, so the shader's Y is -X after the GLB bind bake.
        along = normalize(matrices[:, 0, :])
        distance = np.einsum("nvc,nc->nv", xyz, along)
        meshes[:, :, 6] = ((1 if role == "curb" else 0)-distance)/tile
        meshes[:, :, 3:6] = normalize(source[:, 3:6] @ matrices)
    meshes[:, :, :3] = xyz*100
    vertices = meshes.reshape(-1, 8)
    faces = np.tile(triangles, (count, 1, 1))
    faces[:, :, :3] += (np.arange(count, dtype="<u4")*n)[:, None, None]
    faces = faces.reshape(-1, 4)
    extra = np.tile(attributes, (count, 1))
    stats = {}
    extra[:, :4] = tangents(vertices[:, :3], vertices[:, 3:6], vertices[:, 6:8],
                           faces[:, :3], None, stats=stats)
    if not np.isfinite(vertices).all() or not np.isfinite(extra).all():
        raise ValueError("Non-finite city road vertex data")
    with geometry.open("wb") as stream:
        stream.write(struct.pack("<II", len(vertices), len(faces)))
        vertices.tofile(stream)
        faces.tofile(stream)
    extra.tofile(attrs)
    item.update(tangent_stats=stats, road_source_units=[u["id"] for u in units],
                road_sha256=dict(geometry=hashlib.sha256(geometry.read_bytes()).hexdigest(),
                                 attributes=hashlib.sha256(attrs.read_bytes()).hexdigest()))


def bake_road_mesh(item, units, transforms, model, directory, report, *, partitioned=False):
    """Return the original transforms for unrecognized or shared resources."""
    roles = {u.get("city_model") for u in units}
    if roles.isdisjoint(_MARKINGS | _CURBS):
        return transforms
    log = report.setdefault("city_road_meshes", dict(baked={}, skipped={},
                            limitations=["no_native_road_comparison", "marking_terrain_damage_mask_missing"]))
    if len(roles) != 1 or partitioned:
        log["skipped"][item["key"]] = "mixed_or_partitioned"
        return transforms
    role = roles.pop()
    materials = item["materials"]
    # Curb GLBs also contain an unused collision material.
    shaders = [m for m in model.doc["materials"] if m.get("name") == materials[0]["name"]]
    expected = "cities_center_line" if role in _MARKINGS else "cities_curbs"
    extra = shaders[0].get("extras", {}) if shaders else {}
    if (len(materials) != 1 or len(shaders) != 1 or materials[0].get("material_override")
            or materials[0].get("texture_overrides")
            or extra.get("filediver_material_name") != "content/env_super_earth/cities/materials/"+expected):
        log["skipped"][item["key"]] = "unknown_or_overridden_shader"
        return transforms
    tile, = extra["tex_coord_tile_distance"]
    if not 0 < tile < np.inf or len(units) != len(transforms):
        raise ValueError("Invalid generated city road instances")
    if role in _MARKINGS:
        _marking_material(model, extra, materials[0], directory)
    _bake(item, units, transforms, role, tile)
    log["baked"][item["key"]] = dict(role=role, source_instances=len(units), tile_metres=tile)
    return np.eye(4, dtype="<f4")[None]
