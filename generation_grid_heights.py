"""Ordinary map regular-grid heights and stamp footprint flags for op 60."""
import numpy as np

from generation_grid import grid_bounds, predict_grid
from generation_math import F, HALF_PI, _center, box_corners, stamp_radius
from generation_merge import apply_crossing_vertices
from generation_passes import pass_seed, retry_seed
from generation_routes import predict_routes
from generation_voronoi import build_diagram
from generation_voronoi_heights import segment_distance
from generation_voronoi_regions import link_locations


def _squared(a, b):
    d = a-b
    return d[..., 0]*d[..., 0] + d[..., 1]*d[..., 1]


def _reference_cells(groups, seed):
    """+F3B7A0. Prefer group 1, then 2, then one cell from the pass stream."""
    low = np.flatnonzero(groups == 1)
    if len(low):
        return low, True
    middle = np.flatnonzero(groups == 2)
    if len(middle):
        return middle, False
    if not len(groups) or seed is None:
        raise ValueError("Missing route cells or attempt seed for the height reference")
    draw = retry_seed(pass_seed(seed, "generate_height_from_locations"))
    return np.array([draw % len(groups)]), False


def _low_distance(xy, owners, routes, groups, low, margin):
    """+F3BC9D / +F3C4D9. Choose a site before computing point-to-edge distances."""
    closest = low[np.sqrt(_squared(xy[:, None], np.asarray(routes.sites, F)[low])).argmin(axis=1)]
    result = np.zeros(len(xy), F)
    for k in np.unique(closest):
        active = (closest == k) & (groups[owners] != 1)
        distance = segment_distance(xy[active], [routes.edges[e].points for e in routes.cells[k]])
        result[active] = np.maximum(distance-margin, F(0))
    return result


def _weights(distance, *, location):
    # The ordinary pipeline writes 512, 10 and 96 to +FC, +100, +104.
    # +F3C6DA evaluates the sixth power as double before rounding to float.
    falloff = np.where(distance < 96, (F(1)-distance/F(96))*F(10), F(1))
    base = F(1)
    if location:
        power = ((F(1)-distance/F(512)).astype(np.float64)**6).astype(F)
        base = np.where(distance < 512, power, F(0))
    return np.where(distance < 0, F(1000), base)*falloff


def _flags(xy, stamps, placements):
    """Protect terrain vertices inside the expanded, oriented level footprints."""
    inside = np.zeros(len(xy), bool)
    for item in placements:
        stamp = stamps[int(item["stamp_id"], 16)]
        x, y, yaw = map(F, (item["x"], item["y"], item["yaw"]))
        for circle in stamp.array(0, 20):
            center = np.array(_center(circle, x, y, yaw-HALF_PI))
            radius = (F(circle.f32(8))+F(2))*F(1.01)
            inside |= _squared(xy, center) < radius*radius
        for rect in stamp.array(16, 28):
            corners = np.asarray(box_corners(rect, x, y, yaw), F)
            offset = xy-corners.mean(axis=0)
            hit = np.ones(len(xy), bool)
            for axis in (corners[1]-corners[0], corners[3]-corners[0]):
                length = np.linalg.norm(axis)
                hit &= abs(offset @ (axis/length)) < (length*F(.5)+F(2))*F(1.01)
            inside |= hit
    return inside.astype(np.uint16)*2


def layout_routes(row, params):
    """Rebuild the final route diagram, including op 164's replacement sites."""
    bounds = grid_bounds(params["world"], params["fraction"])
    sites = row.get("route_sites")
    if not sites:
        route = predict_routes(row["seed"], world=params["world"], spacing=params["route_spacing"],
                               map_type=params.get("map_type", 0), fraction=params["fraction"],
                               mission_fraction=params["mission_fraction"], margin=params["margin"])
        sites = route["sites"]
    routes = build_diagram(sites, bounds, routes=True)
    if params.get("map_type") == 2:
        from generation_finalize_routes import finalize_structured
        routes, _ = finalize_structured(routes, params["world"])
    apply_crossing_vertices(routes, row.get("crossing_vertices", ()))
    return routes


def corner_fields(config, fields, row, *, grid=None, routes=None):
    """Op 146. Produce one height in metres and one u16 flag per grid corner."""
    params = row.get("parameters") or config.parameters(fields)
    # +C20CD4 builds the same op 146 before the separate city passes.
    if params["map_type"] not in (0, 1, 2, 3) or params["world"] != 2048:
        raise ValueError("Unsupported regular grid height settings")
    if grid is None:
        bounds, sites = predict_grid(params["world"], params["spacing"], params["fraction"])
        grid = build_diagram(sites, bounds)
    if routes is None:
        routes = layout_routes(row, params)
    region = config.region(fields)
    groups = np.asarray(row["final_height_groups"])
    owners = np.asarray(row["route_owners"])
    xy = np.asarray(grid.vertices, F)
    locations = row["locations"]
    points = np.array([(l["x"], l["y"]) for l in locations], F).reshape(-1, 2)
    radii = np.array([stamp_radius(config.stamps[k]) if k else 0.
                      for k in (int(l["stamp_id"], 16) for l in locations)], F)
    if (groups.shape != (len(routes.sites),) or owners.shape != (len(xy),)
            or not np.all((owners >= 0) & (owners < len(groups)))):
        raise ValueError("Invalid terrain height groups or route ownership")
    low, has_low = _reference_cells(groups, row.get("seed"))
    margin = F(region.f32(0x40)) if has_low else F(0)
    ramp, maximum = F(region.f32(0x38)), F(region.f32(0x24))
    if not np.isfinite((margin, ramp, maximum)).all() or ramp <= 0:
        raise ValueError("Invalid terrain height ramp")
    linked = np.asarray(link_locations(grid, owners, points), dtype=np.intp)
    heights = _low_distance(points, linked, routes, groups, low, margin)
    heights[radii == 0] = 0
    heights = np.minimum(heights/ramp, F(1))*maximum
    # +F3B9AF / +F3BD89. Without group 1 only the group 2 location
    # targets are below zero. The regular grid contribution stays positive.
    if not has_low:
        heights[groups[linked] == 2] *= F(-1)
    distance = np.sqrt(_squared(xy[:, None], points))-radii
    weights = _weights(distance, location=True)
    numerator = np.zeros(len(xy), F)
    denominator = np.zeros(len(xy), F)
    # Preserve the order of float32 additions, including border placeholders.
    for h, w in zip(heights, weights.T, strict=True):
        numerator += h*w
        denominator += w
    distance = _low_distance(xy, owners, routes, groups, low, margin)
    w = _weights(distance, location=False)
    numerator += np.minimum(distance/ramp, F(1))*maximum*w
    result = numerator/(denominator+w)
    result[groups[owners] == 1] = 0
    return result, _flags(xy, config.stamps, row["location_stamps"])
