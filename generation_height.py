"""Filter, decode and project terrain assets from authored level layers."""
from dataclasses import dataclass
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np

from decal_bindings import _hash, _levels, _local, _pose
from stingray_hash import id_string64


F = np.float32
_TERRAIN = id_string64("terrain") >> 32
_RACE = {id_string64(name) >> 32: i for i, name in enumerate(("bugs", "cyborg", "illuminate"), 2)}


@dataclass(frozen=True)
class Terrain:
    resource: int
    height: np.ndarray
    material: np.ndarray
    mip_chain: bytes = b""
    scale: float = 1.
    density: np.ndarray | None = None


@dataclass(frozen=True)
class Patch:
    terrain: Terrain
    world: np.ndarray

    def projection(self):
        """Apply the authored XY span to the renderer's half-metre mesh."""
        matrix = np.asarray(self.world, dtype=F)
        if self.terrain.scale != 1.:
            matrix = matrix.copy()
            matrix[:2, :2] *= F(self.terrain.scale)
        return matrix


@dataclass(frozen=True)
class TerrainFilter:
    environments: frozenset
    selected: int
    race: int

    @classmethod
    def from_config(cls, config, fields):
        planet_type = config.planet(fields["planet_settings"]).u32(0x2d0)
        tags = {rec.u32(0): rec.u32(0x64) for rec in config.records("environment_settings")}
        if set(tags) != set(range(17)) or planet_type not in tags:
            raise ValueError("Missing terrain environment tags")
        return cls(frozenset(tags.values()), tags[planet_type], fields["race"])

    def accepts(self, tags):
        # +F44570..+F4463F. The final matching environment and race tags win.
        active, race = True, 0
        for tag in tags:
            if tag in _RACE:
                race = _RACE[tag]
            if tag in self.environments:
                active = tag == self.selected
        return _TERRAIN in tags and active and race in (0, self.race)


def terrain_units(raw, selection=None):
    """Op 47 uses layer tags, not the level's display names."""
    from generation_entities import layers
    if len(raw) < 256:
        raise ValueError("Truncated terrain level")
    key = f"0x{struct.unpack_from('<Q', raw, 0xf0)[0]:016x}"
    for layer in layers(key, raw):
        # A bare diagnostic trace lacks the mission fields and can only
        # resolve the default terrain layer.
        if selection.accepts(layer.tags) if selection else layer.name == _TERRAIN:
            for j in range(layer.first, layer.last):
                resource, *pose = struct.unpack_from("<Q8x10f", raw, 0x110+96*j)
                yield resource, _local(pose)


def terrain_descriptor(raw):
    """Return texture resolution and both IDs for a square terrain unit."""
    return _descriptor(raw)[:3]


def _descriptor(raw):
    if len(raw) < 0x80:
        raise ValueError("Truncated unit")
    table, = struct.unpack_from("<I", raw, 0x68)
    if (not 0x80 <= table <= len(raw)-0x244
            or struct.unpack_from("<II", raw, table) != (1, 8)):
        raise ValueError("Expected one terrain component")
    base = table+8
    bounds = struct.unpack_from("<6f", raw, base)
    height, n, kind = struct.unpack_from("<QII", raw, base+0x44)
    material, m, other = struct.unpack_from("<QII", raw, base+0x22c)
    channels, = struct.unpack_from("<I", raw, base+0x40)
    density = None
    if channels == 3:
        if base+0x5fc > len(raw) or struct.unpack_from("<I", raw, base+0x2c)[0] != 0x5fc:
            raise ValueError("Invalid terrain density texture descriptor")
        density, side, channel = struct.unpack_from("<QII", raw, base+0x414)
        if not density or side != n or channel != 4:
            raise ValueError("Invalid terrain density texture channel")
    elif channels not in (0, 2):
        raise ValueError("Unsupported terrain texture count")
    h = bounds[3]
    if (not 2 <= n <= 4096 or m != n or (kind, other) != (1, 3)
            or not 0 < h <= 1024 or bounds != (-h, -h, 0, h, h, 1000)):
        raise ValueError("Unsupported terrain patch dimensions or channels")
    cells, leaves = n, 1
    while cells > 32 and not cells & 1:
        cells //= 2
        leaves *= 4
    if h != (n-1)*.25 or cells > 64:
        # In some colony assets the geometry spans a different width than
        # a half-metre grid. Validate the resolution against the embedded
        # R16 grid following the quadtree before scaling that mesh.
        tree, nodes, start, size = struct.unpack_from("<4I", raw, base+0x2c)
        if (cells > 255 or nodes != (4*leaves-1)//3 or tree not in (0x414, 0x5fc)
                or start != tree+24*nodes or size != 2*n*n
                or base+start+size > len(raw)):
            raise ValueError("Inconsistent terrain patch dimensions and embedded grid")
    return n, height, material, 4*h/(n-1), density


