"""Exercise the public CLI against disposable Linux roots."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "cfgstage.py"


class StageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.system = self.base / "system"
        self.stage = self.base / "rootfs"
        self.manifest = self.base / "rootfs.tsv"
        self.target = self.base / "restored"
        self.target.mkdir()
        (self.system / "etc").mkdir(parents=True)
        self.a = self.system / "etc/a"
        self.b = self.system / "etc/b"
        self.a.write_bytes(b"sample\n")
        self.a.chmod(0o751)
        self.b.write_bytes(b"\xff\0" * 200000)
        self.b.chmod(0o640)
        self.link = self.system / "etc/link"
        self.link.symlink_to("../absent")

    def cli(self, *args, root=None, code=0, data=None):
        env = os.environ.copy()
        for key in ("SUDO_UID", "SUDO_GID"):
            env.pop(key, None)
        command = [sys.executable, str(SCRIPT), "--stage", str(self.stage),
                   "--root", str(root or self.system), *args]
        result = subprocess.run(command, input=data, capture_output=True, env=env)
        self.assertEqual(result.returncode, code, (args, result.stdout, result.stderr))
        return result

    def records(self):
        rows = (line.split("\t") for line in self.manifest.read_text().splitlines()[1:])
        return {json.loads(row[-1]): row[:-1] for row in rows}

    def test_edit_rehash_restore(self):
        self.cli("add", "/etc/a")
        self.cli("add", "--checksum", "sha512", "/etc/b")
        old = self.records()
        self.assertEqual(old["/etc/a"][-1], "sha256:" + hashlib.sha256(self.a.read_bytes()).hexdigest())
        self.assertEqual(old["/etc/b"][-1], "sha512:" + hashlib.sha512(self.b.read_bytes()).hexdigest())
        staged = self.stage / "etc/b"
        staged.write_bytes(b"edited\n")
        failure = self.cli("verify", "--all", code=1)
        self.assertIn(b'OK\t"/etc/a"', failure.stdout)
        self.assertIn(b'MISMATCH\t"/etc/b"', failure.stdout)
        before = self.manifest.read_bytes()
        self.cli("restore", "--all", root=self.target, code=1)
        self.cli("restore", "-n", "--all", root=self.target, code=1)
        self.assertFalse((self.target / "etc").exists())
        self.cli("restore", "--no-verify", "/etc/b", root=self.target)
        self.assertEqual((self.target / "etc/b").read_bytes(), staged.read_bytes())
        self.assertEqual(self.manifest.read_bytes(), before)
        inode = staged.stat().st_ino
        self.cli("rehash", "/etc/b", root=self.base / "nonexistent-root")
        self.assertEqual(staged.stat().st_ino, inode)
        new = self.records()
        self.assertEqual(new["/etc"], old["/etc"])
        self.assertEqual(new["/etc/a"], old["/etc/a"])
        self.assertEqual(new["/etc/b"][:-1], old["/etc/b"][:-1])
        self.assertEqual(new["/etc/b"][-1], "sha512:" + hashlib.sha512(staged.read_bytes()).hexdigest())
        self.cli("verify", "/etc")
        self.cli("restore", "--all", root=self.target)
        self.assertEqual(stat.S_IMODE((self.target / "etc/b").stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o644)

    def test_v1_and_unrecorded(self):
        self.cli("add", "/etc/a", "/etc/b")
        rows = self.records()
        v1 = "# cfgstage-v1\ttype\tmode\tuid\tgid\tpath (JSON string)\n"
        for name, fields in rows.items():
            v1 += "\t".join(fields[:-1] + [json.dumps(name)]) + "\n"
        self.manifest.write_text(v1)
        self.assertEqual(self.cli("list").stdout, v1.encode())
        self.assertIn(b"UNRECORDED", self.cli("verify", "/etc/a", code=1).stdout)
        self.cli("restore", "--all", root=self.target)
        self.assertEqual(self.manifest.read_text(), v1)
        self.cli("rehash", "/etc/a")
        self.assertTrue(self.manifest.read_text().startswith("# cfgstage-v2"))
        self.assertTrue(self.records()["/etc/a"][-1].startswith("sha256:"))
        self.assertEqual(self.records()["/etc/b"][-1], "-")
        self.cli("add", "--checksum", "none", "/etc/a")
        self.assertEqual(self.records()["/etc/a"][-1], "-")
        self.cli("rehash", "--checksum", "sha512", "--all")
        self.cli("verify", "--all")
        self.cli("rehash", "--checksum", "none", "--all")
        self.assertEqual(self.cli("verify", "--all", code=1).stdout.count(b"UNRECORDED"), 2)

    def test_symlink_policies_and_type_checks(self):
        self.cli("add", "--symlinks=skip", "/etc/link")
        self.assertFalse(self.manifest.exists())
        self.cli("add", "/etc/link")
        target = os.fsencode(os.readlink(self.link))
        captured = self.records()["/etc/link"]
        self.assertEqual(captured[-1], "sha256:" + hashlib.sha256(target).hexdigest())
        self.link.unlink()
        self.link.symlink_to("new-target")
        original = self.manifest.read_bytes()
        self.cli("add", "--symlinks=error", "/etc/a", "/etc/link", code=1)
        self.assertEqual(self.manifest.read_bytes(), original)
        self.assertFalse((self.stage / "etc/a").exists())
        result = self.cli("add", "--symlinks=skip", "/etc/link", "/etc/a")
        self.assertIn(b"/etc/link", result.stderr)
        self.assertEqual(self.records()["/etc/link"], captured)
        staged = self.stage / "etc/link"
        self.assertEqual(os.fsencode(os.readlink(staged)), target)
        staged.unlink()
        staged.symlink_to("also-missing")
        self.cli("verify", "/etc/link", code=1)
        self.cli("rehash", "/etc/link")
        self.cli("restore", "/etc/link", root=self.target)
        self.assertEqual(os.readlink(self.target / "etc/link"), "also-missing")
        staged.unlink()
        staged.write_text("also-missing")
        self.assertIn(b"ERROR", self.cli("verify", "/etc/link", code=1).stdout)
        self.cli("restore", "--no-verify", "/etc/link", root=self.target, code=1)
        self.cli("rehash", "/etc/link", code=1)
        self.assertTrue((self.target / "etc/link").is_symlink())

    def test_failed_rehash_and_malformed_digest(self):
        self.cli("add", "/etc/a", "/etc/b")
        old = self.manifest.read_bytes()
        digest = self.records()["/etc/a"][-1].encode()
        (self.stage / "etc/a").write_text("first edited")
        (self.stage / "etc/b").unlink()
        self.cli("rehash", "--all", code=1)
        self.assertEqual(self.manifest.read_bytes(), old)
        self.assertEqual(self.cli("list").stdout, old)
        for bad in (b"sha256:0", b"bogus:" + b"0" * 64, b"sha512:" + b"x" * 128):
            with self.subTest(bad=bad):
                self.manifest.write_bytes(old.replace(digest, bad, 1))
                self.cli("restore", "--no-verify", "/etc/a", root=self.target, code=1)
                self.assertFalse((self.target / "etc").exists())

if __name__ == "__main__":
    unittest.main()
