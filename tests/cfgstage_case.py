"""Shared temporary roots and subprocess runner for the CLI tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "cfgstage.py"


class StageTestCase(unittest.TestCase):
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

    def run_python(self, *args, cwd=None, code=0, data=None):
        env = os.environ.copy()
        for key in ("SUDO_UID", "SUDO_GID"):
            env.pop(key, None)
        result = subprocess.run([sys.executable, *args], cwd=cwd or self.base,
                                input=data, capture_output=True, env=env)
        self.assertEqual(result.returncode, code, (args, result.stdout, result.stderr))
        return result

    def cli(self, *args, root=None, stage=None, code=0, data=None, interrupt=None):
        command = []
        if interrupt:
            command.extend([SCRIPT.parent / "tests/interrupt_cfgstage.py", *interrupt])
        command.extend([SCRIPT, "--stage", stage or self.stage,
                        "--root", root or self.system, *args])
        return self.run_python(*command, code=code, data=data)

    def records(self):
        rows = (line.split("\t") for line in self.manifest.read_text().splitlines()[1:])
        return {json.loads(row[-1]): row[:-1] for row in rows}
