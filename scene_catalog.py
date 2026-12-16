"""Local labels and static input choices for the scene studio.

Localization is optional. Only GenerationConfig determines what can be
selected. No translated display string is forwarded to a generation script.
"""
from pathlib import Path
import json
import struct
import subprocess
import tempfile

from generation_config import GenerationConfig, LAYOUT_MISSIONS
from generation_scatter_tables import catalogue
from generation_seed import _PLANETS


_RACES = {2: "终结族", 3: "机器人", 4: "光能族"}
_KINDS = {1: "普通", 2: "歼灭 / 防守", 3: "特殊", 5: "教程", 6: "闪击", 7: "特殊行动", 8: "潜入"}
_REGIONS = {1: "自然地貌", 2: "殖民地", 3: "超大城市", 4: "蜂巢", 5: "工厂"}
_BIOMES = {
    "arctic": "极地", "arctic_coldrocky": "极地岩原", "bug_hiveworld": "虫族蜂巢",
    "cyberstan": "赛博斯坦", "superearth": "超级地球", "sandy": "沙漠",
    "sandy_moon": "月面沙地", "savanna": "稀树草原", "forest": "森林",
    "snowy_forest": "雪林", "coniferous": "针叶林", "deciduous": "落叶林",
    "deciduous_autumn": "秋季落叶林", "magma": "熔岩", "oasis": "绿洲",
    "rocky": "岩地", "moor": "荒原", "moor_arid": "干旱荒原",
    "moor_red": "红色荒原", "moor_tundra": "苔原", "primordial": "原始丛林",
    "primordial_blue": "蓝色原始丛林", "primordial_dead": "枯萎丛林",
    "primordial_purple": "紫色原始丛林", "rift": "裂隙", "rift_active": "活跃裂隙",
    "swamp": "沼泽", "swamp_haunted": "幽暗沼泽",
}
_FILES = [f"strings_{table}_{lang}.strings.json"
          for table in ("names", "missions") for lang in ("cn", "us")]


def _read(path):
    try:
        obj = json.loads(path.read_bytes())
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _extract_labels(settings, folder):
    """On first use, ask the configured Filediver for just four string tables."""
    if not settings.get("filediver") or not settings.get("game"):
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as out:
            subprocess.run([settings["filediver"], "-g", settings["game"], "-o", out,
                            "--no-pager", "-T", "strings", "--text-format", "json",
                            "-i", "localization/strings_{names,missions}_{cn,us}*"],
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=True)
            for name in _FILES:
                temp = Path(out) / "localization" / name
                if _read(temp).get("Items"):
                    temp.replace(folder / name)
    except (OSError, ValueError, subprocess.SubprocessError):
        # The interface can still work with English labels or the numeric keys.
        return


def _strings(root, directory, *, extract=True):
    cache = root / "build/scene-studio/localization"
    paths = (directory / "localization", cache, root / ".cache/gen/localization/localization")
    if extract and any(not any((p / name).is_file() for p in paths) for name in _FILES):
        _extract_labels(_read(root / "settings.json"), cache)
    strings = {"cn": {}, "us": {}}
    for name in _FILES:
        lang = name.split(".")[0][-2:]
        for path in paths:
            rows = _read(path / name).get("Items")
            if isinstance(rows, list) and rows:
                strings[lang].update({r["Key"]: r["Value"].strip() for r in rows
                                      if isinstance(r, dict) and isinstance(r.get("Key"), int)
                                      and isinstance(r.get("Value"), str) and r["Value"].strip()})
                break
    return strings


def _label_keys(directory, filename, count, stride, offset, keys, start=0):
    """Read only the ID and string key columns from the optional static exports."""
    if not keys:
        return {}
    try:
        with (directory / filename).open("rb") as f:
            f.seek(start)
            data = f.read(count * stride)
    except OSError:
        return {}
    if len(data) != count * stride:
        return {}
    labels = {struct.unpack_from("<I", data, pos)[0]: struct.unpack_from("<I", data, pos+offset)[0]
              for pos in range(0, len(data), stride)}
    return labels if labels.keys() == keys.keys() else {}


def _identifier(kind, key):
    return f"{kind} 0x{key:08x}" if type(key) is int else f"未知{kind}"


