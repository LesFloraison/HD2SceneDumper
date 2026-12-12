"""Resolve a standard perspective lens from a validated native node capture."""

import math

import numpy as np


def resolve_projection(scene, nodes):
    """Prefer an exact match. Handle one moving main-world perspective camera.

    The pose may come from an auxiliary pass. The SDK's default back-buffer
    dimensions do not identify the viewport that rendered that pass.
    """
    if nodes is None or scene.get("build") != "25480438" or scene.get("camera") is None:
        return {}
    meta = nodes.metadata
    if (meta.get("build") != scene["build"] or meta.get("camera_getter_available") is not True
            or meta.get("camera_source") != "MainWorld.last_render_pose" or meta.get("skipped_units")):
        return {}
    pose = np.asarray(scene["camera"], dtype="<f4")
    if pose.shape != (16,) or not np.isfinite(pose).all():
        return {}
    matches = []
    candidates = []
    count = 0
    for group in meta["camera_units"]:
        if group["count"] != len(group["cameras"]):
            return {}  # An unbound camera could be another match.
        for camera in group["cameras"]:
            count += 1
            same = np.array_equal(np.asarray(camera["pose"], dtype="<f4"), pose)
            if camera.get("matches_last_render") is not same:
                return {}
            if same:
                matches.append((group["unit"], camera))
            # A distant orthographic pass (e.g. the overhead map) cannot
            # provide a lens for the archived perspective view. Keep exact
            # matches, nearby passes and unknown modes in the ambiguity test.
            kind, mode = camera.get("projection_type"), camera.get("frustum_mode")
            if not (type(kind) is int and kind == 0 and type(mode) is int and mode == 1
                    and np.linalg.norm(pose[12:15] - np.asarray(camera["pose"][12:15])) > .005):
                candidates.append((group["unit"], camera))
    if count != meta["validated_camera_count"]:
        return {}
    evidence = {}
    if len(candidates) == 1 and not matches:
        # In a moving shot the last completed render can precede the tick's
        # unit pose. Do not replace the archived render pose. Accept only a
        # single root camera of the known resource within 5 mm and 0.1 deg.
        unit, c = candidates[0]
        roots = [u for u in scene.get("units", []) if u["id"] == unit]
        if (len(roots) != 1 or roots[0]["hash"] != "0x465f4895f3dc98d1" or c["node"] != 0
                or not np.array_equal(np.asarray(roots[0]["pose"], "<f4"), np.asarray(c["pose"], "<f4"))):
            return {}
        # Compare both serialized poses at the same precision. Rounding
        # just one to float32 can introduce motion at large coordinates.
        a = np.asarray(scene["camera"], float).reshape(4, 4)
        b = np.asarray(c["pose"], float).reshape(4, 4)
        for frame in (a, b):
            if (not np.allclose(frame[:, 3], [0, 0, 0, 1], atol=1e-6, rtol=0)
                    or not np.allclose(frame[:3, :3] @ frame[:3, :3].T, np.eye(3), atol=1e-5)
                    or np.linalg.det(frame[:3, :3]) < 0):
                return {}
        mm = float(np.linalg.norm(a[3, :3]-b[3, :3])*1000)
        degrees = math.degrees(2*math.asin(min(1., np.linalg.norm(a[:3, :3]-b[:3, :3])/math.sqrt(8))))
        if mm > 5 or degrees > .1:
            return {}
        evidence.update(pose_delta_mm=mm, pose_delta_degrees=degrees, exact_match=False)
        if count > 1:
            evidence["excluded_orthographic_cameras"] = count - 1
        matches.append((unit, c))
    if len(matches) != 1:
        return {}
    unit, camera = matches[0]
    # SDK CameraWorldToScreen and CameraSyncFrustum document +0x30..0x53.
    # The archived run37 projection builder (main+0x4cdb10) uses
    # near * tan(vertical_fov / 2) only for perspective with mode 0.
    # Modes 1 and 2 supply their own frustum, leaving +0x34 unused.
    kind, mode = camera.get("projection_type"), camera.get("frustum_mode")
    if type(kind) is not int or kind != 1 or type(mode) is not int or mode != 0:
        return {}
    fov = camera["vertical_fov"]
    if (type(fov) not in (float, int) or not 0 < fov < math.pi
            or not 0 < camera["near"] < camera["far"] < math.inf):
        return {}
    source = "last_render_pose_match"
    if evidence:
        source = "nearby_single_camera" if count == 1 else "nearby_unique_perspective"
    result = dict(vertical_fov_degrees=math.degrees(fov), camera_unit=unit, camera_index=camera["index"],
                  projection_source=source,
                  active_camera_verified=False, **evidence)
    size = meta.get("back_buffer_size")
    if (isinstance(size, list) and len(size) == 2
            and all(type(n) is int and 0 < n <= 65535 for n in size)):
        result.update(aspect_ratio=size[0] / size[1], aspect_ratio_source="default_back_buffer",
                      viewport_size_verified=False)
    return result
