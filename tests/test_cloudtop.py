"""Cloudtop preserves Herdr arguments, transport ownership and session state."""

import io
import json
import os
import runpy
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class CloudtopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ravy-cl-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        # The only stub is the external Herdr executable, not adapter behavior.
        stub = self.bin / "herdr"
        stub.write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            'print(json.dumps({"argv": sys.argv[1:], '
            '"sock": os.environ.get("SSH_AUTH_SOCK")}))\n'
            'sys.exit(int(os.environ.get("STUB_EXIT", "0")))\n'
        )
        stub.chmod(0o700)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "SSH_AUTH_SOCK": "/synthetic/herdr-managed-agent.sock",
        }

    def run_adapter(self, *args, alias="cloudtop", **env):
        return subprocess.run(
            [str(ROOT / "bin" / alias), *args],
            env=self.env | env,
            text=True,
            capture_output=True,
            timeout=5,
        )

    def assert_argv(self, expected, *args, **kwargs):
        result = self.run_adapter(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        observed = json.loads(result.stdout)
        self.assertEqual(observed["argv"], expected)
        self.assertEqual(observed["sock"], self.env["SSH_AUTH_SOCK"])
        self.assertFalse((self.home / ".ssh").exists())
        self.assertFalse((self.home / ".cache").exists())

    def test_local_native_default_session(self):
        self.assert_argv([])

    def test_remote_developer_hosts(self):
        for host in ("mac-dev", "linux-dev", "ssh://dev@localhost:2222"):
            with self.subTest(host=host):
                self.assert_argv(
                    ["--remote-keybindings=server", "--remote", host], host
                )

    def test_server_named_session(self):
        self.assert_argv(
            [
                "--remote-keybindings=server",
                "--remote",
                "linux-server",
                "--session",
                "ops",
            ],
            "linux-server",
            "--session",
            "ops",
        )

    def test_native_flags_and_cl_alias(self):
        self.assert_argv(["--session", "work"], "--session", "work", alias="cl")
        self.assert_argv(
            ["--remote-keybindings=server", "--remote", "dev"], "--remote", "dev"
        )
        self.assert_argv(
            ["--remote-keybindings=server", "--remote=dev"], "--remote=dev", alias="cl"
        )
        self.assert_argv(["--help"], "--help")

    def test_explicit_remote_keymap_is_preserved_without_duplicates(self):
        for value in ("local", "server"):
            with self.subTest(value=value):
                self.assert_argv(
                    ["--remote", "dev", "--remote-keybindings", value],
                    "dev",
                    "--remote-keybindings",
                    value,
                )
                self.assert_argv(
                    ["--remote=dev", "--remote-keybindings=" + value],
                    "--remote=dev",
                    "--remote-keybindings=" + value,
                )

    def test_option_terminator_does_not_change_keymap_selection(self):
        self.assert_argv(["--", "--remote=dev"], "--", "--remote=dev")
        self.assert_argv(
            [
                "--remote-keybindings=server",
                "--remote",
                "dev",
                "--",
                "--remote-keybindings=local",
            ],
            "dev",
            "--",
            "--remote-keybindings=local",
        )

    def test_arguments_never_evaluated(self):
        self.assert_argv(
            [
                "--remote-keybindings=server",
                "--remote",
                "$(touch OWNED); x",
                "--session",
                "a b",
            ],
            "$(touch OWNED); x",
            "--session",
            "a b",
        )
        self.assertFalse((ROOT / "OWNED").exists())

    def test_legacy_environment_cannot_replace_native_transport(self):
        self.assert_argv(
            ["--remote-keybindings=server", "--remote", "dev"],
            "dev",
            CLOUDTOP_EXEC_CMD="exit 88",
            SSH_EXEC_CMD="exit 88",
            SSH_COMMAND="/nonexistent",
            CLOUDTOP_SSH_AUTH_SOCK="/wrong/socket",
        )

    def test_native_failure_is_not_retried_or_hidden(self):
        result = self.run_adapter("dev", STUB_EXIT="78")
        self.assertEqual(result.returncode, 78)
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_removed_transports_fail_before_herdr(self):
        for flag in ("--mosh", "--tmux", "--ssh"):
            with self.subTest(flag=flag):
                result = self.run_adapter(flag, "dev")
                self.assertEqual(result.returncode, 2)
                self.assertIn("Herdr", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_missing_binary_has_actionable_error(self):
        (self.bin / "herdr").unlink()
        result = self.run_adapter()
        self.assertEqual(result.returncode, 127)
        self.assertIn("mise install herdr", result.stderr)


class IdentityReportTests(unittest.TestCase):
    def setUp(self):
        self.reporter = runpy.run_path(str(ROOT / "libexec/cloudtop/auth.py"))
        self.accept = "debug1: sshconnect2.c:input_userauth_pk_ok():743 (bin=ssh, pid=42): Server accepts key: "
        self.success = 'sshconnect2.c:ssh_userauth2():489 (bin=ssh, pid=42): Authenticated to test (via proxy) using "publickey".'

    def report(self, *events, launch=30):
        source = io.BytesIO("".join(line + "\r\n" for line in events).encode())
        output = io.BytesIO()
        self.reporter["relay"](source, output, 42, launch)
        return output.getvalue().decode()

    def test_only_successful_key_is_reported(self):
        failed = "sign_and_send_pubkey: signing failed: agent refused operation"
        self.assertEqual(
            self.report(
                self.accept + "/first ED25519 SHA256:a",
                failed,
                self.accept + "/key with spaces MLDSA44-ED25519 SHA256:b explicit",
                self.success,
            ),
            failed + "\r\n[cloudtop] SSH key: /key with spaces (MLDSA44-ED25519)\n",
        )

    def test_failed_and_password_logins_never_claim_key_success(self):
        candidate = self.accept + "/unused ED25519 SHA256:a"
        self.assertEqual(
            self.report(candidate, "Permission denied"), "Permission denied\r\n"
        )
        self.assertEqual(
            self.report(candidate, self.success.replace("publickey", "password")), ""
        )

    def test_agent_comment_is_not_a_filename(self):
        self.assertEqual(
            self.report(
                self.accept + "/misleading ED25519 SHA256:a agent", self.success
            ),
            "[cloudtop] SSH key: agent ED25519 SHA256:a\n",
        )

    def test_direct_file_without_public_key_probe(self):
        self.assertEqual(
            self.report(
                "debug1: sshconnect2.c:userauth_pubkey():22 (pid=42): Trying private key: /local",
                self.success,
            ),
            "[cloudtop] SSH key: /local\n",
        )

    def test_reuse_is_scoped_to_master_and_reported_once(self):
        with (
            tempfile.TemporaryDirectory(dir="/tmp") as tmp,
            socket.socket(socket.AF_UNIX) as sock,
            patch.dict(os.environ, XDG_CACHE_HOME=tmp),
        ):
            sock.bind(tmp + "/master")
            start = f"debug1: mux.c:muxclient():1 (pid=42): auto-mux: Trying existing master at '{tmp}/master'"
            connected = (
                "debug3: mux.c:mux_client_request_alive():2 (pid=42): done pid = 123"
            )
            self.report(
                start, self.accept + "/real ED25519 SHA256:a", self.success, connected
            )
            self.assertEqual(self.report(start, connected), "")
            self.assertIn(
                "/real (ED25519) (reused connection)",
                self.report(start, connected, launch=31),
            )
            other = connected.replace("123", "456")
            self.assertEqual(
                self.report(start, other, launch=32),
                "[cloudtop] SSH key: unknown (reused connection)\n",
            )
            self.assertEqual(self.report(start, other, launch=32), "")


if __name__ == "__main__":
    unittest.main()
