"""Quality gate failure propagation and progressive-document navigation."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_docs
import quality


class QualityTests(unittest.TestCase):
    def test_setup_and_checks_work_without_a_mise_lockfile(self):
        with tempfile.TemporaryDirectory(prefix="ravy make fixture ") as temporary:
            root = Path(temporary).resolve()
            home = root / "home"
            home.mkdir()
            binary = root / "bin"
            binary.mkdir()
            shutil.copyfile(quality.ROOT / "Makefile", root / "Makefile")
            calls = root / "calls.jsonl"
            mise = binary / "mise"
            mise.write_text(
                f"#!{sys.executable}\n"
                + textwrap.dedent("""\
                    import json
                    import os
                    import sys
                    from pathlib import Path

                    arguments = sys.argv[1:]
                    boundary = arguments.index("--") if "--" in arguments else len(arguments)
                    if "--locked" in arguments[:boundary] and not Path("mise.lock").exists():
                        sys.exit("mise.lock is required by --locked")
                    with open(os.environ["RAVY_TEST_TOOL_CALLS"], "a") as log:
                        log.write(json.dumps({
                            "arguments": arguments,
                            "config": os.environ.get("MISE_CONFIG_DIR"),
                        }) + "\\n")
                    """)
            )
            mise.chmod(0o755)
            result = subprocess.run(
                ["make", "setup", "format-check"],
                cwd=root,
                env={
                    **os.environ,
                    "HOME": str(home),
                    "PATH": str(binary) + os.pathsep + os.environ["PATH"],
                    "RAVY_TEST_TOOL_CALLS": str(calls),
                },
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((root / "mise.lock").exists())
            recorded = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual(len(recorded), 3)
            self.assertTrue(
                all(row["config"] == str(root / "scripts/mise") for row in recorded)
            )
            self.assertIn(
                ["exec", "--", "uv", "sync", "--frozen"],
                [row["arguments"] for row in recorded],
            )
            self.assertIn(
                [
                    "exec",
                    "--",
                    "uv",
                    "run",
                    "--locked",
                    "python",
                    "scripts/quality.py",
                    "format-check",
                ],
                [row["arguments"] for row in recorded],
            )

    def test_failed_stage_keeps_diagnostics_and_runs_remaining_stages(self):
        failed = Mock(stdout=io.StringIO("assertion failed\n"))
        failed.wait.return_value = 7
        passed = Mock(stdout=io.StringIO("build passed\n"))
        passed.wait.return_value = 0
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(quality, "STAGES", ("unit", "build")),
                patch.object(quality.subprocess, "Popen", side_effect=[failed, passed]),
            ):
                self.assertFalse(quality.check(output))
            results = json.loads((output / "summary.json").read_text())
            self.assertEqual([row["exit_code"] for row in results], [7, 0])
            self.assertEqual((output / "unit.log").read_text(), "assertion failed\n")
            self.assertEqual((output / "build.log").read_text(), "build passed\n")

    def test_failed_server_suite_still_runs_developer_and_fails_gate(self):
        with (
            patch.object(quality.sys, "platform", "linux"),
            patch.object(
                quality,
                "run",
                side_effect=[subprocess.CalledProcessError(1, "server"), None],
            ) as run,
        ):
            with self.assertRaisesRegex(ValueError, "E2E series failed"):
                quality.e2e()
            self.assertEqual(
                [call.args[-1] for call in run.call_args_list], ["server", "developer"]
            )

    def test_links_allow_fragments_and_encoded_paths_but_reject_missing_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "a b.md").write_text("# Example\n")
            page = root / "index.md"
            page.write_text(
                "[ok](a%20b.md#example) [external](https://example.org) [missing](gone.md)"
            )
            self.assertEqual(check_docs.broken_links(page), ["gone.md"])

    def test_extensionless_programs_and_new_files_are_checked(self):
        paths = quality.groups()
        self.assertIn(
            "chezmoi/dot_local/bin/executable_ravy-herdr-tab-10", paths["python"]
        )
        self.assertIn("bin/cloudtop", paths["shell"])
        self.assertIn("scripts/quality.py", paths["python"])


if __name__ == "__main__":
    unittest.main()
