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


class VerifyBackupRestoreScriptTests(SimpleTestCase):
    script_path = Path(settings.BASE_DIR) / "scripts" / "verify_backup_restore.sh"

    def _run_bash(self, args, extra_env=None):
        bash = _find_bash_executable()
        if not bash:
            self.skipTest("bash executable not available")
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        # Convert Windows paths to forward-slash paths for Git Bash compatibility
        script_arg = str(self.script_path).replace("\\", "/")
        return subprocess.run(
            [bash, script_arg, *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def _create_stub_tooling(
        self,
        tmpdir,
        *,
        source_tables="25",
        restored_tables="25",
        source_users="3",
        restored_users="3",
        source_bookings="5",
        restored_bookings="5",
    ):
        tmp_path = Path(tmpdir)
        docker_log = tmp_path / "docker.log"
        python_log = tmp_path / "python.log"

        docker_stub = tmp_path / "fake_docker.sh"
        docker_stub.write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{str(docker_log).replace(chr(92), '/')}"
if [[ "${{1:-}}" == "ps" ]]; then
    echo "tutor_booking_db"
    exit 0
fi
if [[ "${{1:-}}" == "exec" ]]; then
    shift
    # Check if pg_dump
    for arg in "$@"; do
        if [[ "$arg" == "pg_dump" ]]; then
            echo "-- fake SQL dump"
            echo "CREATE TABLE dummy (id int);"
            exit 0
        fi
    done
    # Otherwise psql query: inspect full args
    all_args="$*"
    if [[ "$all_args" == *"information_schema.tables"* ]]; then
        if [[ "$all_args" == *"-d tutor_booking_restore_test"* ]]; then
            echo "{restored_tables}"
        else
            echo "{source_tables}"
        fi
        exit 0
    fi
    if [[ "$all_args" == *"to_regclass('public.accounts_user')"* ]]; then
        echo "accounts_user"
        exit 0
    fi
    if [[ "$all_args" == *"to_regclass('public.booking_booking')"* ]]; then
        echo "booking_booking"
        exit 0
    fi
    if [[ "$all_args" == *"FROM accounts_user"* ]]; then
        if [[ "$all_args" == *"-d tutor_booking_restore_test"* ]]; then
            echo "{restored_users}"
        else
            echo "{source_users}"
        fi
        exit 0
    fi
    if [[ "$all_args" == *"FROM booking_booking"* ]]; then
        if [[ "$all_args" == *"-d tutor_booking_restore_test"* ]]; then
            echo "{restored_bookings}"
        else
            echo "{source_bookings}"
        fi
        exit 0
    fi
    exit 0
fi
exit 0
""",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(docker_stub, os.stat(docker_stub).st_mode | stat.S_IXUSR)

        python_stub = tmp_path / "fake_python.sh"
        python_stub.write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{str(python_log).replace(chr(92), '/')}"
exit 0
""",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(python_stub, os.stat(python_stub).st_mode | stat.S_IXUSR)

        return (
            str(docker_stub).replace("\\", "/"),
            str(python_stub).replace("\\", "/"),
            docker_log,
            python_log,
        )

    def test_help_prints_usage_including_verify_pr5a(self):
        self.assertTrue(
            self.script_path.exists(),
            f"Expected {self.script_path} to exist",
        )
        res = self._run_bash(["--help"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--verify-pr5a", res.stdout)
        self.assertIn("--env", res.stdout)

    def test_refuses_production_target_db(self):
        res = self._run_bash(["--env", "local", "--target-db", "tutor_booking_prod"])
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Refusing", res.stderr)

    def test_preflight_mode_skips_verify_pr5a_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()
            docker_bin, python_bin, docker_log, python_log = self._create_stub_tooling(
                tmpdir
            )
            res = self._run_bash(
                [
                    "--env",
                    "local",
                    "--skip-media",
                    "--backup-dir",
                    str(backup_dir).replace("\\", "/"),
                ],
                extra_env={
                    "DOCKER_BIN": docker_bin,
                    "PYTHON_BIN": python_bin,
                },
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            py_calls = python_log.read_text(encoding="utf-8")
            self.assertIn("verify_database_integrity", py_calls)
            self.assertNotIn("verify_pr5a_migration", py_calls)

            docker_calls = docker_log.read_text(encoding="utf-8")
            self.assertIn(
                'DROP DATABASE IF EXISTS "tutor_booking_restore_test"', docker_calls
            )

    def test_postflight_mode_runs_verify_pr5a_migration_when_opted_in(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()
            docker_bin, python_bin, docker_log, python_log = self._create_stub_tooling(
                tmpdir
            )
            res = self._run_bash(
                [
                    "--env",
                    "local",
                    "--skip-media",
                    "--verify-pr5a",
                    "--backup-dir",
                    str(backup_dir).replace("\\", "/"),
                ],
                extra_env={
                    "DOCKER_BIN": docker_bin,
                    "PYTHON_BIN": python_bin,
                },
            )
            self.assertEqual(
                res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            )
            py_calls = python_log.read_text(encoding="utf-8")
            self.assertIn("verify_database_integrity", py_calls)
            self.assertIn("verify_pr5a_migration", py_calls)

            docker_calls = docker_log.read_text(encoding="utf-8")
            self.assertIn(
                'DROP DATABASE IF EXISTS "tutor_booking_restore_test"', docker_calls
            )

    def test_table_count_mismatch_fails_and_cleanup_trap_still_drops_scratch_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_dir = Path(tmpdir) / "backups"
            backup_dir.mkdir()
            docker_bin, python_bin, docker_log, _ = self._create_stub_tooling(
                tmpdir, source_tables="25", restored_tables="24"
            )
            res = self._run_bash(
                [
                    "--env",
                    "local",
                    "--skip-media",
                    "--backup-dir",
                    str(backup_dir).replace("\\", "/"),
                ],
                extra_env={
                    "DOCKER_BIN": docker_bin,
                    "PYTHON_BIN": python_bin,
                },
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("table count mismatch", res.stderr.lower())

            docker_calls = docker_log.read_text(encoding="utf-8")
            self.assertIn(
                'DROP DATABASE IF EXISTS "tutor_booking_restore_test"', docker_calls
            )
