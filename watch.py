"""Watch for newly published HellForge scenes outside the game's process job."""

import argparse
from collections import deque
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parent
CAPTURE = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9]{3}")
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class WatcherBusy(RuntimeError):
    pass


@contextmanager
def singleton(folder):
    """Use a kernel-held lock so that an interrupted watcher never blocks a restart."""
    import msvcrt
    with (folder / ".watch.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise WatcherBusy("A watcher is already running in this workspace.") from exc
        yield  # Closing the handle releases the lock.


def watcher_state(folder):
    """Report only a live lock owner. A previous crash can leave .watch.json behind."""
    if not (folder / ".watch.lock").exists():
        return {"mode": "idle"}
    try:
        with singleton(folder):
            return {"mode": "idle"}
    except WatcherBusy:
        pass
    state = folder / ".watch.json"
    if not state.is_file():
        return {"mode": "starting"}
    info = json.loads(state.read_text(encoding="utf-8"))
    # Older watchers have no workspace field. The launcher also verifies the
    # live Python process's script argument, requiring an absolute path for those.
    if "workspace" in info and Path(info["workspace"]).resolve() != folder.parent.resolve():
        raise RuntimeError("The active watcher belongs to another workspace.")
    if type(info.get("pid")) is not int or info["pid"] <= 0 or not info.get("token"):
        raise RuntimeError("Invalid watcher state file")
    sentinel = folder / ".watch.stop"
    if sentinel.is_file() and sentinel.read_text(encoding="ascii") == info["token"]:
        info["mode"] = "draining"
    return info


def stop_standalone(folder):
    info = watcher_state(folder)
    if info["mode"] == "idle":
        raise RuntimeError("No watcher running")
    if info["mode"] == "draining":
        logging.info("The watcher is already finishing queued conversions.")
        return
    if info["mode"] != "watch":
        raise RuntimeError("This watcher stops automatically after its HellForge session ends.")
    # A stale signal must never stop a subsequent session.
    (folder / ".watch.stop").write_text(info["token"], encoding="ascii")
    logging.info("Requested shutdown. Pending conversions will finish.")


def subdirs(folder):
    # The mod creates the directory before writing the grids. scene.json is
    # the final atomic rename, and is the only publication signal.
    for child in folder.iterdir():
        if not CAPTURE.fullmatch(child.name):
            continue
        try:
            item = child.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(item.st_mode) and not (getattr(item, "st_file_attributes", 0)
                                               & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            yield child


class Queue:
    def __init__(self, folder, converter):
        self.folder = folder
        self.converter = converter
        self.seen = set(subdirs(folder))
        self.pending = deque()
        self.active = None
        self.failures = 0

    def scan(self):
        for directory in sorted(set(subdirs(self.folder)) - self.seen):
            if (directory / "report.json").exists():
                self.seen.add(directory)
                continue
            scene = directory / "scene.json"
            if not scene.is_file():
                continue
            try:
                with scene.open(encoding="utf-8-sig") as stream:
                    metadata = json.load(stream)
            except OSError:
                logging.warning("Cannot read %s yet, retrying", scene)
                continue
            except ValueError:
                logging.exception("Invalid published scene %s", scene)
                self.seen.add(directory)
                self.failures += 1
                continue
            self.seen.add(directory)
            if not isinstance(metadata, dict) or metadata.get("test_only") is not False:
                logging.info("Ignored diagnostic or unmarked capture %s", directory.name)
                continue
            self.pending.append(directory)
            logging.info("Queued %s", directory.name)

    def advance(self):
        """Run one converter at a time while still observing the session and new snapshots."""
        if self.active:
            process, directory = self.active
            code = process.poll()
            if code is None:
                return
            self.active = None
            if code:
                logging.error("Converter exit %s for %s. See conversion.log and export.log", code, directory)
                self.failures += 1
            else:
                logging.info("Finished %s", directory.name)
        while self.pending:
            directory = self.pending.popleft()
            if (directory / "report.json").exists():
                logging.info("Skipped %s, report.json already exists", directory.name)
                continue
            try:
                with (directory / "conversion.log").open("ab") as out:
                    process = subprocess.Popen(
                        [sys.executable, "-u", str(self.converter), str(directory)],
                        cwd=self.converter.parent, stdin=subprocess.DEVNULL, stdout=out,
                        stderr=subprocess.STDOUT, creationflags=HIDDEN)
            except OSError:
                self.failures += 1
                logging.exception("Could not launch converter for %s", directory)
                continue
            self.active = process, directory
            logging.info("Converting %s, PID %s", directory.name, process.pid)
            return


def start_game(cli, folder):
    # --wait makes the CLI a lifetime handle for this particular session.
    # The watcher is already initialized, so even the first F9 is observed.
    with (folder / "hellforge.log").open("wb") as out:
        return subprocess.Popen(
            [str(cli), "play", "--multiplayer", "no", "--war", "open",
             "--local-playfab", "yes", "--engine-log", "yes", "--wait", "yes"],
            cwd=cli.parent, stdin=subprocess.DEVNULL, stdout=out,
            stderr=subprocess.STDOUT, creationflags=HIDDEN)


def monitor(folder, converter, cli, stop, interval=0.75):
    with singleton(folder):
        work = Queue(folder, converter)
        state = folder / ".watch.json"
        sentinel = folder / ".watch.stop"
        token = uuid.uuid4().hex
        info = dict(pid=os.getpid(), token=token, mode="offline" if cli else "watch",
                    workspace=str(converter.parent.resolve()))
        temp = folder / ".watch.tmp"
        temp.write_text(json.dumps(info), encoding="utf-8")
        game = start_game(cli, folder) if cli else None
        temp.replace(state)
        logging.info("Watching %s in %s mode, PID %d", folder, info["mode"], info["pid"])
        try:
            while True:
                ended = game is not None and game.poll() is not None
                if game is None and sentinel.is_file():
                    if sentinel.read_text(encoding="ascii") == token:
                        stop.set()
                work.scan()
                work.advance()
                if ended or (game is None and stop.is_set()):
                    if game is None:
                        sentinel.write_text(token, encoding="ascii")
                    break
                time.sleep(interval)
            logging.info("Stopped accepting new captures, draining queue")
            while work.active or work.pending:
                time.sleep(interval)
                work.advance()
            if game and game.returncode:
                logging.error("HellForge exit %s. See %s", game.returncode, folder / "hellforge.log")
                return 1
            logging.info("Watcher finished with %d conversion errors", work.failures)
            return int(bool(work.failures))
        finally:
            state.unlink(missing_ok=True)
            sentinel.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--play", type=Path, metavar="HELLFORGE_CLI", help="Launch one offline session")
    options.add_argument("--stop", action="store_true", help="Drain and stop the standalone watcher")
    options.add_argument("--status", action="store_true", help="Inspect this workspace's watcher")
    args = parser.parse_args()
    folder = ROOT / "captures"
    if args.status:
        info = watcher_state(folder)
        print(json.dumps({k: info[k] for k in ("mode", "pid", "workspace") if k in info}))
        return 0
    folder.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(folder / "watch.log", encoding="utf-8"),
                                  logging.StreamHandler()])
    try:
        if args.stop:
            stop_standalone(folder)
            return 0
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        return monitor(folder, ROOT / "export_scene.py", args.play.resolve() if args.play else None, stop)
    except Exception:
        logging.exception("Watcher failure")
        return 1


if __name__ == "__main__":
    sys.exit(main())
