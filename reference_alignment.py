"""Optional same-camera display calibration of a newly imported F9 scene.

Only a global light/color adjustment is retained. Never project the screenshot
onto geometry. Ignore HUD margins and the character, fit alternate tiles, then
require an improvement on the other tiles in a second real UE viewport.
"""
from hashlib import sha256
import json
import math
import os
import subprocess
from uuid import uuid4

import numpy as np
from PIL import Image


def _tiles(path, aspect, dimensions=None):
    with Image.open(path) as image:
        w, h = image.size
        if (image.format != "PNG" or w < 240 or h < 135 or w*h > 36*1024**2
                or abs(w/h - aspect) > .01*aspect or dimensions and image.size != dimensions):
            raise ValueError("Camera and reference sizes disagree")
        # Area means compare regions rather than edges, tolerant of TAA and
        # small pose differences. Average in displayed color space.
        rgb = np.asarray(image.convert("RGB").resize((32, 20), Image.Resampling.BOX), float)
    y, x = np.mgrid[:20, :32]
    use = (y >= 4) & (y < 17) & (x >= 2) & (x < 30) & ((y < 9) | (abs(x-15.5) > 4))
    cells = rgb[use]
    if cells.mean() < 5 or cells.mean() > 248 or cells.mean(1).std() < 5:
        raise ValueError("Too little image signal to calibrate")
    return cells, ((x+y)[use] % 2 == 0)


def _score(target, rendered, train):
    errors = np.abs(target-rendered).mean(1)
    return dict(fit_mae=float(errors[train].mean()), validation_mae=float(errors[~train].mean()))


def _working_luminance(y, profile):
    """Estimate the pre-grade AP1 level of an SDR tile for UE's smoothstep.

    Approximate the neutral axis of the UE 5.6 film inverse. Only positions
    the blend, never used for the actual error metric or final pixels.
    """
    v = y / 255.
    linear = np.where(v <= .04045, v/12.92, ((v+.055)/1.055)**2.4)
    toe = .374816 * (.9/np.clip(linear, .0001, .8)-1.)**(-.588729)
    shoulder = .227986 * (1.56/(1.04-linear)-1.)**1.02046
    t = np.clip((linear-.35)*10., 0., 1.)
    graded = toe + (shoulder-toe)*t*t*(3.-2.*t)
    gamma = float(np.median(profile.get("gamma", 1.)))
    gain = float(np.median(profile["gain"]))
    return .18 * ((graded/gain)**gamma/.18)**(1./profile.get("contrast", 1.))


def propose(target, baseline, train, gain, profile=None):
    # Compare the spatial ordering of luminance, independent of absolute EV.
    # Strongly unrelated frames (loading screens, map overlay, wrong view)
    # must not drive a global correction.
    y0, y1 = (rgb[train] @ [.2126, .7152, .0722] for rgb in (target, baseline))
    if min(y0.std(), y1.std()) < 5:
        raise ValueError("Insufficient spatial contrast")
    similarity = float(np.corrcoef(y0, y1)[0, 1])
    if not math.isfinite(similarity) or similarity < .45:
        raise ValueError("Reference and captured view are poorly correlated")
    # A robust estimate in stops. Bright sky, clipped lamps and deep
    # shadows carry little information on exposure. Bound overall adaptation
    # separately from white balance. UE renders the actual ACES response.
    mask = (np.minimum(y0, y1) > 13) & (np.maximum(y0, y1) < 235)
    if mask.sum() < len(y0)//4:
        raise ValueError("Too many clipped samples")
    def correction(selection, film=False):
        ratios = (target[train][selection]+6.) / (baseline[train][selection]+6.)
        if film:
            # On UE's toe the response is closer to linear than sRGB.
            # Use the film inverse on both samples before applying EV limits.
            levels = [_working_luminance(frame[train][selection], profile)
                      for frame in (target, baseline)]
            shift = np.median(np.log2(levels[0]/levels[1]), axis=0)
        else:
            shift = np.median(np.log2(ratios), axis=0)*1.95
        ev = float(np.median(shift))
        return np.clip(ev,-1.25,1.25) + np.clip(shift-ev,-.35,.35)

    # Shadows in backlit views often need a lift while the sky is already
    # bright. Estimate two smooth ranges only if both are well represented.
    base = correction(mask)
    highlights = np.zeros(3)
    band = {}
    low, high = mask & (y1 < 145), mask & (y1 > 165)
    if min(low.sum(), high.sum()) >= .15*len(y1):
        base = .25*base + .75*correction(low)
        highlights = np.clip(correction(high)-base, -.75, .75)
    elif profile and mask.sum() >= .5*len(y1):
        # A night sky can sit entirely below the daylight highlight band.
        # Require separated luma populations *and* a different correction.
        # Select both anchors on training samples, leaving validation untouched.
        a, b = np.quantile(y1[mask], [.35, .8])
        low, high = mask & (y1 <= a), mask & (y1 >= b)
        if b-a > 24 and min(low.sum(), high.sum()) >= .1*len(y1):
            near, far = correction(low, True), correction(high, True)
            start, end = np.clip(_working_luminance(np.array([a,b]), profile), .005, 1.)
            if end-start > .015 and np.max(np.abs(near-far)) > .18:
                # Symmetric regularization keeps both ranges within one stop
                # of each other, even in strongly backlit views.
                center = .5*(near+far)
                highlights = np.clip(far-near, -1., 1.)
                base = center - .5*highlights
                band = dict(highlight_start=float(start), highlight_end=float(end))
    return dict(correlation=similarity, before=_score(target, baseline, train),
                gain=np.clip(np.asarray(gain)*np.exp2(base), .25, 3.).tolist(),
                highlight_gain=np.exp2(highlights).tolist(), **band)


