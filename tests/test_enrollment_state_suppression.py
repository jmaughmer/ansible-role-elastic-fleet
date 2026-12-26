"""EF-09 execution-backed checks for recorded enrollment-state suppression.

The replays include the role's real facts and enrollment task files.  Only
temporary local files and fake CLI executables are used; no Molecule scenario,
live API, keystore, or service is touched.
"""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
STATE_SALT = "ef09-recorded-salt-canary-4c91"
STATE_FINGERPRINT = "ef09-recorded-fingerprint-canary-82ad"
STATE_NESTED = "ef09-recorded-nested-canary-73ef"
STATE = {
    "salt": STATE_SALT,
    "fingerprint": STATE_FINGERPRINT,
    "nested": {"value": STATE_NESTED},
}
STATE_RAW = json.dumps(STATE, sort_keys=True).encode("utf-8")
STATE_BASE64 = base64.b64encode(STATE_RAW).decode("ascii")
STATE_CANARIES = {
    "complete base64 state": STATE_BASE64,
    "raw state": STATE_RAW.decode("utf-8"),
    "salt": STATE_SALT,
    "fingerprint": STATE_FINGERPRINT,
    "nested state value": STATE_NESTED,
}


def walk_tasks(value):
    if isinstance(value, list):
        for item in value:
            yield from walk_tasks(item)
    elif isinstance(value, dict):
        if "name" in value:
            yield value
        for key, child in value.items():
            if key != "name":
                yield from walk_tasks(child)


def task_named(relative_path, name):
    document = yaml.safe_load((ROOT / relative_path).read_text(encoding="utf-8"))
    return next(task for task in walk_tasks(document) if task.get("name") == name)


class EnrollmentStateReplay:
    """Run the real state tasks against a temporary state file and fake CLIs."""

    def __init__(self, directory, error=False):
        self.directory = Path(directory)
        self.error = error
        self.playbook = self.directory / "playbook.yml"

    def run(self, no_log_setting=None):
        state_file = self.directory / "recorded-state.json"
        state_file.write_bytes(STATE_RAW)
        fleet_enc = self.directory / "fleet.enc"
        fleet_enc.write_text("temporary fixture", encoding="utf-8")

        bin_dir = self.directory / "bin"
        bin_dir.mkdir()
        fake_commands = {
            "dpkg-query": "#!/bin/sh\nprintf '%s\\n' 'install ok installed 9.5.4'\n",
            "rpm": "#!/bin/sh\nprintf '%s\\n' '9.5.4'\n",
            "systemctl": "#!/bin/sh\nprintf '%s\\n' active\n",
        }
        for name, body in fake_commands.items():
            executable = bin_dir / name
            executable.write_text(body, encoding="utf-8")
            executable.chmod(0o755)

        variables = {
            # Skip the setup module and keep all command execution in the fake bin.
            "ansible_facts": {
                "os_family": "Debian",
                "distribution": "Ubuntu",
                "distribution_version": "24.04",
                "distribution_major_version": "24",
            },
            "_ef_state_file": str(state_file),
            "_ef_fleet_enc_file": str(fleet_enc),
            "_ef_status_url": "https://fleet.example.test/api/status",
            "elastic_fleet_task_retries": 1,
            "elastic_fleet_task_delay": 0,
            "elastic_fleet_version": "9.5.4",
            # An invalid argv type makes the real enrollment task fail after the
            # state has been read, providing an error-output control.
            "_ef_enroll_argv": 42 if self.error else [
                "/usr/bin/elastic-agent", "enroll", "--url=https://fleet.example.test"
            ],
            "_ef_has_server_ca": False,
            "elastic_fleet_service_token": "ef09-fixture-service-token",
            "_ef_ssl_key_passphrase": "ef09-fixture-passphrase",
            "elastic_fleet_reenroll_on_change": False,
            "elastic_fleet_restart_on_change": False,
            "elastic_fleet_force_restart": False,
            "expected_state": STATE,
            "expected_salt": STATE_SALT,
            "expected_fingerprint": STATE_FINGERPRINT,
            "expected_nested": STATE_NESTED,
        }
        tasks = [
            {
                "name": "Replay the real recorded-state facts tasks",
                "ansible.builtin.include_tasks": str(ROOT / "tasks/facts.yml"),
            },
            {
                "name": "Replay the real enrollment state tasks",
                "ansible.builtin.include_tasks": str(ROOT / "tasks/enrollment.yml"),
            },
        ]
        if not self.error:
            tasks.append({
                "name": "Fixture verifies state handling without displaying state",
                "ansible.builtin.assert": {
                    "that": [
                        "_ef_is_enrolled | bool",
                        "_ef_state.salt == expected_salt",
                        "_ef_state.fingerprint == expected_fingerprint",
                        "_ef_state.nested.value == expected_nested",
                        "(_ef_state_decoded | from_json) == expected_state",
                        "_ef_state_desired.salt == expected_salt",
                    ]
                },
                "no_log": True,
            })

        play = {
            "name": "EF-09 temporary enrollment-state replay",
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": variables,
            "environment": {
                "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")
            },
            "tasks": tasks,
        }
        self.playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")

        command = [
            "ansible-playbook", "-vvv", "-i", "localhost,", "-c", "local", str(self.playbook)
        ]
        if no_log_setting is not None:
            command.extend(["--extra-vars", json.dumps({"elastic_fleet_no_log": no_log_setting})])
        environment = os.environ.copy()
        environment.update({
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_RETRY_FILES_ENABLED": "0",
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False",
        })
        return subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )


class EF09EnrollmentStateStaticTests(unittest.TestCase):
    def test_every_recorded_state_task_has_unconditional_no_log(self):
        names = {
            "tasks/facts.yml": [
                "Facts | Check for an existing Fleet enrollment",
                "Facts | Read the recorded enrollment state",
                "Facts | Set Fleet Server facts",
                "Facts | Parse the recorded enrollment state",
                "Facts | Derive version and enrollment facts",
                "Facts | Report recorded enrollment state summary",
            ],
            "tasks/enrollment.yml": [
                "Enrollment | Choose fingerprint salt",
                "Enrollment | Work out the enrollment for this host",
                "Enrollment | Decide what this host needs",
                "Enrollment | Plan rolling changes",
                "Enrollment | Report a re-enrollment that was skipped",
                "Enrollment | Report a restart that was skipped",
            ],
            "tasks/enroll_host.yml": [
                "Enroll | Check for the prior role enrollment record",
                "Enroll | Read the prior role enrollment record",
                "Enroll | Initialize enrollment recovery markers",
                "Enroll | Mark the enrollment record completed",
                "Enroll | Restore the previous enrollment record",
                "Enroll | Remove an incomplete enrollment record",
            ],
        }
        for relative_path, task_names in names.items():
            for name in task_names:
                self.assertIs(task_named(relative_path, name).get("no_log"), True, name)

    def test_state_summary_contains_only_non_secret_metadata(self):
        summary = task_named(
            "tasks/facts.yml", "Facts | Report recorded enrollment state summary"
        )
        message = summary["ansible.builtin.debug"]["msg"]
        for expression in ("b64decode", "from_json", "to_json", "to_nice_json"):
            self.assertNotIn(expression, message)
        self.assertNotIn("{{ _ef_state }}", message)
        self.assertNotIn("{{ _ef_state_raw.content }}", message)
        self.assertNotIn("{{ _ef_state_decoded }}", message)


class EF09EnrollmentStateReplayTests(unittest.TestCase):
    def run_replay(self, no_log_setting=None, error=False):
        with tempfile.TemporaryDirectory(prefix="fleet-ef09-state-") as directory:
            return EnrollmentStateReplay(directory, error=error).run(no_log_setting)

    def assert_state_canaries_absent(self, result):
        output = result.stdout + result.stderr
        for label, canary in STATE_CANARIES.items():
            if canary in output:
                self.fail(f"{label} appeared in verbose replay output")

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_complete_state_and_salt_canaries_are_absent_with_legacy_false_setting(self):
        result = self.run_replay(no_log_setting=False)
        self.assertEqual(result.returncode, 0)
        self.assert_state_canaries_absent(result)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_complete_state_and_salt_canaries_are_absent_with_default_setting(self):
        result = self.run_replay()
        self.assertEqual(result.returncode, 0)
        self.assert_state_canaries_absent(result)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_state_error_is_sanitized_in_verbose_replay(self):
        result = self.run_replay(no_log_setting=False, error=True)
        self.assertNotEqual(result.returncode, 0)
        self.assert_state_canaries_absent(result)


if __name__ == "__main__":
    unittest.main()
