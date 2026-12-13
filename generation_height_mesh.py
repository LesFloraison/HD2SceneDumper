"""Stage-local op 60 regular and fine height mesh construction."""
from pathlib import Path
from itertools import chain
import struct
import subprocess

import numpy as np


F = np.float32


def quarter_height(full, gpu):
    """Op 92 GPU reduction of any independently computed 4096² R32 surface."""
    if full.shape != (4096, 4096) or full.dtype != F or not np.isfinite(full).all():
        raise ValueError("Expected finite 4096 squared R32 heights")
    result = subprocess.run([str(Path(gpu).resolve(strict=True)), "quarter"], input=full.tobytes(),
                            stdout=subprocess.PIPE, check=True)
    return np.frombuffer(result.stdout, dtype="<f4").reshape(1024, 1024)


def base_triangles(grid, heights, flags):
    """Fan around the arithmetic mean of edge midpoints. Heights are in metres."""
    if len(heights) != len(grid.vertices) or len(flags) != len(heights):
        raise ValueError("Expected one height and flag per grid vertex")
    z = np.asarray(heights, F)
    xy = np.asarray(grid.vertices, F)
    for links in grid.cells:
        if not links:
            continue
        x, y, h = F(0), F(0), F(0)
        forced = None
        pairs = [grid.edges[e].vertices for e in links]
        for a, b in pairs:
            x += (xy[a, 0]+xy[b, 0])*F(.5)
            y += (xy[a, 1]+xy[b, 1])*F(.5)
            for endpoint in (a, b):
                h += z[endpoint]
                if flags[endpoint] & 2:
                    forced = z[endpoint]
        center = h/F(2*len(pairs)) if forced is None else forced
        for a, b in pairs:
            yield x/F(len(pairs)), y/F(len(pairs)), center
            yield *xy[a], center if flags[a] & 2 else z[a]
            # A flagged first endpoint also forces the second (+F49D8E).
            yield *xy[b], center if (flags[a] | flags[b]) & 2 else z[b]


def fine_triangles(cells, links, edges, heights):
    """Fine mesh uses raw edge endpoints but welded vertex heights."""
    for site, indices in zip(cells, links, strict=True):
        for index in indices:
            a, b, ax, ay, bx, by = edges[index]
            if not 0 <= min(a, b) <= max(a, b) < len(heights):
                raise ValueError("Invalid fine mesh edge")
            yield site
            yield ax, ay, heights[a]
            yield bx, by, heights[b]


def layout_mesh(config, fields, row):
    """Independent op 3 and op 4 data from a generated layout."""
    from generation_routes import predict_routes
    from generation_voronoi import build_diagram
    from generation_voronoi_heights import mesh_heights
    from generation_voronoi_mesh import fine_mesh

    seed = row["seed"]
    params = row["parameters"]
    points = predict_routes(seed, mission_fraction=params["mission_fraction"], margin=params["margin"],
                            world=params["world"], spacing=params["route_spacing"], fraction=params["fraction"])
    routes = build_diagram(points["sites"], points["bounds"], routes=True)
    paths = {int(key): value for key, value in row["road_segments"].items()}
    areas = dict(cells=row["final_cell_types"], groups=row["final_height_groups"], ids=row["final_subregion_ids"])
    merged = dict(merged=row["merged"], order=row["merge_order"])
    sites = row["height_sites"]
    if not sites:
        raise ValueError("Rebuild the layout with --all-sites to include rejected attempts")
    mesh = fine_mesh(routes, paths, sites)
    # The convoy widens roads later. Use only the pre-convoy widths.
    zones = config.records("zone_data")
    widths = {zones[k-1].f32(off) for k in set(areas["cells"]) for off in (0x198, 0x19c)}
    if len(widths) != 1:
        raise ValueError("Variable route widths are unsupported")
    cells, heights = mesh_heights(seed, config, fields, routes, areas, merged, paths,
                                  [widths.pop()]*len(routes.edges), sites, mesh)
    edges = [(*e.vertices, *e.points[0], *e.points[1]) for e in mesh.edges]
    site_xyz = ((*xy, z) for xy, z in zip(mesh.sites, np.concatenate(cells), strict=True))
    return fine_triangles(site_xyz, mesh.cells, edges, heights)


def height_field(config, fields, row, corner_heights, corner_flags, gpu, *, quarter=True):
    """Op 64 smoothed mesh or op 92 quarter-size readback. All heights in metres."""
    from generation_grid import predict_grid
    from generation_voronoi import build_diagram

    params = row["parameters"]
    bounds, sites = predict_grid(params["world"], params["spacing"], params["fraction"])
    regular = base_triangles(build_diagram(sites, bounds), corner_heights, corner_flags)
    return render_height(chain(regular, layout_mesh(config, fields, row)), gpu, smooth=True, quarter=quarter)


def render_height(triangles, gpu, *, size=4096, world=2048, smooth=False, quarter=True):
    """Render additive world heights using the separate D3D11 helper."""
    points = np.asarray(list(triangles), dtype="<f4")
    if (points.ndim != 2 or points.shape[1] != 3 or len(points) % 3 or
            not 0 < size <= 8192 or not 0 < world <= 65536 or not np.isfinite(points).all()):
        raise ValueError("Invalid terrain triangles or dimensions")
    data = np.zeros((len(points), 7), "<f4")
    data[:, :2] = points[:, :2] * F(2/world) - F(1)
    data[:, 2] = points[:, 2]
    payload = struct.pack("<II", size, len(data)) + data.tobytes()
    mode = ("smooth" if quarter else "smooth-full") if smooth else "height"
    result = subprocess.run([str(Path(gpu).resolve(strict=True)), mode], input=payload, check=True,
                            stdout=subprocess.PIPE)
    side = size//4 if smooth and quarter else size
    return np.frombuffer(result.stdout, dtype="<f4").reshape(side, side)
