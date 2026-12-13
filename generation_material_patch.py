"""Op 65. Project local material tiles and merge the eight terrain weight maps."""
from pathlib import Path
import struct
import subprocess

import numpy as np


def merge_materials(weights, patches, gpu):
    """Return packed 4096² material.u32 from eight RGBA8 maps and local level patches."""
    if weights.shape not in ((8, 2048, 2048, 4), (8, 4096, 4096, 4)) or weights.dtype != np.uint8:
        raise ValueError("Expected eight square RGBA8 material weight maps")
    resources = {p.terrain.resource: p.terrain for p in patches}
    slots = {key: i for i, key in enumerate(resources)}
    chunks = [struct.pack("<3I", weights.shape[1], len(slots), len(patches)),
              memoryview(np.ascontiguousarray(weights))]
    for terrain in resources.values():
        tile = terrain.material
        if (tile.ndim != 2 or not 2 <= tile.shape[0] <= 4096 or
                tile.shape[0] != tile.shape[1] or tile.dtype != np.uint32):
            raise ValueError("Expected packed u32 material texture")
        chunks.extend((struct.pack("<I", len(tile)), memoryview(np.ascontiguousarray(tile))))
    # The imp_raw_material_render layer is sorted BACK_FRONT. Visit the
    # terrain units in the opposite order to the forward level submission.
    for patch in reversed(patches):
        matrix = np.asarray(patch.world, dtype=np.float32)
        if (matrix.shape != (4, 4) or not np.isfinite(matrix).all()
                or not np.array_equal(matrix[:3, 2], [0, 0, 1])
                or not np.array_equal(matrix[2, :2], [0, 0])):
            raise ValueError("Only flat relative terrain is supported")
        chunks.append(struct.pack("<I8f", slots[patch.terrain.resource], *matrix[:, 0], *matrix[:, 1]))
    args = [str(Path(gpu).resolve(strict=True)), "--materials"]
    # The helper consumes the entire input before writing any output.
    # Stream each map in place to avoid copying the 512 MiB stack twice.
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        with proc.stdin:
            for chunk in chunks:
                proc.stdin.write(chunk)
        output = proc.stdout.read()
        if proc.wait():
            raise subprocess.CalledProcessError(proc.returncode, args)
    return np.frombuffer(output, "<u4").reshape(4096, 4096)