def improves(metrics):
    before, after = metrics["before"], metrics["trial"]
    return all(after[k] < before[k] - max(.35, .02*before[k]) for k in ("fit_mae", "validation_mae"))


def _render(cfg, root, folder, job, name, trial=None):
    # A private output file avoids collisions with manual Preview.ps1 runs.
    token = uuid4().hex
    out = root/"UE"/"Saved"/("Alignment_"+token+".png")
    args = [str(cfg["engine"]/"Engine/Binaries/Win64/UnrealEditor-Cmd.exe"),
            str(root/"UE/SceneDumper.uproject"), job["folder"]+"/Scene", "-ScenePreview",
            "-AlignmentProbe="+token, "-RenderOffscreen", "-Windowed", "-ResX=1920", "-ResY=1440",
            "-ForceRes", "-NoLiveCoding", "-unattended", "-NoSound", "-nosplash", "-NoSourceControl",
            "-stdout", "-FullStdOutLogOutput", "-NoCrashDialog", "-NoLogTimes", "-NoP4", "-corelimit=14",
            "-NoRestoreOpenAssetTabs", "-NoSaveConfig", "-NoLoadStartupPackages",
            "-VerticalFOV="+str(job["vertical_fov"]), "-PreviewAspect="+str(job["aspect_ratio"])]
    args.extend("-View"+key+"="+str(v) for key, v in zip(("X","Y","Z","Pitch","Yaw","Roll"), job["camera"], strict=True))
    if trial:
        if "highlight_start" in trial:
            args.extend(["-ProbeStart="+str(trial["highlight_start"]), "-ProbeEnd="+str(trial["highlight_end"])])
        for switch, key in (("ProbeGain", "gain"), ("ProbeHigh", "highlight_gain")):
            args.extend(f"-{switch}{channel}={v}" for channel,v in zip("RGB", trial[key], strict=True))
    log = folder/(name+"-editor.log")
    with log.open("wb") as stream:
        subprocess.run(args, stdout=stream, stderr=subprocess.STDOUT, check=True, timeout=900,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    output = log.read_bytes()
    if any(s in output for s in (b"Failed to compile Material", b": Error:", b"error X")):
        raise RuntimeError(f"Failed to render the captured view, see {log}")
    path = folder/(name+".png")
    out.replace(path)
    return path


def match_reference(cfg, root, folder, job):
    """Return a candidate and proof of its rendered improvement, or a skip reason."""
    source = folder.parent
    profile = job.get("sky_colors", {})
    game = source/"Game.png"
    if profile.get("model") != "captured_surface_v1":
        return None
    if os.environ.get("HD2_SCENE_SKIP_REFERENCE") == "1":
        return dict(status="disabled")
    if not job.get("camera") or not job.get("vertical_fov") or not job.get("aspect_ratio"):
        return dict(status="missing_lens")
    record = source/"reference.json"
    dimensions = None
    if record.exists():
        data = json.loads(record.read_bytes())
        offset = data.get("frame_offset_ms")
        if data.get("status") == "disabled":
            return dict(status="disabled")
        if (data.get("version") != 1 or data.get("source") != "windows_graphics_capture"
                or data.get("format") != "sdr_bgra8" or data.get("status") != "ok"
                or data.get("display_hdr") is True or type(offset) not in (int, float)
                or not abs(offset) <= 1000):
            return dict(status="unusable_reference")
        dimensions = (data["width"],data["height"])
    elif not game.is_file():
        return dict(status="no_reference")
    aspect = job["aspect_ratio"]
    target, train = _tiles(game, aspect, dimensions)
    base = _render(cfg, root, folder, job, "BeforeAlignment")
    baseline, _ = _tiles(base, aspect)
    metrics = propose(target, baseline, train, profile["gain"], profile)
    metrics.update(reference_sha256=sha256(game.read_bytes()).hexdigest(),
                   same_frame_verified=False, source="window" if dimensions else "manual",
                   baseline_gain=profile["gain"], metric="tile mean absolute RGB byte error (0..255)")
    if (max(abs(a-b) for a,b in zip(metrics["gain"], profile["gain"])) < .01
            and max(abs(v-1.) for v in metrics["highlight_gain"]) < .01):
        return dict(metrics, status="already_close")
    trial = _render(cfg, root, folder, job, "TrialAlignment", metrics)
    observed, _ = _tiles(trial, aspect)
    metrics["trial"] = _score(target, observed, train)
    return dict(metrics, status="accepted" if improves(metrics) else "no_improvement")
