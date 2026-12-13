"""Move the verified HD2 25480438 static generation inputs between workspaces."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import zipfile
import zlib

import generation_mission_rules as rules
from generation_scatter_tables import catalogue


ROOT = Path(__file__).resolve().parent
CONFIG = "build/independent-config/"
MANIFEST = CONFIG + "inputs.json"
SCATTER = CONFIG + "all_biomes_scatter_rules.json"
RULES = {
    CONFIG + "mission_rules.json": {rules.MISSION_RULES_SHA256, rules.LEGACY_RULES_SHA256},
    CONFIG + "mission_deltas.json": {rules.MISSION_DELTAS_SHA256},
    CONFIG + "mission_modifiers.bin": {rules.MISSION_MODIFIERS_SHA256},
    CONFIG + "structured_distances.bin": {rules.STRUCTURED_DISTANCES_SHA256},
}
LABELS = {".cache/gen/tables.bin": 191568, ".cache/gen/operations.bin": 131072}
STRINGS = {f"build/scene-studio/localization/strings_{table}_{lang}.strings.json"
           for table in ("names", "missions") for lang in ("cn", "us")}
OPTIONAL = LABELS.keys() | STRINGS
# Fingerprint the sorted (relative path, digest) map. An archive cannot substitute
# its own table or level by changing both the payload and its manifest.
INVENTORY_SHA256 = "647578ab9dba509f6cd90687b8cae3b3e79c43a7bd04df963ee0f0b249f7a4fb"
TOTAL_LIMIT = 128 * 1024**2


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("JSON 中有重复字段")
    return result


def _json(data, name):
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"无法解析 {name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"无效的 JSON 对象 {name}")
    return value


def _inventory(raw):
    doc = _json(raw, MANIFEST)
    digests = doc.get("sha256")
    if (doc.keys() != {"build", "tables", "levels", "sha256"}
            or doc.get("build") != 25480438 or doc.get("tables") != 19 or doc.get("levels") != 847
            or not isinstance(digests, dict) or len(digests) != 19 + 847 + 3):
        raise ValueError("inputs.json 应包含 25480438 版的 19 张表、847 个关卡和 3 张组件表")
    canonical = json.dumps(digests, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != INVENTORY_SHA256:
        raise ValueError("inputs.json 中的静态文件名或 SHA-256 与 25480438 不符")
    return {CONFIG + name: digest for name, digest in digests.items()}


def _regular(path):
    """Reject symlinks and Windows reparse points, including directory junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"不允许链接或重解析点 {path}")
    return info


def _check_directories(root, names):
    parents = {p for name in names for p in Path(name).parents}
    for parent in sorted(parents, key=lambda p: len(p.parts)):
        info = _regular(root / parent)
        if info and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"需要目录 {root / parent}")
    # The generator itself rejects extra tables and levels. Ignore unrelated
    # development files, but catch inventory conflicts before installing.
    for folder in ("data", "levels", "visibility"):
        path = root / CONFIG / folder
        if path.exists():
            for item in path.iterdir():
                pattern = r"[0-9a-f]{16}" if folder == "levels" else r"(?i)generated_.*\.dl_bin"
                if re.fullmatch(pattern, item.name) and item.relative_to(root).as_posix() not in names:
                    raise ValueError(f"静态目录中有清单以外的表或关卡 {item}")


def _size(path):
    info = _regular(path)
    if info and not stat.S_ISREG(info.st_mode):
        raise ValueError(f"需要普通文件 {path}")
    return info.st_size if info else None


def _validate(name, data, inventory):
    if name in inventory or name in RULES:
        expected = (inventory[name],) if name in inventory else RULES[name]
        if hashlib.sha256(data).hexdigest() not in expected:
            raise ValueError(f"静态文件 SHA-256 不符 {name}")
    elif name == SCATTER:
        try:
            catalogue(_json(data, name))
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise ValueError(f"群系散布表与 25480438 不符 {name}") from exc
    elif name in STRINGS:
        items = _json(data, name).get("Items")
        if not isinstance(items, list) or not items or any(
                not isinstance(row, dict) or type(row.get("Key")) is not int
                or not isinstance(row.get("Value"), str) for row in items):
            raise ValueError(f"无效的本地化表 {name}")
    elif name in LABELS and len(data) != LABELS[name]:
        raise ValueError(f"无效的名称索引 {name}")


