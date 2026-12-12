"""Checksum policies, rehash, preflight and manifest compatibility."""
import hashlib
import json
import stat
import unittest

if __package__:
    from .cfgstage_case import StageTestCase
else:
    from cfgstage_case import StageTestCase


class ChecksumTest(StageTestCase):
    def test_restore_preflight_and_no_verify(self):
        self.cli("add", "/etc/a", "/etc/b")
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

    def test_rehash_preserves_algorithm_and_metadata(self):
        self.cli("add", "/etc/a")
        self.cli("add", "--checksum", "sha512", "/etc/b")
        old = self.records()
        for path, original, algorithm in (("/etc/a", self.a, "sha256"), ("/etc/b", self.b, "sha512")):
            digest = hashlib.new(algorithm, original.read_bytes()).hexdigest()
            self.assertEqual(old[path][-1], f"{algorithm}:{digest}")
        staged = self.stage / "etc/b"
        staged.write_bytes(b"edited\n")
        inode = staged.stat().st_ino
        self.cli("rehash", "/etc/b", root=self.base / "nonexistent-root")
        self.assertEqual(staged.stat().st_ino, inode)
        new = self.records()
        self.assertEqual(new["/etc"], old["/etc"])
        self.assertEqual(new["/etc/a"], old["/etc/a"])
        self.assertEqual(new["/etc/b"][:-1], old["/etc/b"][:-1])
        digest = hashlib.sha512(staged.read_bytes()).hexdigest()
        self.assertEqual(new["/etc/b"][-1], "sha512:" + digest)
        self.cli("verify", "/etc")
        self.cli("restore", "--all", root=self.target)
        self.assertEqual(stat.S_IMODE((self.target / "etc/b").stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o644)

    def test_v1_read_and_upgrade(self):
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

    def test_disable_and_reenable_checksums(self):
        self.cli("add", "/etc/a", "/etc/b")
        self.cli("add", "--checksum", "none", "/etc/a")
        self.assertEqual(self.records()["/etc/a"][-1], "-")
        self.assertTrue(self.records()["/etc/b"][-1].startswith("sha256:"))
        self.cli("rehash", "--checksum", "sha512", "--all")
        self.cli("verify", "--all")
        for name in ("/etc/a", "/etc/b"):
            self.assertTrue(self.records()[name][-1].startswith("sha512:"))
        self.cli("rehash", "--checksum", "none", "--all")
        self.assertEqual(self.cli("verify", "--all", code=1).stdout.count(b"UNRECORDED"), 2)

    def test_failed_rehash_preserves_manifest(self):
        self.cli("add", "/etc/a", "/etc/b")
        old = self.manifest.read_bytes()
        (self.stage / "etc/a").write_text("first edited")
        (self.stage / "etc/b").unlink()
        self.cli("rehash", "--all", code=1)
        self.assertEqual(self.manifest.read_bytes(), old)
        self.assertEqual(self.cli("list").stdout, old)

    def test_restore_rejects_malformed_digest_even_without_verification(self):
        self.cli("add", "/etc/a")
        old = self.manifest.read_bytes()
        digest = self.records()["/etc/a"][-1].encode()
        for bad in (b"sha256:0", b"bogus:" + b"0" * 64, b"sha512:" + b"x" * 128):
            with self.subTest(bad=bad):
                self.manifest.write_bytes(old.replace(digest, bad, 1))
                self.cli("restore", "--no-verify", "/etc/a", root=self.target, code=1)
                self.assertFalse((self.target / "etc").exists())


if __name__ == "__main__":
    unittest.main()