class SceneCatalog:
    def __init__(self, root: Path, config: GenerationConfig, *, extract=True):
        self.config = config
        root = Path(root)
        directory = config.directory.parent
        strings = _strings(root, directory, extract=extract)
        cn, en = strings["cn"], strings["us"]
        settings = _read(root / "settings.json")
        scatter = settings.get("scatter_rules") or directory / "all_biomes_scatter_rules.json"
        try:
            biomes = {k: v[0] for k, v in catalogue(_read(Path(scatter))).items()}
        except (KeyError, TypeError, ValueError):
            biomes = {}
        self.planets = {}
        for key, record in config.planets.items():
            name_id = record.u32(8)
            fallback_id, fallback = _PLANETS.get(key, (None, None))
            alias = en.get(name_id, fallback if fallback_id == name_id else "") or ""
            name = cn.get(name_id) or alias or _identifier("星球", key)
            biome = biomes.get(record.u32(0x2e8), "")
            self.planets[key] = dict(id=key, name=name, alias=alias, planet_name_id=name_id,
                                     biome=biome, biome_label=_BIOMES.get(biome, biome or "未知群系"))

        self.missions, self.operations, self.objectives = {}, {}, {}
        rules = config.mission_rules
        if not rules:
            return
        # The portable mission projection deliberately omits presentation fields.
        # Use their original static label keys only if the entire ID set matches.
        raw = root / ".cache/gen"
        mission_names = _label_keys(raw, "tables.bin", 162, 0x380, 0x340, rules.missions)
        op_names = _label_keys(raw, "operations.bin", 25, 0x490, 0x24, rules.operations)
        objective_names = _label_keys(raw, "tables.bin", 152, 0xa0, 0x34, rules.objectives,
                                     start=162 * 0x380 + 0xa0)
        for key, row in rules.objectives.items():
            label = objective_names.get(key)
            self.objectives[key] = cn.get(label) or en.get(label) or row["name"]
        for key, row in rules.missions.items():
            label = mission_names.get(key)
            primary = [self.objectives[o] for o, _, _, category, _, _ in row["slots"] if category == 0]
            name = cn.get(label) or en.get(label) or " / ".join(primary) or _identifier("任务", key)
            self.missions[key] = dict(id=key, name=name, alias=en.get(label, ""), kind=row["kind"],
                                      kind_label=_KINDS.get(row["kind"], "特殊"), race=row["race"],
                                      low=row["low"], high=row["high"], flags=list(rules.region_flags(key)))
        for key, row in rules.operations.items():
            if not row["enabled"]:
                continue
            label = op_names.get(key)
            name = cn.get(label) or en.get(label) or _identifier("行动", key)
            self.operations[key] = dict(id=key, name=name, alias=en.get(label, ""), race=row["race"],
                                        low=row["low"], high=row["high"])

    def options(self):
        rules = self.config.mission_rules
        return dict(planets=list(self.planets.values()), operations=list(self.operations.values()),
                    missions=[m for key, m in self.missions.items()
                              if rules.missions[key]["enabled"] and m["kind"] in LAYOUT_MISSIONS],
                    races=[dict(id=k, name=v) for k, v in _RACES.items()],
                    mission_counts=list(rules.mission_counts) if rules else [])

    def describe(self, fields: dict):
        """Labels are still useful for archived seeds lacking a matching mode."""
        pid, mid = fields.get("planet_settings"), fields.get("mission_id")
        planet, mission = self.planets.get(pid, {}), self.missions.get(mid, {})
        data = dict(planet=planet.get("name", _identifier("星球", pid)), planet_alias=planet.get("alias", ""),
                    biome=planet.get("biome", ""), biome_label=planet.get("biome_label", "未知群系"),
                    mission=mission.get("name", _identifier("任务", mid)), mission_alias=mission.get("alias", ""),
                    kind_label=mission.get("kind_label", _KINDS.get(fields.get("mission_kind"), "")),
                    race_name=_RACES.get(fields.get("race"), "未知阵营"), region="", region_flag=None,
                    region_label="", map_type=None,
                    objective_names=[self.objectives.get(o, _identifier("目标", o))
                                     for o in fields.get("objective_ids", [])])
        try:
            variant, _, mode = self.config.selection(fields)
        except (KeyError, ValueError, IndexError, OSError, TypeError):
            return data
        flag = mode.u8(0x1c)
        data.update(region=variant.text(0), region_flag=flag,
                    region_label=_REGIONS.get(flag, ""), map_type=mode.u8(0x1d))
        return data

    def eligible(self, planet: int, branch: int, difficulty: int, race: int, effects: list):
        """Filter by static eligibility. A seed-specific draw may still fail."""
        rules = self.config.mission_rules
        if not rules:
            return dict(operations=[], missions=[])
        if type(difficulty) is not int or not 1 <= difficulty <= len(rules.mission_counts):
            raise ValueError("难度超出静态配置范围")
        if race not in _RACES:
            raise ValueError("请选择敌人阵营")
        flags = self.config.region_flags(planet, branch, effects)
        choices = []
        for key, row in rules.missions.items():
            if (not row["enabled"] or row["kind"] not in LAYOUT_MISSIONS or row["race"] not in (0, race)
                    or not row["low"] <= difficulty <= row["high"]):
                continue
            regions = flags.intersection(rules.region_flags(key))
            if not regions:
                continue
            # Some wildcard missions have a primary restricted to just one region.
            for oid, _, _, category, _, _ in row["slots"]:
                obj = rules.objectives[oid]
                if (category == 0 and obj["low"] <= difficulty <= (obj["high"] or 11)
                        and (not obj["flags"] or regions.intersection(obj["flags"]))):
                    choices.append(key)
                    break
        allowed = set(choices)
        operations = [k for k, row in rules.operations.items()
                      if row["enabled"] and row["race"] == race and row["low"] <= difficulty <= row["high"]
                      and any(mid in allowed for mid, _ in row["entries"])]
        return dict(operations=operations, missions=choices)
