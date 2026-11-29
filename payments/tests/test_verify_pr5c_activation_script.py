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


class VerifyPr5cActivationScriptTests(SimpleTestCase):
    script_path = Path(settings.BASE_DIR) / "scripts" / "verify_pr5c_activation.sh"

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
            "scripts/verify_pr5c_activation.sh must use LF line endings for bash compatibility.",
        )

    def test_help_prints_usage(self):
        res = self._run_bash(["--help"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--tenant-id", res.stdout)
        self.assertIn("--env", res.stdout)

    def test_missing_or_invalid_tenant_id_fails_cleanly(self):
        res_no_tenant = self._run_bash([])
        self.assertNotEqual(res_no_tenant.returncode, 0)
        self.assertIn("tenant-id", res_no_tenant.stderr.lower())

        res_bad_tenant = self._run_bash(["--tenant-id", "abc"])
        self.assertNotEqual(res_bad_tenant.returncode, 0)
        self.assertIn("tenant-id", res_bad_tenant.stderr.lower())

    def _write_log_stub(self, tmpdir, script_name, log_name, exit_code=0):
        log_path = Path(tmpdir) / log_name
        stub_path = Path(tmpdir) / script_name
        stub_path.write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{str(log_path).replace(chr(92), '/')}"
exit {exit_code}
""",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(stub_path, os.stat(stub_path).st_mode | stat.S_IXUSR)
        return stub_path, log_path

    def test_local_mode_invokes_verify_and_reconcile_commands(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            py_stub, py_log = self._write_log_stub(
                tmpdir, "fake_python.sh", "python.log"
            )
            res = self._run_bash(
                ["--env", "local", "--tenant-id", "7"],
                extra_env={"PYTHON_BIN": str(py_stub).replace("\\", "/")},
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            calls = py_log.read_text(encoding="utf-8")
            self.assertIn("verify_pr5c_activation --tenant-id 7", calls)
            self.assertIn("reconcile_wallet_balances --tenant-id 7", calls)

    def test_prod_mode_invokes_docker_compose_without_write_side_effects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            docker_stub, docker_log = self._write_log_stub(
                tmpdir, "fake_docker.sh", "docker.log"
            )
            res = self._run_bash(
                ["--env", "prod", "--tenant-id=3"],
                extra_env={"DOCKER_BIN": str(docker_stub).replace("\\", "/")},
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            calls = docker_log.read_text(encoding="utf-8")
            self.assertIn(
                "docker-compose.prod.yml run --rm --no-deps web python manage.py verify_pr5c_activation --tenant-id 3",
                calls,
            )
            self.assertIn(
                "docker-compose.prod.yml run --rm --no-deps web python manage.py reconcile_wallet_balances --tenant-id 3",
                calls,
            )

    def test_propagates_nonzero_exit_on_verification_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            py_stub, _ = self._write_log_stub(
                tmpdir, "failing_python.sh", "python.log", exit_code=1
            )
            res = self._run_bash(
                ["--env", "local", "--tenant-id", "7"],
                extra_env={"PYTHON_BIN": str(py_stub).replace("\\", "/")},
            )
            self.assertNotEqual(res.returncode, 0)
