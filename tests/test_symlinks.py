"""Capture and restore leaf symlinks without following their targets."""
import hashlib
import os
import unittest

if __package__:
    from .cfgstage_case import StageTestCase
else:
    from cfgstage_case import StageTestCase


class SymlinkTest(StageTestCase):
    def test_preserve_skip_and_reject(self):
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

    def test_rehash_broken_link_and_reject_type_change(self):
        self.cli("add", "/etc/link")
        staged = self.stage / "etc/link"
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


if __name__ == "__main__":
    unittest.main()
