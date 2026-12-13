"""The synthetic bundle exercises migration without any local HD2 dependencies."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings
import zipfile

import studio_bundle as bundle


def digest(data):
    return hashlib.sha256(data).hexdigest()


def example():
    tables = [f"data/generated_{i}.dl_bin" for i in range(19)]
    levels = [f"levels/{i:016x}" for i in range(847)]
    components = [f"visibility/generated_{key}.dl_bin" for key in
                  ("entities", "entity_deltas", "destruction_settings")]
    inputs = {name: name.encode() for name in tables + levels + components}
    hashes = {name: digest(data) for name, data in inputs.items()}
    manifest = dict(build=25480438, tables=19, levels=847, sha256=hashes)
    files = {bundle.CONFIG + name: data for name, data in inputs.items()}
    files[bundle.MANIFEST] = json.dumps(manifest).encode()
    files[bundle.SCATTER] = b'{"biomes":{}}'
    files.update({key: key.encode() for key in bundle.RULES})
    return files, digest(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "新项目"
        self.archive = self.base / "static.zip"
        self.files, signature = example()
        hashes = {key: {digest(self.files[key])} for key in bundle.RULES}
        config = patch.multiple(bundle, INVENTORY_SHA256=signature, RULES=hashes,
                                catalogue=lambda doc: doc["biomes"])
        config.start()
        self.addCleanup(config.stop)

    def write_zip(self, extra=()):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED) as out:
            for name, data in self.files.items():
                out.writestr(name, data)
            for name in extra:
                out.writestr(name, b"unexpected")

    def test_install_check_export_and_repeat(self):
        for name, size in bundle.LABELS.items():
            self.files[name] = bytes(size)
        for name in bundle.STRINGS:
            self.files[name] = b'{"Items":[{"Key":4,"Value":"label"}]}'
        self.write_zip()
        self.assertEqual(bundle.install(self.root, self.archive, dry_run=True), 881)
        self.assertFalse(self.root.exists())
        self.assertEqual(bundle.install(self.root, self.archive), 881)
        self.assertEqual(bundle.check(self.root), 881)
        marker = self.root / bundle.MANIFEST
        old = marker.stat().st_mtime_ns
        self.assertEqual(bundle.install(self.root, self.archive), 881)
        self.assertEqual(marker.stat().st_mtime_ns, old)
        private = self.root / bundle.CONFIG / "private.log"
        private.write_bytes(b"local")
        output = self.base / "folder" / "copy.zip"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(bundle.main(["--root", str(self.root), "pack", "--output", str(output)]), 0)
            self.assertEqual(bundle.main(["check", "--root", str(self.root)]), 0)
        self.assertRaises(FileExistsError, bundle.pack, self.root, output)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(set(archive.namelist()), set(self.files))
            for name, data in self.files.items():
                self.assertEqual(archive.read(name), data)
        level = self.root / bundle.CONFIG / "levels/0000000000000001"
        level.write_bytes(b"changed")
        self.assertEqual(bundle.check(self.root, fast=True), 881)
        self.assertRaisesRegex(ValueError, "SHA-256", bundle.check, self.root)
        self.assertRaises(ValueError, bundle.pack, self.root, self.base / "invalid.zip")
        self.assertFalse((self.base / "invalid.zip").exists())
        level.unlink()
        self.assertRaisesRegex(ValueError, "缺少", bundle.check, self.root, fast=True)
        self.assertEqual(private.read_bytes(), b"local")

    def test_optional_files_can_be_absent_and_conflicts_are_preflighted(self):
        self.write_zip()
        self.assertEqual(bundle.install(self.root, self.archive, dry_run=True), 875)
        existing = self.root / bundle.CONFIG / "visibility/generated_entity_deltas.dl_bin"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"user file")
        for dry_run in (True, False):
            self.assertRaisesRegex(ValueError, "内容不同", bundle.install, self.root, self.archive, dry_run)
        self.assertFalse((self.root / bundle.MANIFEST).exists())
        self.assertEqual(existing.read_bytes(), b"user file")
        existing.rename(existing.with_name("generated_unknown.dl_bin"))
        self.assertRaisesRegex(ValueError, "清单以外", bundle.install, self.root, self.archive)

    def test_unknown_or_duplicate_members_and_links_never_extract(self):
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ("../escape", "C:/outside", r"..\escape", "settings.json",
                     "build/independent-config/input.exe", bundle.MANIFEST, link):
            with self.subTest(name=name), warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                self.write_zip([name])
                self.assertRaises(ValueError, bundle.install, self.root, self.archive)
                self.assertFalse(self.root.exists())
                self.assertFalse((self.base / "escape").exists())

    def test_tampered_or_incomplete_inputs(self):
        for name, data in ((bundle.CONFIG + "mission_rules.json", b"wrong"),
                           (bundle.CONFIG + "levels/0000000000000010", b"wrong"),
                           (bundle.CONFIG + "levels/0000000000000010", None),
                           (bundle.MANIFEST, b'{"build":1,"build":2}'),
                           (bundle.SCATTER, b"{}"), (min(bundle.STRINGS), b"[]"),
                           (min(bundle.LABELS), b"wrong")):
            with self.subTest(name=name), patch.dict(self.files):
                if data is None:
                    self.files.pop(name)
                else:
                    self.files[name] = data
                self.write_zip()
                self.assertRaises(ValueError, bundle.install, self.root, self.archive)
                self.assertFalse(self.root.exists())

    def test_replacing_a_payload_and_its_digest_is_invalid(self):
        doc = json.loads(self.files[bundle.MANIFEST])
        level = "levels/0000000000000000"
        self.files[bundle.CONFIG + level] = b"changed"
        doc["sha256"][level] = digest(b"changed")
        self.files[bundle.MANIFEST] = json.dumps(doc).encode()
        self.write_zip()
        self.assertRaisesRegex(ValueError, "inputs.json", bundle.install, self.root, self.archive)
        self.assertFalse(self.root.exists())

    def test_oversized_member_and_corrupt_zip(self):
        self.files[bundle.SCATTER] = b"x" * (2 * 1024**2 + 1)
        self.write_zip()
        self.assertRaisesRegex(ValueError, "大小异常", bundle.install, self.root, self.archive)
        self.archive.write_bytes(b"not a zip")
        with redirect_stderr(io.StringIO()):
            code = bundle.main(["install", "--archive", str(self.archive), "--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertFalse(self.root.exists())

    def test_destination_link_is_not_followed(self):
        self.root.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        self.write_zip()
        try:
            (self.root / "build").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # Non-developer Windows accounts may not create symbolic links.
            # Exercise the Windows junction branch with an equivalent lstat.
            real = Path.lstat

            def info(path):
                if path == self.root / "build":
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return real(path)

            with patch.object(Path, "lstat", info):
                self.assertRaisesRegex(ValueError, "链接", bundle.install, self.root, self.archive)
        else:
            self.assertRaisesRegex(ValueError, "链接", bundle.install, self.root, self.archive)
        self.assertFalse(list(outside.iterdir()))


class RealBundleTests(unittest.TestCase):
    def test_local_deployment_archive_if_present(self):
        archive = bundle.ROOT / "build/deployment/HD2SceneStudio-25480438-static.zip"
        if not archive.is_file():
            self.skipTest("Local deployment ZIP unavailable")
        with TemporaryDirectory() as tmp:
            self.assertIn(bundle.install(tmp, archive, dry_run=True), range(875, 882))
            self.assertFalse(list(Path(tmp).iterdir()))
