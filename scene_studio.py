"""Scene Studio desktop UI. Local-only ephemeral HTTP session with a private URL."""
import argparse
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser


def startup_error(message):
    if sys.stderr is None and os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "HD2 Scene Studio", 16)


try:
    from generation_config import GenerationConfig
    from scene_catalog import SceneCatalog
    from scene_library import SceneLibrary
    from scene_maps import terrain_extent, terrain_png
    from studio_health import runtime_checks
    from studio_jobs import Jobs, bounded, effects, plan_input, read, summary
    from studio_window import StudioWindows
    from watch import watcher_state, singleton, WatcherBusy
except ImportError as exc:
    if __name__ == "__main__":
        startup_error(f"无法加载工作台。请检查 settings.json 中的 Python 与 requirements.txt。\n{exc}")
    raise

ROOT = Path(__file__).resolve().parent
BAD = (ValueError, OSError, KeyError, TypeError, IndexError, RuntimeError)
MAX_BODY = 8 * 1024 * 1024


def read_optional(path):
    try:
        doc = read(path)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def tail(path, size=12000):
    try:
        with path.open("rb") as file:
            file.seek(max(0, os.fstat(file.fileno()).st_size-size))
            return file.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def in_root(root, path):
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError("目录不在本工作区中")
    return resolved


