"""Op 183. Level factory routes against the second quarter-height readback."""
import numpy as np

from generation_city_heights import _midpoints, render_city
from generation_height_mesh import quarter_height
from generation_math import F


def _strip(a, b, width, quarter):
    """+FB8190. Seven ribbons between eight samples per cross-section."""
    dx, dy = b-a
    length = np.sqrt(dx*dx + dy*dy)
    count = min(int(length/F(5)), 64)
    if count < 2:
        return
    normal = np.array([dy/length, -dx/length], F)
    half = F(width)*F(.5)
    t = np.arange(count, dtype=F)[:, None]/F(count)
    centers = a*(F(1)-t) + b*t
    left = _midpoints(quarter, centers-normal*half, 1)
    right = _midpoints(quarter, centers+normal*half, 1)
    low = np.minimum(_midpoints(quarter, centers, 1), np.minimum(left, right))
    dist2 = np.minimum(((centers-a)**2).sum(1), ((centers-b)**2).sum(1))
    u = np.clip((np.sqrt(dist2)-F(10))/F(10), F(0), F(1))
    fade = (((F(6)*u-F(15))*u+F(10))*((u*u)*u))
    vertices = np.empty((count, 8, 4), F)
    # +FB7E60. Relief affects both the inner width and the shoulder mask.
    for start, side, z in ((0, -normal, left), (4, normal, right)):
        strip = vertices[:, start:start+4]
        relief = np.minimum(abs(low-z), F(1))
        inner = F(1)-relief
        w = (half*F(.25))*inner + (half-F(1))*relief
        strip[:, 0, :2] = centers + side*w[:, None]
        strip[:, 1:, :2] = centers[:, None, :] + side*(half-np.array([.5, .25, 0], F))[:, None]
        strip[:, 0, 2] = low
        strip[:, 1, 2] = inner*low + relief*z
        strip[:, 2:, 2] = z[:, None]
        strip[:, 0, 3] = fade
        strip[:, 1, 3] = relief*fade
        strip[:, 2, 3] = (relief*F(.75))*fade
        strip[:, 3, 3] = 0
    # Draw the center first, then the two sets of three shoulder bands.
    pairs = np.array([[0,4], [1,0], [2,1], [3,2], [4,5], [5,6], [6,7]])
    i, j = pairs.T
    indices = np.stack((i, i+8, j, j, i+8, j+8), axis=1)
    indices = indices[None] + (8*np.arange(count-1))[:, None, None]
    return vertices.reshape(-1, 4)[indices].reshape(-1, 3, 4)


def factory_draws(routes, widths, quarter):
    """Use the original endpoints and live widths, omitting one-sided edges."""
    for edge, width in zip(routes.edges, widths, strict=True):
        if width <= 0 or min(edge.cells) < 0:
            continue
        triangles = _strip(*np.asarray(edge.points, F), width, quarter)
        if triangles is not None:
            yield triangles


def level_routes(routes, widths, surface, raster, gpu):
    quarter = quarter_height(surface, raster)
    return render_city(surface, factory_draws(routes, widths, quarter), gpu)
