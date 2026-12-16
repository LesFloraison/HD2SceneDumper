"""Read F9 metadata and keep the matched level input separate from the snapshot."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock

from generation_config import GenerationConfig
from generation_seed import _capture_link, decode_seed, derive_fields, extract_seed


_ID = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9]{3}")
_HEADER = ("build", "mod_version", "test_only", "world_count", "landed_event", "terrain",
           "session", "mission_start")
_REPORT = ("status", "level", "verified", "full_fidelity_verified", "test_only", "build",
           "captured_units", "imported_units", "imported_instances", "mesh_assets",
           "hidden_instances", "stamp_origins", "stamp_origins_skipped", "scatter_count",
           "static_tree_count", "procedural_count", "missing_species", "invalid_instances",
           "snapshot_check_passed", "levels_complete", "scatter_complete", "static_trees_complete")
_BAD_INPUT = (KeyError, IndexError, TypeError, ValueError, OSError)


def _date(capture_id):
    if not isinstance(capture_id, str) or not _ID.fullmatch(capture_id):
        raise ValueError("无效的采集目录名称")
    return datetime.strptime(capture_id, "%Y%m%d_%H%M%S_%f")


def _metadata(path, *, prefix=False):
    """Read only the leading summary for large scene and stamp lists."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(2048) if prefix else stream.read()
        if prefix:
            parts = re.split(rb',\s*"(?:camera|unplaced|units|levels)"\s*:', raw, maxsplit=1)
            if len(parts) == 2:
                raw = parts[0] + b"}"
        info = json.loads(raw)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        # A watcher can be writing a report concurrently. Retry on the next refresh.
        return {}


def _digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _check_report(report, link):
    if not isinstance(report, dict) or not isinstance(report.get("source"), dict):
        raise ValueError("开局记录缺少来源")
    if any(report["source"].get(k) != v for k, v in link.items()):
        raise ValueError("开局记录与采集会话不一致")
    if decode_seed(report["seed"]) != report["fields"]:
        raise ValueError("开局记录中的 F3FB 与字段不一致")


def _recipe_differences(source, config):
    if not source or not source.get("recipe"):
        return {}
    try:
        derived = derive_fields(source["recipe"], config=config)
    except _BAD_INPUT:
        return {}
    return {key: dict(logged=value, derived=derived.get(key)) for key, value in source["fields"].items()
            if value != derived.get(key)}