class Studio:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.base = self.root / "build/scene-studio"
        self.base.mkdir(exist_ok=True, parents=True)
        self.settings = read_optional(self.root / "settings.json")
        self.config = GenerationConfig(self.root / "build/independent-config/data")
        self.catalog = None
        self.error = ""
        try:
            if not self.config.mission_rules:
                raise ValueError("缺少 mission_rules.json")
            self.catalog = SceneCatalog(self.root, self.config)
            self.options = self.catalog.options()
        except BAD as exc:
            self.error = "独立生成未就绪，仍可使用 F9 采集和 UE 导入。运行 Setup.cmd 选择完整安装。 " + str(exc)
            self.options = {"planets": [], "missions": [], "operations": [], "mission_counts": []}
            self.catalog = None
        self.library = SceneLibrary(self.root, self.config if self.catalog else None)
        self.tables = {key: {item["id"]: item for item in self.options[key]} for key in ("planets", "missions")}
        self.jobs = Jobs(self)
        self._outputs = {}
        self.lock = threading.RLock()

    def annotate(self, row):
        p = self.tables["planets"].get(row.get("planet_settings"), {})
        m = self.tables["missions"].get(row.get("mission_id"), {})
        row.update(planet=p.get("name"), planet_alias=p.get("alias"), biome=p.get("biome"),
                   biome_label=p.get("biome_label"), mission=m.get("name"), mission_alias=m.get("alias"))
        return row

    def captures(self):
        return [self.annotate(row) for row in self.library.list_captures()]

    def capture(self, key):
        row = self.annotate(self.library.detail(key))
        try:
            row["extent"] = terrain_extent(self.root / "captures" / key)
        except BAD:
            row["extent"] = None
        if row.get("source_available") and self.catalog:
            try:
                row.update(self.catalog.describe(row["source_report"]["fields"]))
            except BAD:
                pass
        return row

    def plan(self, data):
        if not self.catalog:
            raise ValueError(self.error)
        plan = plan_input(data, self.config, self.settings)
        plan.update(self.catalog.describe(plan["fields"]))
        return plan

    def diagnostics(self):
        config = self.root / "build/independent-config"
        return dict(checks=runtime_checks(self.root, self.settings),
                    free_gb=round(shutil.disk_usage(self.root).free / (1024**3), 1),
                    root=str(self.root), config=str(config), error=self.error,
                    log=tail(self.root / "captures/watch.log", 3000))

    def status(self):
        try:
            state = watcher_state(self.root / "captures")
        except BAD as exc:
            state = {"mode": "unknown", "error": str(exc)}
        tasks = self.jobs.list()
        for task in tasks:
            if task["status"] == "running":
                progress = read_optional(self.jobs.folder(task["id"]) / "generated/report.json")
                if task["stage"] == "独立生成" and progress.get("status"):
                    task["progress"] = progress["status"]
        return dict(watcher={k: state.get(k) for k in ("mode", "pid", "error")},
                    tasks=tasks, error=self.error)

    def output_id(self, output):
        path = in_root(self.root / "build", output)
        return hashlib.sha256(path.relative_to(self.root).as_posix().encode()).hexdigest()[:24]

    def outputs(self, capture=None):
        with self.lock:
            folders = [self.root / "build" / n for n in ("generalization", "independent")]
            paths = [p for f in folders for p in f.glob("*/independent.json")]
            paths.extend((self.root / "build/f9-check").glob("*/generated/independent.json"))
            paths.extend(self.jobs.base.glob("*/generated/independent.json"))
            rows, known = [], {}
            for path in paths:
                try:
                    id_ = self.output_id(path.parent)
                    doc = read(path)
                    if doc.get("source") != "independent_generation":
                        continue
                    known[id_] = path.parent
                    if capture and (doc["seed"] != capture["source_report"]["seed"] or
                                    doc.get("density_tier") != capture["density_tier"]):
                        continue
                    report = read_optional(path.parent / "report.json")
                    label = path.parent.parent.name if path.parent.name == "generated" else path.parent.name
                    row = dict(id=id_, label=label, density=doc.get("density_tier"), seed=doc.get("seed"),
                               verified=report.get("verified") is True, level=report.get("level"),
                               credits=doc.get("forge_credits_chance"), context=doc.get("context"),
                               created=datetime.fromtimestamp(path.stat().st_mtime).isoformat(" ", timespec="seconds"),
                               instances=report.get("imported_instances"), levels=doc.get("levels"),
                               status=report.get("status", "raw"), region=doc.get("parameters", {}).get("region_name"))
                    row.update({k: doc["fields"][k] for k in ("planet_settings", "mission_id", "difficulty", "race")})
                    rows.append(self.annotate(row))
                except (ValueError, OSError, TypeError, KeyError, AttributeError):
                    continue
            self._outputs = known
            return sorted(rows, key=lambda r: r["created"], reverse=True)

    def output_path(self, key):
        with self.lock:
            if key not in self._outputs:
                self.outputs()
            if key not in self._outputs:
                raise ValueError("没有找到独立场景")
            return in_root(self.root / "build", self._outputs[key])

    def matches(self, key):
        capture = self.capture(key)
        if not capture["source_available"]:
            return {"outputs": [], "reports": []}
        rows = self.outputs(capture)
        matching = {row["id"]: row for row in rows}
        reports = []
        # Associate the earlier PowerShell runs only after checking their reference,
        # generated path, logged seed and graphics density.
        folders = list((self.root / "build/f9-check").glob(key + "-*/verification.json"))
        folders.extend(self.jobs.folder(t["id"]) / "verification.json" for t in self.jobs.list()
                       if t.get("capture") == key and t.get("result"))
        for path in folders:
            try:
                in_root(self.root / "build", path)
                doc = read(path)
                raw = doc["history"]["raw"]
                if Path(raw["reference"]["path"]).resolve() != self.root / "captures" / key:
                    continue
                out = self.output_id(Path(raw["generated"]["path"]))
                if (out not in matching or doc["manifest"]["seed"] != capture["source_report"]["seed"]
                        or doc["manifest"]["density_tier"] != capture["density_tier"]):
                    continue
                if not isinstance(raw.get("terrain"), dict) or not isinstance(doc.get("ue"), dict):
                    continue
                reports.append(dict(key=path.parent.name, output_id=out, result=summary(path),
                              created=datetime.fromtimestamp(path.stat().st_mtime).isoformat(" ", timespec="seconds")))
            except BAD:
                continue
        return {"outputs": rows, "reports": sorted(reports, key=lambda r: r["created"], reverse=True)}

    def report_file(self, capture, key):
        if not any(r["key"] == key for r in self.matches(capture)["reports"]):
            raise ValueError("无此对照报告")
        folder = (self.root / "build/f9-check" / key if key.startswith(capture + "-")
                  else self.jobs.folder(key))
        return in_root(self.root / "build", folder / "verification.json")

    def task(self, key):
        task = self.jobs.get(key)
        folder = self.jobs.folder(key)
        task["log"] = tail(folder / "run.log")
        task["input"] = read_optional(folder / "input.json")
        if task.get("output_id"):
            try:
                path = self.output_path(task["output_id"])
            except ValueError:
                path = folder / "generated"
            task["manifest"] = read_optional(path / "independent.json")
            report = read_optional(path / "report.json")
            task["import_info"] = {k: report.get(k) for k in ("level", "verified", "status",
                                       "imported_instances", "snapshot_check_issues", "full_fidelity_verified")}
            task["import_log"] = tail(path / "export.log", 1800)
        return task

    def reveal(self, data):
        kind, key = data.get("kind"), data.get("key")
        if kind == "capture":
            self.library.detail(key)
            path = self.root / "captures" / key
        elif kind == "output":
            path = self.output_path(key)
        elif kind == "task":
            path = self.jobs.folder(key)
        elif kind == "report":
            path = self.report_file(data["capture"], key).parent
        elif kind in ("captures", "runs", "config"):
            path = {"captures": self.root / "captures", "runs": self.jobs.base,
                    "config": self.config.directory.parent}[kind]
        else:
            raise ValueError("不支持的文件夹")
        path = in_root(self.root, path)
        if not path.is_dir():
            raise ValueError("目录不存在")
        os.startfile(str(path))
        return {"ok": True}

    def request(self, method, route, data):
        if method == "POST":
            if route == "api/plan":
                return self.plan(data)
            if route == "api/eligible" and self.catalog:
                return self.catalog.eligible(bounded(data["planet"], 0, 0xffffffff, "星球"),
                      bounded(data["branch"], 0, 1, "领土分支"), bounded(data["difficulty"], 1, 11, "难度"),
                      bounded(data["race"], 2, 4, "阵营"), effects(data.get("effects", [])))
            if route == "api/jobs":
                return self.jobs.submit(data)
            if route == "api/cancel":
                self.jobs.cancel(data["id"])
                return {"ok": True}
            if route == "api/reveal":
                return self.reveal(data)
            if route == "api/report":
                return read(self.report_file(data["capture"], data["key"]))
        else:
            prefix, _, key = route.rpartition("/")
            views = {"api/status": self.status, "api/config": lambda: self.options, "api/captures": self.captures,
                     "api/diagnostics": self.diagnostics, "api/outputs": self.outputs}
            if route in views:
                return views[route]()
            if prefix == "api/capture":
                return self.capture(key)
            if prefix == "api/matches":
                return self.matches(key)
            if prefix == "api/task":
                return self.task(key)
            if prefix in ("terrain/capture", "terrain/output"):
                if prefix == "terrain/capture":
                    if not re.fullmatch(r"\d{8}_\d{6}_\d{3}", key):
                        raise ValueError("采集编号无效")
                    path = in_root(self.root / "captures", self.root / "captures" / key)
                else:
                    path = self.output_path(key)
                return terrain_png(path, self.base / "maps")
            if prefix in ("preview/reference", "preview/generated"):
                return (self.jobs.folder(key) / (prefix.split("/")[1] + ".png")).read_bytes()
        raise LookupError("不存在的功能")


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # Browsers cancel in-flight thumbnails when switching views.
            pass

    def send_body(self, status, body, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=300" if mime == "image/png" else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; "
                         "form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def track_window(self, marker):
        windows = self.server.windows
        if windows is None:
            return self.send_body(204, b"", "text/event-stream")
        with windows.connection():
            attached = windows.attach(marker)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if attached:
                self.wfile.write(b"data: attached\n\n")
            else:
                # A normal browser tab has no dedicated HWND. EventSource holds
                # this HTTP/1.0 connection until the tab closes, without timers.
                self.wfile.write(b"retry: 1000\ndata: tab\n\n")
                self.connection.settimeout(None)
                self.connection.recv(1)

    def handle_request(self):
        server = self.server
        path = self.path.partition("?")[0]
        if self.headers.get("Host") != server.host or not path.startswith(server.prefix):
            return self.send_error(404)
        route = path[len(server.prefix):]
        data = {}
        try:
            if self.command == "POST":
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    # Drain small rejected bodies so Windows can deliver the error
                    # response before closing the connection with unread data.
                    if 0 < length <= 65536:
                        self.rfile.read(length)
                    return self.send_error(413)
                payload = self.rfile.read(length)
                if (self.headers.get("Origin") != "http://" + server.host or
                        self.headers.get_content_type() != "application/json" or self.headers.get("X-Studio") != "1"):
                    return self.send_error(403)
                data = json.loads(payload)
                if not isinstance(data, dict):
                    raise ValueError("请求参数错误")
            if self.command == "GET":
                window = re.fullmatch(r"api/window(?:/([0-9a-f]{12}))?", route)
                if window:
                    return self.track_window(window.group(1))
            assets = {"": ("index.html", "text/html; charset=utf-8"), "studio.css": ("studio.css", "text/css"),
                      "studio.js": ("studio.js", "text/javascript"), "logo.svg": ("logo.svg", "image/svg+xml")}
            if self.command == "GET" and route in assets:
                if route == "" and server.windows is not None:
                    server.windows.opening()
                name, mime = assets[route]
                return self.send_body(200, (ROOT / "scene_ui" / name).read_bytes(), mime)
            result = server.studio.request(self.command, route, data)
            if isinstance(result, bytes):
                return self.send_body(200, result, "image/png")
            packet = json.dumps(result, allow_nan=False, ensure_ascii=False).encode()
            status = 200
        except ConnectionError:
            return
        except Exception as exc:
            if not isinstance(exc, BAD + (LookupError,)):
                logging.exception("Studio request failed")
            packet = json.dumps({"error": str(exc) or "请求失败"}, ensure_ascii=False).encode()
            status = 400
        self.send_body(status, packet, "application/json; charset=utf-8")

    do_GET = do_POST = handle_request


class StudioServer(ThreadingHTTPServer):
    # A page can request multiple thumbnails while polling for new captures.
    request_queue_size = 32


def server_for(studio, *, no_browser=False):
    server = StudioServer(("127.0.0.1", 0), Handler)
    server.host = "127.0.0.1:" + str(server.server_port)
    server.prefix = "/" + secrets.token_urlsafe(28) + "/"
    server.studio = studio
    server.windows = None if no_browser else StudioWindows()
    return server


def show(url):
    for env, name in (("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
                      ("ProgramFiles", "Google/Chrome/Application/chrome.exe")):
        exe = Path(os.environ.get(env, "")) / name
        if exe.is_file():
            subprocess.Popen([str(exe), "--app=" + url + "?app", "--window-size=1440,936", "--no-first-run"])
            return
    webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Print local URL for manual testing")
    args = parser.parse_args()
    base = ROOT / "build/scene-studio"
    base.mkdir(exist_ok=True, parents=True)
    logging.basicConfig(filename=base / "studio.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    state = base / "server.json"
    try:
        with singleton(base):
            studio = Studio()
            with server_for(studio, no_browser=args.no_browser) as server:
                url = "http://" + server.host + server.prefix
                save_info = {"url": url, "pid": os.getpid()}
                state.write_text(json.dumps(save_info), encoding="utf-8")
                try:
                    logging.info("Studio started (pid=%s, manual=%s)", os.getpid(), args.no_browser)
                    if args.no_browser:
                        print(url, flush=True)
                    else:
                        show(url)
                    server.timeout = 1
                    while server.windows is None or server.windows.alive() or studio.jobs.active():
                        server.handle_request()
                    logging.info("Studio exiting: no open windows or pending jobs")
                finally:
                    state.unlink(missing_ok=True)
    except WatcherBusy:
        info = read_optional(state)
        url = info.get("url", "")
        if not re.fullmatch(r"http://127\.0\.0\.1:\d+/[a-zA-Z0-9_-]{36,44}/", url):
            raise RuntimeError("场景工作台正在启动，请稍后重试")
        if args.no_browser:
            print(url, flush=True)
        else:
            show(url)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        startup_error(str(exc))
        raise
