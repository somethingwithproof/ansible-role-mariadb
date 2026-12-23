# SPDX-FileCopyrightText: 2026 Thomas Vincent <thomasvincent@gmail.com>
# SPDX-License-Identifier: MIT

"""Offline security contracts; no database or GitHub connection is used."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
MOCK_MYSQL = """#!/usr/bin/env python3
import os
import sys
query = sys.argv[-1]
case = os.environ.get('MOCK_CASE', 'success')
if query == 'SELECT 1;':
    sys.exit(1 if case == 'connection_failure' else 0)
if 'SHOW MASTER STATUS' in query:
    print('File: mysql-bin.000001\\nPosition: 128')
elif 'SHOW SLAVE STATUS' in query:
    print('Slave_IO_Running: ' + ('No' if case == 'inactive' else 'Yes'))
    print('Slave_SQL_Running: Yes')
elif 'SELECT COUNT(*)' in query:
    print('COUNT(*)\\n' + ('0' if case == 'missing_data' else '1'))
"""


class SecurityContracts(unittest.TestCase):
    """Protect credentials and preserve fail-closed test behavior."""

    def run_with_mocks(self, command, programs, case):
        """Execute real repository code with isolated command substitutes."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name, source in programs.items():
                target = folder / name
                target.write_text(source)
                target.chmod(0o700)
            environment = {
                **os.environ,
                "PATH": str(folder) + os.pathsep + os.environ["PATH"],
                "MOCK_CASE": case,
            }
            result = subprocess.run(
                command,
                env=environment,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            return result

    def test_replication_results(self):
        """Only successful connections, status and data may produce success."""
        command = ["bash", str(ROOT / "tests/helpers/test_replication.sh")]
        for case in [
            "success",
            "connection_failure",
            "inactive",
            "missing_data",
        ]:
            with self.subTest(case=case):
                result = self.run_with_mocks(
                    command,
                    {"mysql": MOCK_MYSQL, "sleep": "#!/bin/sh\nexit 0\n"},
                    case,
                )
                self.assertEqual(
                    result.returncode, 0 if case == "success" else 1
                )
                self.assertEqual(
                    "All replication tests passed!" in result.stdout,
                    case == "success",
                )

    def test_merge_uses_pinned_shared_workflow(self):
        """Auto-merge runs the shared workflow at a fixed commit, no secrets.

        The merge logic (all checks passing, --match-head-commit) lives in
        somethingwithproof/.github and is tested there.
        """
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/dependabot-auto-merge.yml").read_text()
        )
        job = workflow["jobs"]["merge"]
        self.assertRegex(
            job["uses"],
            r"^somethingwithproof/\.github/\.github/workflows/"
            r"dependabot-auto-merge\.yml@[0-9a-f]{40}$",
        )
        self.assertEqual(workflow["permissions"], {})
        self.assertEqual(
            job["permissions"],
            {
                "contents": "write",
                "pull-requests": "write",
                "checks": "read",
                "actions": "write",
            },
        )
        self.assertNotIn("secrets", job)

    def test_credential_templates_are_private(self):
        """Credential-bearing scripts must be root-only and redact diffs."""
        for file, source in [
            ("backup.yml", "mariadb_backup.sh.j2"),
            ("monitoring.yml", "mariadb_monitoring.sh.j2"),
        ]:
            tasks = yaml.safe_load((ROOT / "tasks" / file).read_text())
            task = next(
                task
                for task in tasks
                if task.get("ansible.builtin.template", {}).get("src") == source
            )
            template = task["ansible.builtin.template"]
            self.assertEqual(int(template["mode"], 8) & 0o077, 0)
            self.assertEqual(template["owner"], "root")
            self.assertTrue(task["no_log"])

    def test_backup_directory_has_one_owner(self):
        """Installation must not undo root-owned backup storage each run."""
        install = yaml.safe_load((ROOT / "tasks/install.yml").read_text())
        for task in install:
            directories = task.get("vars", {}).get("mariadb_directories", [])
            self.assertFalse(
                any("mariadb_backup_dir" in value for value in directories)
            )
        backups = yaml.safe_load((ROOT / "tasks/backup.yml").read_text())
        directory = next(
            task["ansible.builtin.file"]
            for task in backups
            if task.get("ansible.builtin.file", {}).get("state") == "directory"
        )
        self.assertEqual(directory["owner"], "root")
        self.assertEqual(directory["group"], "root")


if __name__ == "__main__":
    unittest.main()
