"""Static six-direction weathering inputs for equipment and capes."""

from pathlib import Path


def _vector(value, size, low=0, high=1):
    return (isinstance(value, list) and len(value) == size
            and all(type(x) in (float, int) and low <= x <= high for x in value))


def bind_special(rec, params, textures):
    """Retain a neutral, editable graph for explicit zeroes, never guess missing weights."""
    if not isinstance(params, dict):
        return "invalid_parameters"
    case = params.get("weathering_special_case")
    if not _vector(case, 1, 0, 255) or case[0] != int(case[0]):
        return "invalid_parameters"
    # Case 2 needs the snow profile and the per-instance melt/wash state.
    if case[0] not in (0, 1):
        return "unsupported_case"
    scale = params.get("weathering_tile_factor")
    if not _vector(scale, 1, 0, 4096) or not scale[0]:
        return "invalid_parameters"
    layer = dict(tile_factor=scale[0], special_case=int(case[0]), runtime_state_captured=False)
    enabled = False
    for name in ("dirt", "special"):
        for suffix in ("positive", "negative"):
            weights = params.get(f"weathering_{name}_weights_{suffix}")
            if not _vector(weights, 3):
                return "unknown_weights"
            layer[f"{name}_{suffix}"] = weights
            enabled |= any(weights)
        file = textures.get("weathering_" + name) if isinstance(textures, dict) else None
        if isinstance(file, Path):
            file = str(file)
        if not isinstance(file, str) or not file.strip() or "\0" in file:
            return "missing_textures"
        layer[name] = file

    # These are the shader's object defaults. Asset captures do not carry
    # the idata rows that can override them during a mission.
    rec["special_weathering"] = layer
    return "bound" if enabled else "zero_weights"
