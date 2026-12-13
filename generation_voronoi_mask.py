"""Op 147. Rasterize low route cells, then build a deterministic scalar field."""
import numpy as np
from numpy import float32 as F

from generation_material import _pixels


def scalar_field(inside):
    """filter_compute SCALAR_FIELD, OUTPUT_UNORM, DETERMINISTIC, PRESERVE_INSIDE."""
    inside = np.asarray(inside, bool)
    if inside.ndim != 2 or not inside.size:
        raise ValueError("Expected a nonempty mask")
    nearest = np.full(inside.shape, F(8))
    padded = np.pad(inside, 8, mode="edge")
    # Squared lengths are small integers. Use the shader's single Newton step.
    d2 = np.arange(129, dtype=F)
    inverse = (np.uint32(0x5f375a86) - (d2.view(np.uint32) >> 1)).view(F)
    distance = d2 * ((F(1.5) - F(.5) * d2 * (inverse * inverse)) * inverse)
    rows, cols = inside.shape
    for i in range(16):
        for j in range(16):
            other = padded[i:i+rows, j:j+cols]
            d = distance[(i-8)**2 + (j-8)**2]
            np.minimum(nearest, d, out=nearest, where=inside != other)
    value = np.where(inside, F(1), F(1) - (nearest-F(.5))*F(1/7.5))
    return np.rint(value*F(255)).astype(np.uint8)


def make_mask(routes, areas, *, world=2048):
    """+F3C870 emits a fan of site and unwelded endpoints for group 1 only."""
    if not 0 < world <= 65536:
        raise ValueError("Invalid world size")
    image = np.zeros((512, 512), bool)
    for site, links, group in zip(routes.sites, routes.cells, areas["groups"], strict=True):
        if group != 1:
            continue
        for link in links:
            projected = _pixels((site, *routes.edges[link].points), 512, world)
            if projected is not None:
                window, pixels, _ = projected
                image[window] |= pixels
    # Two successive 2x2 MAX reductions.
    return scalar_field(image.reshape(128, 4, 128, 4).any(axis=(1, 3)))


def sample_mask(texture, xy, *, world=2048):
    """Sample interpolated mask values at generator-space coordinates."""
    if texture.dtype != np.uint8 or texture.ndim != 2 or not texture.size or world <= 0:
        raise ValueError("Expected an R8 lookup texture and positive world size")
    h, w = texture.shape
    uv = np.clip(np.asarray(xy, F).reshape(-1, 2) / F(world), 0, 1)
    px, py = uv[:, 0]*F(w-1), uv[:, 1]*F(h-1)
    i, j = px.astype(np.int32), py.astype(np.int32)
    k, row = np.minimum(i+1, w-1), h-1-j
    fx, fy = px-i.astype(F), py-j.astype(F)
    data = texture.astype(F) / F(255)

    def line(y):
        return data[y, i]*(F(1)-fx) + data[y, k]*fx

    return line(row)*(F(1)-fy) + line(np.maximum(row-1, 0))*fy