def _entries(source, *, fast=False):
    """Read the same allowlist from a workspace or ZIP, one bounded file at a time."""
    archive = isinstance(source, zipfile.ZipFile)
    if archive:
        entries = source.infolist()
        names = {item.filename for item in entries}
        if len(names) != len(entries) or len(entries) > 875 + len(OPTIONAL):
            raise ValueError("压缩包条目过多或重复")
        for item in entries:
            if (item.orig_filename != item.filename or item.flag_bits & 1
                    or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                    or item.external_attr & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                raise ValueError(f"压缩包包含不受支持的条目 {item.filename!r}")
    else:
        for folder in (source, source / "build", source / CONFIG):
            _regular(folder)
    total = 0

    def read(name, limit):
        nonlocal total
        if archive:
            size = source.getinfo(name).file_size if name in names else None
        else:
            size = _size(source / name)
        if size is None:
            if name in OPTIONAL:
                return None
            raise ValueError(f"缺少静态文件 {name}")
        total += size
        if not 0 < size <= limit or total > TOTAL_LIMIT:
            raise ValueError(f"静态文件大小异常 {name}")
        if fast and name.startswith((CONFIG + "data/", CONFIG + "levels/", CONFIG + "visibility/")):
            return b""
        with (source.open(name) if archive else (source / name).open("rb")) as stream:
            data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError(f"静态文件长度不符 {name}")
        return data

    raw = read(MANIFEST, 128 * 1024)
    inventory = _inventory(raw)
    allowed = inventory.keys() | RULES.keys() | {MANIFEST, SCATTER} | OPTIONAL
    if archive:
        unknown = names - allowed
        if unknown:
            raise ValueError(f"压缩包中有清单外文件 {min(unknown)!r}")
    else:
        _check_directories(source, allowed)
    yield MANIFEST, raw
    for name in sorted(allowed - {MANIFEST}):
        limit = 48 if name == CONFIG + "visibility/generated_entities.dl_bin" else 2
        data = read(name, limit * 1024**2)
        if data is not None:
            if data:
                _validate(name, data, inventory)
            yield name, data


def check(root=ROOT, *, fast=False):
    """Return the file count. Fast mode checks table/level presence without hashing."""
    return sum(1 for _ in _entries(Path(root).absolute(), fast=fast))


def _publish(staged, target):
    # Path.rename on Windows and link on POSIX both fail if the target exists.
    if os.name == "nt":
        staged.rename(target)
    else:
        os.link(staged, target)


def pack(root, output):
    output = Path(output).absolute()
    if output.exists():
        raise FileExistsError(f"输出文件已存在 {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        staged = Path(tmp) / "static.zip"
        with zipfile.ZipFile(staged, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in _entries(Path(root).absolute()):
                archive.writestr(name, data)
            count = len(archive.infolist())
        _publish(staged, output)
    return count


def install(root, archive, dry_run=False):
    """Validate all inputs and check conflicts before publishing any files."""
    root, archive = Path(root).absolute(), Path(archive)
    if archive.stat().st_size > TOTAL_LIMIT:
        raise ValueError("静态压缩包超过 128 MiB")
    try:
        with zipfile.ZipFile(archive) as bundle:
            files = dict(_entries(bundle))
    except (EOFError, zipfile.BadZipFile, zlib.error, NotImplementedError) as exc:
        raise ValueError(f"无效的静态压缩包 {archive}") from exc
    _check_directories(root, files)
    missing = []
    for name, data in files.items():
        target = root / name
        size = _size(target)
        if size is None:
            missing.append(name)
        elif size != len(data) or target.read_bytes() != data:
            raise ValueError(f"本地文件内容不同，已停止安装 {target}")
    if missing and not dry_run:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            for i, name in enumerate(missing):
                (Path(tmp) / str(i)).write_bytes(files[name])
            for i, name in enumerate(missing):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                _publish(Path(tmp) / str(i), target)
    return len(files)


def main(argv=None):
    parser = argparse.ArgumentParser(description="HD2 Scene Studio 25480438 静态配置迁移")
    parser.add_argument("--root", type=Path, default=ROOT, help="项目根目录，默认使用脚本所在目录")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (("pack", "导出静态配置"), ("install", "安装静态配置"), ("check", "校验静态配置")):
        sub = actions.add_parser(action, help=help_text)
        sub.add_argument("--root", type=Path, default=argparse.SUPPRESS, help="项目根目录")
        if action == "pack":
            sub.add_argument("--output", type=Path, required=True, help="新 ZIP 文件")
        elif action == "install":
            sub.add_argument("--archive", type=Path, required=True, help="静态配置 ZIP 文件")
            sub.add_argument("--dry-run", action="store_true", help="检查压缩包和本地冲突，不写入文件")
    args = parser.parse_args(argv)
    try:
        if args.action == "pack":
            count = pack(args.root, args.output)
            message = f"已导出至 {args.output}"
        elif args.action == "install":
            count = install(args.root, args.archive, args.dry_run)
            message = "预检通过，未写入文件" if args.dry_run else f"已安装至 {args.root}"
        else:
            count = check(args.root)
            message = "校验通过"
    except (OSError, ValueError) as exc:
        print(f"静态配置错误 {exc}", file=sys.stderr)
        return 1
    print(f"HD2 25480438 静态配置{message}，共 {count} 个文件，其中可选文件 {count - 875} 个。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