def _extract(ids, kind, cfg, *, allow_missing_units=False):
    """Use hash IDs from the resource graph, including levels with no known path."""
    fmt = {"unit": "model", "texture": "texture", "entity": "shading-environment"}[kind]
    encoding = "json" if kind == "entity" else "raw"
    tool, game = (Path(cfg[k]).resolve() for k in ("filediver", "game"))
    keys = sorted(ids)
    result = {}
    for start in range(0, len(keys), 256):
        names = [f"0x{i:016x}" for i in keys[start:start+256]]
        pattern = names[0] if len(names) == 1 else "{" + ",".join(names) + "}"
        with TemporaryDirectory() as td:
            mode = "main" if kind == "unit" else "separate"
            run = subprocess.run([str(tool), "-g", str(game), "-o", td, "-i", pattern, "-T", kind,
                                  f"--{fmt}-format", encoding, "--raw-format", mode], cwd=td,
                                 capture_output=True, timeout=300,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if run.returncode:
                raise ValueError(f"Filediver could not read {kind}: {run.stderr[-400:]!r}")
            for path in Path(td).rglob(f"*.{kind}.*"):
                name = path.relative_to(td).as_posix().rsplit(".", 2)[0]
                key = int(name, 16) if name.startswith("0x") else id_string64(name)
                if key not in ids:
                    raise ValueError(f"Unexpected {kind} resource {key:016x}")
                result.setdefault(key, {})[path.suffix] = path.read_bytes()
    if result.keys() != set(ids) and not (kind == "unit" and allow_missing_units and result):
        missing = ", ".join(f"0x{k:016x}" for k in sorted(set(ids)-result.keys()))
        raise ValueError(f"Missing {kind} resources: {missing}")
    return result


def load_patches(stamps, cfg, level_dir=None, *, selection=None):
    """Parse original units and textures before applying the input stamp poses."""
    keys = {_hash(s["hash"]) for s in stamps}
    levels = {}
    if level_dir is not None:
        levels = {key: (level_dir / key[2:]).read_bytes() for key in keys if (level_dir / key[2:]).is_file()}
    levels.update(_levels(keys-levels.keys(), cfg))
    tables = {}
    for key in keys:
        if key not in levels or struct.unpack_from("<Q", levels[key], 0xf0)[0] != int(key, 16):
            raise ValueError(f"Missing or mismatched terrain level {key}")
        tables[key] = list(terrain_units(levels[key], selection))
    units = _extract({uid for rows in tables.values() for uid, _ in rows}, "unit", cfg)
    descriptors = {uid: _descriptor(u[".main"]) for uid, u in units.items()}
    textures = _extract({tex for _, h, m, _, d in descriptors.values()
                         for tex in (h, m, d) if tex is not None}, "texture", cfg)
    library = {}
    for uid, (size, h, m, scale, d) in descriptors.items():
        if struct.unpack_from("<Q", units[uid][".main"], 0x18)[0] != uid:
            raise ValueError("Wrong terrain unit resource")
        raw = textures[h]
        image = raw.get(".stream") or raw[".gpu"]
        height = np.frombuffer(image, "<u2", count=size*size).reshape(size, size)
        material = np.frombuffer(textures[m][".gpu"], "<u4").reshape(size, size)
        density = None
        if d is not None:
            density = np.frombuffer(textures[d][".gpu"], np.uint8).reshape(size, size)
        library[uid] = Terrain(uid, height, material, image, scale, density)
    return [Patch(library[uid], pose @ _pose(stamp["pose"]))
            for stamp in stamps for uid, pose in tables[_hash(stamp["hash"])]]


def patch_uv(patch, size, world):
    """Pixel centres projected into local texture space, in texels."""
    n = patch.terrain.material.shape[0]
    scale = size/world
    pose = patch.world
    if not np.allclose(pose[:3, 2], [0, 0, 1]) or not np.allclose(
            pose[:2, :2] @ pose[:2, :2].T, np.eye(2), atol=1e-5):
        raise ValueError("Expected yaw-only terrain patch")
    x, y = pose[3, :2]
    cx, cy = int(size*.5+x*scale), int(size*.5-y*scale)
    radius = int(n*scale*.36*patch.terrain.scale)+2
    x0, x1 = max(cx-radius, 0), min(size, cx+radius)
    y0, y1 = max(cy-radius, 0), min(size, cy+radius)
    if x1 <= x0 or y1 <= y0:
        return
    dx = (np.arange(x0, x1)[None, :]+.5-size*.5)/scale-x
    dy = (size*.5-np.arange(y0, y1)[:, None]-.5)/scale-y
    density = 2 / patch.terrain.scale
    u = n*.5 + density*(dx*pose[0, 0]+dy*pose[0, 1])
    v = n*.5 - density*(dx*pose[1, 0]+dy*pose[1, 1])
    inside = (u >= 0) & (v >= 0) & (u < n) & (v < n)
    return (slice(y0, y1), slice(x0, x1)), inside, u, v


def _density_texture(patches, size, world, gpu):
    """Project optional type-4 textures into a full-sized R8_UNORM target."""
    resources = {p.terrain.resource: p.terrain for p in patches}
    for terrain in resources.values():
        if terrain.density.dtype != np.uint8 or terrain.density.shape != terrain.material.shape:
            raise ValueError("Expected a matching R8 density texture")
    if gpu is not None:
        if size != 4096 or world != 2048:
            raise ValueError("GPU density projection requires a 4096-square raster of a 2048 m world")
        slots = {key: i for i, key in enumerate(resources)}
        chunks = [struct.pack("<3I", size, len(slots), len(patches))]
        for terrain in resources.values():
            chunks.extend((struct.pack("<I", len(terrain.density)), terrain.density.tobytes()))
        for patch in patches:
            matrix = patch.projection()
            chunks.append(struct.pack("<I8f", slots[patch.terrain.resource], *matrix[:, 0], *matrix[:, 1]))
        result = subprocess.run([str(Path(gpu).resolve(strict=True)), "--density"], input=b"".join(chunks),
                                stdout=subprocess.PIPE, check=True)
        return np.frombuffer(result.stdout, np.uint8).reshape(size, size)
    # Software diagnostic path. Hardware tessellation and R8 rounding differ
    # at sub-tile boundaries and some half-integer filter results.
    image = np.full((size, size), 255, np.uint8)
    for patch in patches:
        projected = patch_uv(patch, size, world)
        if projected is not None:
            window, inside, u, v = projected
            values = np.rint(_bilinear(patch.terrain.density, u, v)).astype(np.uint8)
            np.minimum(image[window], values, out=image[window], where=inside)
    return image


def apply_density(zone, patches, *, world=2048, gpu=None):
    """Apply the terrain_parent_material scatter mask to a fresh op 76 grid.

    The optional R8 texture uses material geometry with linear filtering.
    The material flag is sampled at a half-texel offset on opposite axes.
    """
    if zone.ndim != 2 or zone.shape[0] != zone.shape[1] or zone.dtype != np.dtype("<u4"):
        raise ValueError("Expected a square uint32 zone raster")
    result = zone.copy()
    masked = {}
    textured = []
    for patch in patches:
        terrain = patch.terrain
        if terrain.density is not None:
            textured.append(patch)
        if terrain.resource not in masked:
            masked[terrain.resource] = terrain.material >> 31 != 0
        mask = masked[terrain.resource]
        if not mask.any():
            continue
        projected = patch_uv(patch, len(zone), world)
        if projected is None:
            continue
        window, inside, u, v = projected
        x = np.clip((u-.5).astype(int), 0, len(mask)-1)
        y = np.clip((v+.5).astype(int), 0, len(mask)-1)
        result[window][inside & mask[y, x]] &= np.uint32(0xffffff80)
    if textured:
        density = _density_texture(textured, len(zone), world, gpu)
        changed = density != 255
        # First encode the R8 mask, then unpack and repack the 7-bit value.
        # Multiplication by the rounded reciprocal is not exact division.
        value = (density[changed].astype(F)*F(1/255)*F(127)).astype(np.uint32)
        value = (value.astype(F)*F(1/127)*F(127)).astype(np.uint32)
        current = result[changed]
        result[changed] = (current & np.uint32(0xffffff80)) | np.minimum(current & 127, value)
    return result


def material_coverage(material):
    """Patch mask. Slot 31 is transparent, including its implicit first weight."""
    b = ((material >> 8) & 255).astype(F) * F(1/255)
    c = (material & 255).astype(F) * F(1/255)
    keep = np.where(((material >> 26) & 31) == 31, F(1)-(F(1)-b-c), F(1))
    keep = np.where(((material >> 21) & 31) == 31, keep-b, keep)
    keep = np.where(((material >> 16) & 31) == 31, keep-c, keep)
    return np.clip(keep, F(0), F(1))


def _bilinear(image, u, v):
    """Linear clamp sample, with the first texel centred at (.5, .5)."""
    x = np.clip(u-F(.5), 0, image.shape[1]-1)
    y = np.clip(v-F(.5), 0, image.shape[0]-1)
    i, j = x.astype(int), y.astype(int)
    i1, j1 = np.minimum(i+1, image.shape[1]-1), np.minimum(j+1, image.shape[0]-1)
    dx, dy = (x-i).astype(F), (y-j).astype(F)
    a = image[j, i]*(F(1)-dx) + image[j, i1]*dx
    b = image[j1, i]*(F(1)-dx) + image[j1, i1]*dx
    return a*(F(1)-dy) + b*dy


def merge_height(base, patches, *, world=2048, absolute=False):
    """Experimental patch blend on an R32 base in caller-specified draw order.

    This is the mask/height pair only. It does not render distant terrain,
    apply trample, determine the draw order, or select hardware texture LOD.
    """
    if base.ndim != 2 or base.shape[0] != base.shape[1] or base.dtype != np.dtype("<f4"):
        raise ValueError("Expected a square float32 height field")
    output = base.copy()
    for patch in patches:
        projected = patch_uv(patch, len(base), world)
        if projected is None:
            continue
        window, inside, u, v = projected
        u, v = u[inside], v[inside]
        terrain = patch.terrain
        value = _bilinear(terrain.height, u, v) * F(1/65535) * F(1000) + F(patch.world[3, 2]-500)
        if absolute:
            mask = material_coverage(terrain.material[v.astype(int), u.astype(int)])
            output[window][inside] = output[window][inside]*(F(1)-mask) + value*mask
        else:
            # The relative-height mask vertex shader emits zero clip-space W,
            # collapsing the mask primitive. Only the additive draw survives.
            output[window][inside] += value
    return output


def encode_height(metres):
    return np.rint(np.clip((metres+F(500))*F(.001), F(0), F(1))*F(65535)).astype("<u2")


def render_patches(base, patches, gpu, *, encode=False, vista=None):
    """Render relative terrain and optional projected vista. Return R32 metres or R16_UNORM."""
    if base.shape != (4096, 4096) or base.dtype != np.dtype("<f4") or not np.isfinite(base).all():
        raise ValueError("Expected a 4096 squared float32 height field")
    resources = {p.terrain.resource: p.terrain for p in patches}
    slots = {key: i for i, key in enumerate(resources)}
    chunks = [struct.pack("<3I", len(base), len(slots), len(patches)), base.tobytes()]
    for terrain in resources.values():
        side = len(terrain.height)
        expected = sum(2*(side >> i)**2 for i in range(side.bit_length()))
        if len(terrain.mip_chain) != expected:
            raise ValueError("Expected complete R16 terrain mip chain")
        chunks.extend((struct.pack("<I", side), terrain.mip_chain))
    for patch in patches:
        matrix = patch.projection()
        if matrix.shape != (4, 4) or not np.isfinite(matrix).all() or not np.array_equal(
                matrix[:3, 2], [0, 0, 1]):
            raise ValueError("Only unscaled, flat relative terrain is supported")
        chunks.append(struct.pack("<I9f", slots[patch.terrain.resource], *matrix[:, 0], *matrix[:, 1],
                                  matrix[3, 2]-F(500)))
    args = [str(Path(gpu).resolve(strict=True))]
    if encode:
        args.append("--encode")
    if vista is not None:
        args.append("--vista")
        chunks.append(struct.pack("<ffH", *vista[:3]))
        if len(vista) > 3:
            mesh, = vista[3:]
            triangles = np.asarray(mesh, dtype="<f4")
            if (triangles.shape[1:] != (3, 3) or not 1 <= len(triangles) <= 2_000_000
                    or not np.isfinite(triangles).all()):
                raise ValueError("Invalid vista triangles")
            args.append("--vista-mesh")
            chunks.extend((struct.pack("<I", len(triangles)), triangles.tobytes()))
    result = subprocess.run(args, input=b"".join(chunks), stdout=subprocess.PIPE, check=True)
    return np.frombuffer(result.stdout, "<u2" if encode else "<f4").reshape(base.shape)
