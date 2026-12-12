"""Interrupt add and drop at publication boundaries and replay the journal."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

if __package__:
    from .cfgstage_case import StageTestCase
else:
    from cfgstage_case import StageTestCase


class RecoveryTest(StageTestCase):
    def store_state(self, stage):
        tree = {}
        for path in stage.rglob("*"):
            self.assertFalse(path.is_symlink(), path)  # regular-file fixtures
            tree[path.relative_to(stage).as_posix()] = None if path.is_dir() else path.read_bytes()
        return tree, stage.with_name(stage.name + ".tsv").read_bytes()

    def assert_pending_blocks_commands(self, stage):
        for args in (("list",), ("verify", "--all"), ("rehash", "--all"),
                     ("add", "/etc/a"), ("drop", "--all"), ("restore", "--all")):
            with self.subTest(blocked=args[0]):
                root = self.target if args[0] == "restore" else self.system
                result = self.cli(*args, stage=stage, root=root, code=1)
                self.assertIn(b"unfinished update", result.stderr)
                self.assertIn(b"recover", result.stderr)
                self.assertEqual(result.stdout, b"")
        self.assertEqual(list(self.target.iterdir()), [])

    def check_recovery(self, command):
        leaves = ("/etc/batch/a", "/etc/batch/b")
        batch = self.system / "etc/batch"
        batch.mkdir()
        (batch / "a").write_bytes(b"old\n")
        (batch / "b").write_bytes(b"second\n")
        (self.system / "keep").write_bytes(b"still tracked\n")
        tracked = leaves if command == "drop" else leaves[:1]
        self.cli("add", "/keep", *tracked)
        (self.stage / "etc/local").write_bytes(b"untracked\n")
        old = self.store_state(self.stage)
        seed = self.base / "seed"
        shutil.copytree(self.stage, seed)

        # The tested add refreshes a and creates b.
        # Drop prunes the empty batch directory. Its parent still contains local.
        partial = old[0].copy()
        if command == "add":
            (batch / "a").write_bytes(b"refreshed\n")
            partial["etc/batch/a"] = b"refreshed\n"
            expected = {**partial, "etc/batch/b": b"second\n"}
            expected_records = {"/keep", "/etc", "/etc/batch", *leaves}
            leaf_op = "replace"
        else:
            del partial["etc/batch/a"]
            expected = partial.copy()
            del expected["etc/batch/b"], expected["etc/batch"]
            expected_records = {"/keep"}
            leaf_op = "unlink"

        # Use an uninterrupted run as the byte-for-byte manifest reference.
        self.cli(command, *leaves)
        final = self.store_state(self.stage)
        self.assertEqual(final[0], expected)
        self.assertEqual(set(self.records()), expected_records)
        self.assertNotEqual(old[1], final[1])

        journal = ".rootfs.cfgstage-pending"
        first_leaf = "rootfs/etc/batch/a"
        cuts = (
            # timing, operation, path relative to the case, visible state, pending
            ("before", "publish", journal, old, False),
            ("after", "publish", journal, old, True),
            ("after", leaf_op, first_leaf, (partial, old[1]), True),
            ("after", "replace", "rootfs.tsv", final, True),
            ("before", "retire", journal, final, True),
            ("after", "retire", journal, final, False),
        )
        for when, operation, path, visible, pending in cuts:
            with self.subTest(cut=(when, operation, path)):
                case = Path(tempfile.mkdtemp(dir=self.base))
                stage = case / "rootfs"
                shutil.copytree(seed, stage)
                (case / "rootfs.tsv").write_bytes(old[1])
                root = case / "source"
                shutil.copytree(self.system, root, symlinks=True)
                self.cli(command, *leaves, stage=stage, root=root, code=86,
                         interrupt=(when, operation, case / path))
                self.assertEqual(self.store_state(stage), visible)
                self.assertEqual(os.path.lexists(case / journal), pending)
                if pending:
                    self.assert_pending_blocks_commands(stage)
                    self.assertEqual(self.store_state(stage), visible)
                    self.assertTrue((case / journal).is_dir())
                else:
                    self.assertEqual(self.cli("list", stage=stage).stdout, visible[1])

                # Replay after losing access to the source. In the partial-file
                # case interrupt recover itself once before letting it finish.
                shutil.rmtree(root)
                if path == first_leaf:
                    self.cli("recover", stage=stage, root=root, code=86,
                             interrupt=("before", "retire", case / journal))
                    self.assertTrue((case / journal).is_dir())
                    self.assertEqual(self.store_state(stage), final)
                recovered = final if pending else visible
                for _ in range(2):
                    self.cli("recover", stage=stage, root=root)
                    self.assertFalse(os.path.lexists(case / journal))
                    self.assertEqual(self.store_state(stage), recovered)
                self.cli("verify", "--all", stage=stage)

    def test_recover_add(self):
        self.check_recovery("add")

    def test_recover_drop(self):
        self.check_recovery("drop")

    def test_add_refuses_untracked_leaf_before_publishing(self):
        self.cli("add", "/etc/a")
        self.a.write_bytes(b"refresh me\n")
        (self.stage / "etc/b").write_bytes(b"locally maintained\n")
        old = self.store_state(self.stage)
        result = self.cli("add", "/etc/a", "/etc/b", code=1)
        self.assertIn(b"untracked staging file", result.stderr)
        self.assertFalse(os.path.lexists(self.base / ".rootfs.cfgstage-pending"))
        self.assertEqual(self.store_state(self.stage), old)
        self.cli("recover")
        self.assertEqual(self.store_state(self.stage), old)


if __name__ == "__main__":
    unittest.main()
