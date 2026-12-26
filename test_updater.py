"""Isolated tests of update integrity, download cancellation and rollback."""
import base64
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import install_update
import updater as up


class UpdateTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = Ed25519PrivateKey.generate()
        self.enterContext(patch.object(up, "PUBLIC_KEY", base64.b64encode(self.key.public_key().public_bytes_raw())))
        self.enterContext(patch.object(up, "VERSION", "4.0.1"))
        self.base = "https://github.com/example/EveryTime"
        self.archive = self.bundle()
        self.raw = self.sign(self.archive)
        self.write_tree(self.root, "old")

    def write_tree(self, root, value):
        (root/"_internal").mkdir(parents=True)
        (root/"_internal"/"base_library.zip").write_text(value)
        for name in up.PROGRAM[1:]:
            (root/name).write_text(value)
        (root/"unrelated.txt").write_text("preserve")

    def bundle(self, extra=None):
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name in up.PROGRAM[1:]:
                z.writestr("EveryTime/"+name, "4.1.0" if name=="version.txt" else "new")
            z.writestr("EveryTime/_internal/base_library.zip","new")
            if extra:
                z.writestr(extra,"bad")
        return buf.getvalue()

    def sign(self, blob, ver="4.1.0"):
        data = dict(product=up.PRODUCT,version=ver,notes="测试",size=len(blob),sha256=hashlib.sha256(blob).hexdigest())
        sig = base64.b64encode(self.key.sign(up.canonical(data))).decode()
        return up.canonical(dict(release=data,signature=sig))

    def download(self, archive=None, stopped=None):
        archive = self.archive if archive is None else archive
        with patch.object(up, "fetch",return_value=BytesIO(archive)):
            return up.stage(self.root, self.base, self.raw, lambda p:None, stopped or Event())

    def test_metadata_and_stable_url(self):
        with patch.object(up,"fetch",return_value=BytesIO(self.raw)) as get:
            release, _ = up.check(self.base)
            self.assertTrue(release.newer)
            self.assertEqual(get.call_args.args[0],self.base+"/releases/latest/download/"+up.MANIFEST)
        self.assertEqual(up.location(self.base,release.version),self.base+"/releases/download/v4.1.0/EveryTime-v4.1.0-Windows-x64.zip")
        self.assertGreater(up.version("4.10.0"),up.version("4.9.9"))
        for v in ("4.0.1","4.0.0"):
            self.assertFalse(up.verify(self.sign(self.archive,v)).newer)
        with self.assertRaises(ValueError):
            up.location("http://github.com/example/EveryTime")

    def test_tampered_manifest_or_file(self):
        with self.assertRaises(ValueError):
            up.verify(self.raw.replace(b"4.1.0",b"4.2.0"))
        for data in (self.archive[:-1],b"x"+self.archive[1:]):
            with self.assertRaises(ValueError):
                self.download(data)
        self.assertFalse(list(self.root.glob(".et-update-*")))

    def test_cancel(self):
        stop = Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            self.download(stopped=stop)
        self.assertFalse(list(self.root.glob(".et-update-*")))

    def test_publisher_can_verify_current_version_without_installing(self):
        import release
        from contextlib import redirect_stdout
        from io import StringIO
        rel = up.verify(self.raw)
        self.enterContext(patch.object(up, "VERSION", rel.version))
        self.enterContext(patch.object(release, "VER", rel.version))
        self.enterContext(patch.object(release, "verify", return_value=rel))
        self.enterContext(patch.object(up, "channel", return_value=self.base))
        with self.assertRaisesRegex(ValueError, "无需更新"):
            self.download()
        with patch.object(up, "fetch", side_effect=[BytesIO(self.raw), BytesIO(self.archive)]) as fetch:
            with redirect_stdout(StringIO()):
                release.online()
            self.assertEqual(fetch.call_args.args[0], up.location(self.base, rel.version))
        for bad in (self.archive[:-1], self.archive+b"x", b"x"+self.archive[1:]):
            with patch.object(up, "fetch", side_effect=[BytesIO(self.raw), BytesIO(bad)]):
                with self.assertRaises(ValueError):
                    release.online()

    def test_source_uses_only_explicit_files_and_blocks_sensitive_content(self):
        import release
        # Match release.ROOT even when Windows gives TEMP an 8.3 alias.
        self.enterContext(patch.object(release, "ROOT", self.root.resolve()))
        self.enterContext(patch.object(release, "SOURCE_FILES", ("app.py",)))
        (self.root / "data.db").write_bytes(b"test database")
        (self.root / "app.py").write_text("print('demo')")
        entries = list(release.source_files())
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1], b"print('demo')")
        for value in ("-----BEGIN " + "PRIVATE KEY-----", "C:" + "/Users/example", "ghp_" + "x"*30):
            (self.root / "app.py").write_text(value)
            with self.assertRaises(ValueError):
                list(release.source_files())

    def test_unsafe_paths(self):
        for path in ("../escape","EveryTime/_internal/../x","EveryTime/_internal/C:/foo",
                     "EveryTime/other.exe","EveryTime/_internal/bad\\..\\path","EveryTime/_internal/NUL",
                     "EveryTime/_internal/BASE_LIBRARY.ZIP"):
            archive = self.bundle(path)
            self.raw = self.sign(archive)
            with self.assertRaises(ValueError,msg=path):
                self.download(archive)

    def test_switch(self):
        stage = self.download()
        install_update.unpack(stage)
        install_update.switch(stage,lambda:None)
        self.assertEqual((self.root/"EveryTime.exe").read_text(),"new")
        self.assertEqual((stage/"previous"/"EveryTime.exe").read_text(),"old")
        self.assertEqual((self.root/"unrelated.txt").read_text(),"preserve")

    def test_failed_launch_rolls_back(self):
        stage = self.download()
        install_update.unpack(stage)
        def fail():
            raise RuntimeError("boot failure")
        with self.assertRaises(RuntimeError):
            install_update.switch(stage,fail)
        for name in up.PROGRAM[1:]:
            self.assertEqual((self.root/name).read_text(),"old")
        self.assertEqual((self.root/"_internal"/"base_library.zip").read_text(),"old")
        self.assertEqual((self.root/"unrelated.txt").read_text(),"preserve")

    def test_partial_failure_rolls_back(self):
        stage = self.download()
        install_update.unpack(stage)
        (stage/"new"/"EveryTimeReport.exe").unlink()
        with self.assertRaises(OSError):
            install_update.switch(stage,lambda:None)
        for name in up.PROGRAM[1:]:
            self.assertEqual((self.root/name).read_text(),"old")
        self.assertEqual((self.root/"_internal"/"base_library.zip").read_text(),"old")

    def test_verify_again_before_install(self):
        stage = self.download()
        (stage/"package.zip").write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            install_update.unpack(stage)
        self.assertFalse((stage/"new").exists())
