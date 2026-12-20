"""Argument boundaries and error paths in maintained command-line helpers."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class AuauTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        (self.root / "sh").symlink_to("/bin/sh")
        sudo = self.root / "sudo"
        sudo.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\nexec "$@"\n')
        sudo.chmod(0o700)
        self.apt = self.root / "apt"
        self.apt.write_text('#!/bin/sh\nif [ "$1" = "$FAIL_ON" ]; then exit 100; fi\n')
        self.apt.chmod(0o700)

    def run_auau(self, fail_on=""):
        return subprocess.run(
            [str(ROOT / "bin/auau")],
            env={"HOME": str(self.root), "PATH": str(self.root), "FAIL_ON": fail_on},
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
        )

    def test_accepts_confirmations_in_order(self):
        result = self.run_auau()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "apt update -y",
                "apt full-upgrade -y",
                "apt dist-upgrade -y",
                "apt autoclean -y",
                "apt autoremove -y",
            ],
        )

    def test_stops_at_failed_upgrade(self):
        result = self.run_auau(fail_on="full-upgrade")
        self.assertEqual(result.returncode, 100, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(), ["apt update -y", "apt full-upgrade -y"]
        )

    def test_missing_apt_fails_before_sudo(self):
        self.apt.unlink()
        result = self.run_auau()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.strip(), "apt is not installed")
        self.assertEqual(result.stdout, "")


class CliTests(unittest.TestCase):
    def test_git_diff_exec_preserves_spaces_and_glob_characters(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            names = ["a file.txt", "literal[1].txt", "literal1.txt"]
            for name in names:
                (root / name).write_text("original\n")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            for name in names[:2]:
                (root / name).write_text("changed\n")
            capture = root / "capture"
            capture.write_text(
                f"#!{sys.executable}\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n"
            )
            capture.chmod(0o700)
            result = subprocess.run(
                [str(ROOT / "bin/git-diff-exec")],
                cwd=root,
                env=os.environ
                | {"DIFF_EXEC_CMD": str(capture), "DIFF_EXEC_VIM_LCS_DIR": ""},
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(result.stdout), names[:2])

    def test_docker_ips_empty_inventory_does_not_inspect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker = root / "docker"
            docker.write_text('#!/bin/sh\n[ "$1" = ps ] || exit 70\n')
            docker.chmod(0o700)
            result = subprocess.run(
                [str(ROOT / "bin/dcips")],
                capture_output=True,
                text=True,
                env=os.environ | {"PATH": str(root) + os.pathsep + os.environ["PATH"]},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")

    def test_timestamp_errors_are_not_hidden_by_variable_declarations(self):
        result = subprocess.run(
            [str(ROOT / "bin/times"), "test"], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = subprocess.run(
            [str(ROOT / "bin/times"), "invalid"], capture_output=True, text=True
        )
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
