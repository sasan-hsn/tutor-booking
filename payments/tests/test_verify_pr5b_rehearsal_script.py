import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


def _find_bash_executable():
    if sys.platform == "win32":
        git_bash = r"C:\Program Files\Git\bin\bash.exe"
        if os.path.exists(git_bash):
            return git_bash
    return shutil.which("bash")


class VerifyPr5bRehearsalScriptTests(SimpleTestCase):
    script_path = Path(settings.BASE_DIR) / "scripts" / "verify_pr5b_rehearsal.sh"

    def _run_bash(self, args, extra_env=None):
        bash = _find_bash_executable()
        if not bash:
            self.skipTest("bash executable not available")
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        script_arg = str(self.script_path).replace("\\", "/")
        return subprocess.run(
            [bash, script_arg, *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_script_exists_and_uses_lf_line_endings(self):
        self.assertTrue(self.script_path.exists())
        raw = self.script_path.read_bytes()
        self.assertNotIn(
            b"\r\n",
            raw,
            "scripts/verify_pr5b_rehearsal.sh must use LF line endings for bash compatibility.",
        )

    def test_help_prints_usage(self):
        res = self._run_bash(["--help"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--tenant-id", res.stdout)
        self.assertIn("--student-email", res.stdout)
        self.assertIn("--env", res.stdout)

    def test_missing_required_arguments_fail_cleanly(self):
        res_no_tenant = self._run_bash(["--student-email", "student@example.com"])
        self.assertNotEqual(res_no_tenant.returncode, 0)
        self.assertIn("tenant-id", res_no_tenant.stderr.lower())

        res_no_student = self._run_bash(["--tenant-id", "1"])
        self.assertNotEqual(res_no_student.returncode, 0)
        self.assertIn("student-email", res_no_student.stderr.lower())

    def test_local_mode_invokes_verify_and_reconcile_commands(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            py_log = Path(tmpdir) / "python.log"
            py_stub = Path(tmpdir) / "fake_python.sh"
            py_stub.write_text(
                f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{str(py_log).replace(chr(92), '/')}"
exit 0
""",
                encoding="utf-8",
                newline="\n",
            )
            os.chmod(py_stub, os.stat(py_stub).st_mode | stat.S_IXUSR)

            res = self._run_bash(
                [
                    "--env",
                    "local",
                    "--tenant-id",
                    "7",
                    "--student-email",
                    "smoke@example.com",
                ],
                extra_env={"PYTHON_BIN": str(py_stub).replace("\\", "/")},
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            calls = py_log.read_text(encoding="utf-8")
            self.assertIn(
                "verify_pr5b_rehearsal --tenant-id 7 --student-email smoke@example.com",
                calls,
            )
            self.assertIn("reconcile_wallet_balances --tenant-id 7", calls)

    def test_prod_mode_invokes_docker_compose_without_write_side_effects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            docker_log = Path(tmpdir) / "docker.log"
            docker_stub = Path(tmpdir) / "fake_docker.sh"
            docker_stub.write_text(
                f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{str(docker_log).replace(chr(92), '/')}"
exit 0
""",
                encoding="utf-8",
                newline="\n",
            )
            os.chmod(docker_stub, os.stat(docker_stub).st_mode | stat.S_IXUSR)

            res = self._run_bash(
                [
                    "--env",
                    "prod",
                    "--tenant-id=3",
                    "--student-email=smoke@example.com",
                ],
                extra_env={"DOCKER_BIN": str(docker_stub).replace("\\", "/")},
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            calls = docker_log.read_text(encoding="utf-8")
            self.assertIn(
                "docker-compose.prod.yml run --rm --no-deps web python manage.py verify_pr5b_rehearsal --tenant-id 3 --student-email smoke@example.com",
                calls,
            )
            self.assertIn(
                "docker-compose.prod.yml run --rm --no-deps web python manage.py reconcile_wallet_balances --tenant-id 3",
                calls,
            )