class SceneLibrary:
    def __init__(self, root: Path, config: GenerationConfig | None):
        self.root = Path(root).resolve()
        self.config = config
        self.captures = self.root / "captures"
        self.cache = self.root / "build" / "scene-studio" / "sources"
        self._lock = RLock()

    def _folder(self, capture_id):
        _date(capture_id)
        folder = self.captures / capture_id
        if not folder.is_dir() or folder.resolve() != self.captures.resolve() / capture_id:
            raise ValueError("采集目录不存在或已移动")
        return folder

    def _save(self, target, capture_id, report):
        # Keep the usual --seed JSON shape, including fields and cross-checks.
        data = dict(report, capture_id=capture_id)
        data["cache_sha256"] = _digest(data)
        target.parent.mkdir(parents=True, exist_ok=True)
        out = NamedTemporaryFile("w", dir=target.parent, delete=False, encoding="utf-8")
        tmp = Path(out.name)
        try:
            with out:
                json.dump(data, out, indent=2, allow_nan=False)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)

    def _lookup(self, folder):
        """Return (report, from_cache, warning). Never guess an alternate mission."""
        try:
            link = _capture_link(folder)
        except _BAD_INPUT as exc:
            raise ValueError("采集缺少有效的版本、会话或任务开始记录") from exc
        cache = self.cache / f"{folder.name}.json"
        data = _metadata(cache)
        try:
            checksum = data.pop("cache_sha256", None)
            if checksum and checksum == _digest(data) and data.pop("capture_id", None) == folder.name:
                _check_report(data, link)
                return data, True, None
        except _BAD_INPUT:
            pass
        settings = _metadata(self.root / "settings.json")
        if not settings.get("game"):
            raise ValueError("settings.json 缺少游戏路径，无法查找日志")
        try:
            game = Path(settings["game"])
            hf_root = (self.root / game).resolve().parent
            report = extract_seed(folder, hf_root, config=self.config)
            _check_report(report, link)
        except _BAD_INPUT as exc:
            raise ValueError("未能唯一匹配本局的开局日志，请保留原始会话文件和时间戳目录") from exc
        try:
            self._save(cache, folder.name, report)
        except OSError:
            return report, False, "无法保存开局输入缓存，建议及时导出源头数据"
        return report, False, None

    def source(self, capture_id):
        folder = self._folder(capture_id)
        header = _metadata(folder / "scene.json", prefix=True)
        if header.get("test_only") is not False:
            raise ValueError("请选择已完成采集的正式对局")
        with self._lock:
            return self._lookup(folder)[0]

    def _read(self, folder, detail):
        header = _metadata(folder / "scene.json", prefix=True)
        report = _metadata(folder / "report.json")
        terrain = _metadata(folder / "terrain.json")
        stamps = _metadata(folder / "stamps.json", prefix=True)
        test = header.get("test_only", report.get("test_only")) is True
        status = report.get("status") or ("pending" if header else "capturing")
        level = report.get("level")
        verified = report.get("verified") is True
        path = None
        if isinstance(level, str) and re.fullmatch(r"[A-Za-z0-9_]+", level):
            path = self.root / "UE" / "Content" / "Captures" / level / "Scene.umap"
        exists = bool(path and path.is_file())
        tier = terrain.get("density_tier")
        if type(tier) is not int or not 0 <= tier <= 3:
            tier = None
        issues = []
        if verified and not exists:
            issues.append("UE 地图文件已移动或缺失")
        if report.get("snapshot_check_passed") is False:
            issues.append("快照检查存在差异，验证结果仅供诊断")
        if not test and header and (not header.get("terrain") or not terrain):
            issues.append("缺少地形数据")
        if not test and header and tier is None:
            issues.append("未记录植被密度档位")
        for key, label in (("levels_complete", "关卡"), ("scatter_complete", "植被"),
                           ("static_trees_complete", "静态树")):
            if terrain.get(key, report.get(key)) is False:
                issues.append(f"{label}数据不完整")
        summary = {k: report[k] for k in _REPORT if k in report}
        if detail:
            # Expose only display data. Never publish the window reference,
            # local texture paths or capture metadata to the web client.
            lighting = report.get("lighting")
            if isinstance(lighting, dict):
                profile = lighting.get("sky_colors_preview")
                if isinstance(profile, dict) and profile.get("model") == "captured_surface_v1":
                    local = lighting.get("local_lights", {})
                    clouds = lighting.get("clouds_preview", {})
                    reference = lighting.get("reference", {})
                    summary["rendering"] = dict(
                        night=profile.get("night_amount"), grade=profile.get("grade_estimate"),
                        clouds=clouds.get("layout_source") if isinstance(clouds, dict) else None,
                        point=local.get("point") if isinstance(local, dict) else None,
                        spot=local.get("spot") if isinstance(local, dict) else None,
                        reference=reference.get("status") if isinstance(reference, dict) else None)
        for key, label in (("asset_errors", "资源错误"), ("unmapped", "未映射单位"),
                           ("approximated_materials", "近似材质"), ("unverified_layers", "未核验图层")):
            if isinstance(report.get(key), list):
                count = len(report[key])
                summary[key] = count
                if count and key != "approximated_materials":
                    issues.append(f"{label} {count} 项")

        source, cached, error = None, False, None
        if test:
            error = "测试采集没有正式开局记录"
        elif header.get("test_only") is not False:
            error = "采集尚未完成或元数据不可读"
        else:
            try:
                with self._lock:
                    source, cached, warning = self._lookup(folder)
                if warning:
                    issues.append(warning)
            except ValueError as exc:
                error = str(exc)
        fields = (source or {}).get("fields", {})
        params = {}
        if source:
            checks = source["cross_checks"]
            if checks.get("full_seed_from_recipe") is False:
                issues.append("配方复算与日志不一致，同局验证请使用原始 F3FB")
            elif False in checks.values():
                issues.append("部分开局字段交叉核验不一致，请检查来源")
            if self.config is not None:
                try:
                    params = self.config.parameters(fields)
                except _BAD_INPUT:
                    issues.append("当前配置无法推导该任务的地域和地图类型")
        operation = (source or {}).get("operation", {})
        row = dict(id=folder.name, timestamp=_date(folder.name).isoformat(" ", timespec="milliseconds"),
                   build=header.get("build", report.get("build")), test_only=test, status=status,
                   verified=verified, level=level, map=str(path) if path else None, map_exists=exists,
                   terrain=bool(header.get("terrain") and terrain), density_tier=tier,
                   snapshot_check_passed=report.get("snapshot_check_passed"), issues=issues,
                   imported_instances=report.get("imported_instances"),
                   levels=stamps.get("level_count", report.get("stamp_origins")),
                   procedural=terrain.get("procedural_count", report.get("procedural_count")),
                   static_trees=terrain.get("static_tree_count", report.get("static_tree_count")),
                   source_available=bool(source), source_cached=cached, source_error=error,
                   source_origin=(source or {}).get("source", {}).get("origin"),
                   operation_seed=operation.get("seed"), operation_settings_id=operation.get("operationSettingsId"),
                   mission_index=(source or {}).get("mission", {}).get("missionIndex"),
                   objective_count=len(fields["objective_ids"]) if source else None,
                   region_name=params.get("region_name"), map_type=params.get("map_type"))
        for key in ("planet_settings", "mission_id", "mission_kind", "mission_seed", "difficulty", "race"):
            row[key] = fields.get(key)
        if detail:
            row.update(source_report=source, report_summary=summary,
                       recipe_differences=_recipe_differences(source, self.config),
                       capture_header={k: header[k] for k in _HEADER if k in header})
        return row

    def detail(self, capture_id):
        return self._read(self._folder(capture_id), True)

    def list_captures(self):
        if not self.captures.is_dir():
            return []
        rows = []
        for folder in sorted(self.captures.iterdir(), reverse=True):
            if not _ID.fullmatch(folder.name):
                continue
            try:
                path = self._folder(folder.name)
            except (ValueError, OSError):
                continue
            rows.append(self._read(path, False))
        return rows
