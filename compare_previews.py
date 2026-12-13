"""Build a local split view from two verified UE jobs and their Preview.ps1 logs."""
import argparse
from html import escape
import json
import os
from pathlib import Path
from string import Template
from urllib.parse import quote

import numpy as np
from PIL import Image


def _load(folder, mode, prefix):
    name = prefix + mode
    log = (folder / (name + "-editor.log")).read_text(encoding="utf-8", errors="replace")
    prefix = "LogInit: Command Line: "
    commands = [line[len(prefix):].split() for line in log.splitlines() if line.startswith(prefix)]
    if len(commands) != 1:
        raise ValueError(f"Missing or ambiguous viewport command in {folder}")
    flags = commands[0]
    if (f"/Game/Captures/{folder.name}/Scene" not in flags or "-ScenePreview" not in flags
            or "-ScenePreviewNoFog" not in flags or ("-ScenePreviewUnlit" in flags) != (mode == "Unlit")):
        raise ValueError(f"Incorrect scene or lighting in {name}")
    pose = []
    for key in ("ViewX", "ViewY", "ViewZ", "ViewPitch", "ViewYaw", "ViewRoll", "VerticalFOV", "PreviewAspect"):
        entries = [float(v.split("=")[1]) for v in flags if v.startswith("-"+key+"=")]
        if len(entries) > 1 or (not entries and len(pose) < 6) or not np.isfinite(entries).all():
            raise ValueError(f"Invalid {key} in {name}")
        pose.append(entries[0] if entries else None)
    path = folder / (name + ".png")
    with Image.open(path) as image:
        if image.format != "PNG" or image.mode not in ("RGB", "RGBA"):
            raise ValueError(f"Expected an RGB viewport in {path}")
        return path, pose, np.asarray(image, dtype=np.int16)[:, :, :3]


def _link(path, directory):
    return escape(quote(Path(os.path.relpath(path, directory)).as_posix()), quote=True)


def _views(ue, directory, prefix="Independent"):
    folders = [Path(ue[side]["job"]).resolve().parent for side in ("reference", "generated")]
    if folders[0] == folders[1] or ue["same_job"]:
        raise ValueError("Expected two different UE jobs")
    pose = shape = None
    data = {}
    for mode in ("Lit", "Unlit"):
        pair = [_load(folder, mode, prefix) for folder in folders]
        for side, (path, camera, pixels) in zip(("reference", "generated"), pair):
            if pose is None:
                pose, shape = camera, pixels.shape
            if pose != camera or shape != pixels.shape:
                raise ValueError("Viewport poses, projection settings or dimensions differ")
            data[mode+side] = _link(path, directory)
        diff = np.abs(pair[0][2]-pair[1][2])
        mean = diff.mean()
        worst = diff.max(axis=2)
        similar = (worst <= 5).mean()
        data[mode+"error"] = f"{mean:.3g}" if 0 < mean < .001 else f"{mean:.3f}"
        data[mode+"similar"] = f"{similar:.6%}" if .99995 <= similar < 1 else f"{similar:.2%}"
        data[mode+"changed"] = f"{np.count_nonzero(worst):,}"
    data.update(width=shape[1], height=shape[0],
                camera=" / ".join(f"{v/100:g}" for v in pose[:3]),
                angles=" / ".join(f"{v:g}" for v in pose[3:6]))
    return data


def _metrics(report):
    def matches(row):
        return f'{row["exact_matches"]:,} / {row["reference"]:,}'

    def summary(key):
        metrics = report[key]["raw"]
        raster = [f'{metrics["terrain"][field]["different_samples"]:,}' for field in ("height", "zone", "material")]
        return [*raster, matches(metrics["stamps"]), matches(metrics["scatter"]["procedural"]),
                matches(metrics["scatter"]["static_trees"]), matches(metrics["level_units"]),
                matches(metrics["unassociated_units"])]

    labels = ["高度差异像素", "分区差异像素", "材质差异像素", "地块", "程序化实例", "静态树", "关卡物件", "其他单位"]
    rows = "".join(f"<tr><th>{label}</th><td>{control}</td><td>{history}</td></tr>"
                   for label, control, history in zip(labels, summary("control"), summary("history"), strict=True))
    table = report["ue"]["instances"]
    return dict(rows=rows, count=f'{table["generated"]:,}', overlap=matches(table),
                seed=f'{report["manifest"]["effective_seed"]:08x}',
                build=int(report["manifest"]["build"]),
                verdict="全部一致" if report["all_compared_records_exact"] else "仍有差异")


def render(path, *, close=False, paired=False):
    report = json.loads(path.read_bytes())
    for side in ("reference", "generated"):
        raw = Path(report["history"]["raw"][side]["path"]).resolve()
        if Path(report["ue"][side]["job"]).resolve().parent.parent != raw:
            raise ValueError("UE jobs and raw comparison use different scene directories")
    template = Template(Path(__file__).with_name("compare_previews.html").read_text(encoding="utf-8"))
    switch = ""
    if close:
        switch = '<a href="Compare.html">查看俯瞰图</a>'
    elif paired:
        switch = '<a href="CompareClose.html">查看近景</a>'
    view = _views(report["ue"], path.parent, "Close" if close else "Independent")
    return template.substitute(**_metrics(report), **view, switch=switch,
                               report=_link(path, path.parent))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("verification", type=Path, help="verify_independent.py --history ... --ue output")
    parser.add_argument("--close", action="store_true", help="Also validate CloseLit and CloseUnlit and link both views")
    args = parser.parse_args()
    path = args.verification.resolve()
    dest = path.with_name("Compare.html")
    detail = path.with_name("CompareClose.html")
    if path in (dest, detail):
        parser.error("Expected a JSON report")
    try:
        overview = render(path, paired=args.close)
        if args.close:
            close = render(path, close=True)
            detail.write_text(close, encoding="utf-8")
            print(detail)
        dest.write_text(overview, encoding="utf-8")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(dest)


if __name__ == "__main__":
    main()
