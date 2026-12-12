"""Exercise capture, selection and deployment against disposable Linux roots."""
import hashlib
import json
import os
import shutil
import stat
import unittest

if __package__:
    from .cfgstage_case import SCRIPT, StageTestCase
else:
    from cfgstage_case import SCRIPT, StageTestCase


class StageTest(StageTestCase):
    def test_add_refreshes_only_selected_files_and_their_ancestors(self):
        self.a.parent.chmod(0o750)
        self.cli("add", "--checksum", "sha512", "/etc/a", "/etc/b")
        old = self.records()
        old_b = self.b.read_bytes()
        self.a.write_bytes(b"changed on the system\n")
        self.a.chmod(0o600)
        self.a.parent.chmod(0o711)
        self.b.write_bytes(b"not selected\n")

        # verify only compares the stored copies against the manifest.
        self.cli("verify", "--all")
        staged = self.stage / "etc/a"
        self.assertEqual(staged.read_bytes(), b"sample\n")
        staged.write_bytes(b"unaccepted local edit\n")
        self.cli("add", "/etc/a")
        new = self.records()
        self.assertEqual(staged.read_bytes(), self.a.read_bytes())
        self.assertEqual(new["/etc/a"][1], "0600")
        self.assertEqual(new["/etc"][1], "0711")
        digest = hashlib.sha256(self.a.read_bytes()).hexdigest()
        self.assertEqual(new["/etc/a"][-1], "sha256:" + digest)
        self.assertEqual(new["/etc/b"], old["/etc/b"])
        self.assertEqual((self.stage / "etc/b").read_bytes(), old_b)
        self.cli("verify", "--all")

    def test_add_refreshes_permissions_even_when_bytes_match(self):
        self.cli("add", "--checksum", "sha512", "/etc/a")
        before = self.records()["/etc/a"]
        self.a.chmod(0o600)
        self.cli("add", "--checksum", "sha512", "/etc/a")
        after = self.records()["/etc/a"]
        self.assertEqual(after[1], "0600")
        self.assertEqual(after[-1], before[-1])
        self.assertTrue(after[-1].startswith("sha512:"))

    def test_missing_source_does_not_drop_or_partially_refresh(self):
        self.cli("add", "/etc/a", "/etc/b")
        old = self.manifest.read_bytes()
        original = self.a.read_bytes()
        self.a.write_bytes(b"new\n")
        self.b.unlink()
        self.cli("add", "/etc/a", "/etc/b", code=1)
        self.assertEqual(self.manifest.read_bytes(), old)
        self.assertEqual((self.stage / "etc/a").read_bytes(), original)
        self.cli("verify", "--all")

    def test_files_from_and_null_delimiters(self):
        spaced = self.a.parent / "name #1 "
        spaced.write_bytes(b"space\n")
        multiline = self.a.parent / "two\nlines"
        multiline.write_bytes(b"newline\n")
        paths = self.base / "files.list"
        paths.write_bytes(b"/etc/a\n\n/etc/name #1 \n")
        self.cli("add", "-T", paths)
        self.cli("add", "-0", "-T", "-", data=b"/etc/two\nlines\0/etc/a\0")
        expected = {"/etc", "/etc/a", "/etc/name #1 ", "/etc/two\nlines"}
        self.assertEqual(set(self.records()), expected)
        self.cli("verify", "--all")

    def test_relative_argument_rejects_the_whole_selection(self):
        self.cli("add", "/etc/a", "/etc/b")
        before = self.manifest.read_bytes()
        self.a.write_bytes(b"changed\n")
        for command in ("add", "restore", "verify", "rehash", "drop"):
            with self.subTest(command=command):
                root = self.target if command == "restore" else self.system
                result = self.cli(command, "/etc/a", "etc/b", root=root, code=1)
                self.assertIn(b"must start with '/'", result.stderr)
                self.assertIn(b"etc/b", result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(self.manifest.read_bytes(), before)
                self.assertEqual((self.stage / "etc/a").read_bytes(), b"sample\n")
                self.assertEqual(list(self.target.iterdir()), [])

    def test_files_from_reports_relative_paths_and_keeps_valid_entries(self):
        (self.base / "files.list").write_bytes(b"/etc/a\n\netc/b\n./etc/b\n/etc/link\n")
        result = self.cli("add", "-T", "files.list", root="./system", stage="./rootfs", code=1)
        self.assertIn(b"files.list:3:", result.stderr)
        self.assertIn(b"'etc/b'", result.stderr)
        self.assertIn(b"files.list:4:", result.stderr)
        self.assertIn(b"'./etc/b'", result.stderr)
        self.assertEqual(set(self.records()), {"/etc", "/etc/a", "/etc/link"})
        self.assertFalse((self.stage / "etc/b").exists())
        self.cli("verify", "--all")

    def test_null_list_skips_one_record_and_still_verifies(self):
        self.cli("add", "/etc/a", "/etc/b")
        data = b"etc/b\0/etc/a\0"
        result = self.cli("verify", "-0", "-T", "-", data=data, code=1)
        self.assertIn(b"etc/b", result.stderr)
        self.assertEqual(result.stdout, b'OK\t"/etc/a"\n')
        self.cli("drop", "-0", "-T", "-", data=data, code=1)
        self.assertEqual(set(self.records()), {"/etc", "/etc/b"})
        self.cli("verify", "--all")

    def test_no_valid_list_entries_never_selects_everything(self):
        self.cli("add", "-T", "-", data=b"etc/a\n", code=1)
        self.assertFalse(self.manifest.exists())
        self.assertFalse(self.stage.exists())
        self.cli("add", "/etc/a")
        before = self.manifest.read_bytes()
        self.cli("drop", "-T", "-", data=b"etc/a\n", code=1)
        self.assertEqual(self.manifest.read_bytes(), before)
        for data in (b"", b"etc/a\n", b"/etc/a\n"):
            with self.subTest(data=data):
                result = self.cli("drop", "--all", "-T", "-", data=data, code=1)
                self.assertIn(b"--all", result.stderr)
                self.assertEqual(self.manifest.read_bytes(), before)
        self.cli("verify", "--all")

    def test_invalid_absolute_path_in_list_remains_fatal(self):
        self.cli("add", "-T", "-", data=b"/etc/a\n/etc/../etc/b\n", code=1)
        self.assertFalse(self.manifest.exists())
        self.assertFalse(self.stage.exists())

    def test_drop_preview_and_directory_pruning(self):
        self.cli("add", "/etc/a", "/etc/b")
        local = self.stage / "etc/local"
        local.write_bytes(b"untracked\n")
        for path, expected in (("/etc/a", ["/etc/a"]), ("/etc", ["/etc", "/etc/b"])):
            with self.subTest(path=path):
                before = self.records()
                preview = self.cli("drop", "-n", path)
                names = [json.loads(row.split(b"\t")[-1]) for row in preview.stdout.splitlines()]
                self.assertEqual(names, expected)
                self.assertEqual(self.records(), before)
                self.cli("verify", "--all")
                self.cli("drop", path)
                self.assertEqual(set(self.records()), set(before) - set(expected))
                self.assertEqual(local.read_bytes(), b"untracked\n")
        self.assertEqual(list(local.parent.iterdir()), [local])
        self.assertTrue(self.a.is_file())
        self.assertTrue(self.b.is_file())

    def test_restore_from_portable_archive(self):
        self.a.parent.chmod(0o750)
        self.cli("add", "/etc/a", "/etc/link")
        self.assertEqual(stat.S_IMODE((self.stage / "etc").stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.stage / "etc/a").stat().st_mode), 0o644)

        # Use only the three archive entries, with no access to the live root.
        archive = self.base / "unpacked"
        archive.mkdir()
        shutil.copyfile(SCRIPT, archive / "cfgstage.py")
        self.stage.rename(archive / "rootfs")
        self.manifest.rename(archive / "rootfs.tsv")
        shutil.rmtree(self.system)
        self.run_python("./cfgstage.py", "verify", "--all", cwd=archive)
        restore = ("./cfgstage.py", "--root", self.target, "restore")
        self.run_python(*restore, "-n", "--all", cwd=archive)
        self.assertEqual(list(self.target.iterdir()), [])
        self.run_python(*restore, "--all", cwd=archive)
        folder = self.target / "etc"
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o750)
        self.assertEqual(stat.S_IMODE((folder / "a").stat().st_mode), 0o751)
        self.assertEqual((folder / "a").read_bytes(), b"sample\n")
        self.assertEqual(os.readlink(folder / "link"), "../absent")


if __name__ == "__main__":
    unittest.main()
