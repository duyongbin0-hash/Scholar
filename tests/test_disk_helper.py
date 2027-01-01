"""Rules of the root storage helper, on fake folders. Linux only: python tests/test_disk_helper.py"""
import importlib.util, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

HELPER = Path(os.environ.get("HELPER", Path(__file__).resolve().parent.parent / "deploy/scholar_disk.py"))
spec = importlib.util.spec_from_file_location("scholar_disk", HELPER)
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
OLD = time.time() - 30 * 86400


class HelperTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="scholar-helper-test-", dir="/var/tmp")
        self.addCleanup(self._dir.cleanup)
        root = Path(self._dir.name)
        for n in ("home/下载", "tmp", "etc", "outside"):
            (root / n).mkdir(parents=True)
        h.HOME, h.TMP, h.DOWNLOADS = str(root / "home"), str(root / "tmp"), str(root / "home/下载")
        h.APT, h.CONFIG_DIRS = str(root / "apt"), [str(root / "etc")]
        h.scan_sizes = lambda: {str(p): 20 * 1024**2 for p in root.rglob("*") if p.exists()}
        self.root = root

    def make(self, rel, old=True):
        p = self.root / rel
        p.mkdir(parents=True)
        (p / "data.bin").write_bytes(b"x" * 1000)
        if old:
            os.utime(p, (OLD, OLD))
        return p

    def names(self):
        return {Path(i["path"]).name for i in h.find_cleanable(h.scan_sizes())}

    def test_only_rule_matches_are_listed(self):
        for rel in ("home/release-1.8-upload.tar.gz", "home/maze-web-backup-2026", "home/game-1.8-stage", "home/下载/电影", "tmp/old"):
            self.make(rel)
        for rel in ("home/personal-site", "home/planner", "home/.codex", "home/backups", "outside/release-9"):
            self.make(rel)
        self.make("tmp/new", old=False)
        (self.root / "home/release-link").symlink_to(self.root / "outside/release-9")
        self.assertEqual(self.names(), {"release-1.8-upload.tar.gz", "maze-web-backup-2026", "game-1.8-stage", "电影", "old"})

    def test_used_or_configured_items_are_hidden(self):
        self.make("home/release-open"), self.make("home/release-conf"), self.make("home/release-conf2")
        (self.root / "etc/x.service").write_text(f"ExecStart={self.root}/home/release-conf/run\n")
        p = subprocess.Popen(["sleep", "30"], cwd=self.root / "home/release-open")
        try:
            time.sleep(0.2)
            self.assertEqual(self.names(), {"release-conf2"})
        finally:
            p.kill(), p.wait()

    def test_delete(self):
        keep, gone = self.make("home/release-keep"), self.make("home/release-gone")
        (gone / "link").symlink_to(self.root / "outside")
        (self.root / "outside/precious").write_text("x")
        ids = [h.item_id(str(gone)), h.item_id(str(self.root / "outside")), "../../etc", h.item_id("/etc")]
        h.time.sleep, real = (lambda s: None), time.sleep
        try:
            self.assertFalse(h.delete(ids, "bad", lambda p: p == "good")["ok"])
        finally:
            h.time.sleep = real
        self.assertTrue(gone.exists())
        res = h.delete(ids, "good", lambda p: p == "good")
        self.assertEqual((res["deleted"], len(res["failed"])), ([str(gone)], 3))
        self.assertTrue(keep.exists() and (self.root / "outside/precious").exists() and not gone.exists())


    def test_set_password_needs_the_current_one(self):
        class Auth:
            MIN_PASSWORD_LENGTH = 12
            written = []
            verify_password = staticmethod(lambda p, ip: p == "current")
            write_password = written.append

        h.time.sleep, real = (lambda s: None), time.sleep
        try:
            self.assertFalse(h.set_password("bad", "long-enough-password", Auth)["ok"])
            self.assertFalse(h.set_password("current", "short", Auth)["ok"])
            self.assertEqual(Auth.written, [])
            self.assertTrue(h.set_password("current", "long-enough-password", Auth)["ok"])
        finally:
            h.time.sleep = real
        self.assertEqual(Auth.written, ["long-enough-password"])


if __name__ == "__main__":
    unittest.main()
