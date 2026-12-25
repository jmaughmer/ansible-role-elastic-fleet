"""Execution-backed X-04 keyring protection checks using only temporary files."""

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
OLD_KEY = b"OLD-KEY\n"
NEW_KEY = b"NEW-KEY\n"


def checksum(content):
    return "sha256:" + hashlib.sha256(content).hexdigest()


def walk_tasks(value):
    if isinstance(value, list):
        for item in value:
            yield from walk_tasks(item)
    elif isinstance(value, dict):
        if "name" in value:
            yield value
        for child in value.values():
            yield from walk_tasks(child)


MOCK_GET_URL = r'''import hashlib
import json
import os
from pathlib import Path
from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec=dict(
        url=dict(type="str", required=True),
        dest=dict(type="path", required=True),
        force=dict(type="bool", default=False),
        checksum=dict(type="str", default=""),
        owner=dict(type="str"),
        group=dict(type="str"),
        mode=dict(type="str"),
    ))
    params = module.params
    destination = Path(params["dest"])
    content = params["url"].rsplit("://", 1)[-1].encode("utf-8") + b"\n"
    previous = destination.read_bytes() if destination.exists() else None
    with Path(os.environ["EF_MOCK_LOG"]).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({
            "operation": "get_url",
            "url": params["url"],
            "dest": str(destination),
            "force": params["force"],
            "checksum": params["checksum"],
        }) + "\n")

    algorithm = "sha256"
    expected = ""
    if params["checksum"]:
        algorithm, expected = params["checksum"].split(":", 1)
        actual = hashlib.new(algorithm, content).hexdigest()
        if actual.lower() != expected.lower():
            module.fail_json(msg="mock download checksum mismatch")

    if previous is not None and params["checksum"] and not params["force"]:
        current = hashlib.new(algorithm, previous).hexdigest()
        if current.lower() == expected.lower():
            module.exit_json(changed=False, dest=str(destination), mocked="get_url")
        module.fail_json(msg="mock existing destination checksum mismatch")

    # The old task's force:false/no-checksum path is intentionally reproduced:
    # the regression fixture must be able to catch an actual replacement.
    destination.write_bytes(content)
    module.exit_json(
        changed=previous != content,
        dest=str(destination),
        mocked="get_url",
    )


main()
'''


MOCK_COPY = r'''import json
import os
from pathlib import Path
from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec=dict(
        content=dict(type="str", default=""),
        dest=dict(type="path", required=True),
        owner=dict(type="str"),
        group=dict(type="str"),
        mode=dict(type="str"),
    ))
    params = module.params
    destination = Path(params["dest"])
    content = params["content"]
    previous = destination.read_text(encoding="utf-8") if destination.exists() else None
    with Path(os.environ["EF_MOCK_LOG"]).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({
            "operation": "copy",
            "dest": str(destination),
        }) + "\n")
    destination.write_text(content, encoding="utf-8")
    module.exit_json(changed=previous != content, dest=str(destination), mocked="copy")


main()
'''


MOCK_APT = r'''import json
import os
from pathlib import Path
from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec=dict(
        update_cache=dict(type="bool", default=False),
        lock_timeout=dict(type="int", default=0),
    ))
    with Path(os.environ["EF_MOCK_LOG"]).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"operation": "apt"}) + "\n")
    module.exit_json(changed=False, mocked="apt")


main()
'''


class KeyringReplay:
    """Run the real Fleet apt block with temporary module-boundary mocks."""

    def __init__(self, directory):
        self.root = Path(directory)
        self.keyring = self.root / "elastic.asc"
        self.source = self.root / "elastic.sources"
        self.sentinel = self.root / "following-task-executed"
        self.log = self.root / "mock-operations.jsonl"
        self.library = self.root / "library"
        self.library.mkdir()
        (self.library / "mock_get_url.py").write_text(MOCK_GET_URL, encoding="utf-8")
        (self.library / "mock_copy.py").write_text(MOCK_COPY, encoding="utf-8")
        (self.library / "mock_apt.py").write_text(MOCK_APT, encoding="utf-8")

        document = yaml.safe_load((ROOT / "tasks/repository.yml").read_text(encoding="utf-8"))
        apt_block = next(
            task for task in document
            if task.get("name") == "Repository | Elastic apt repository"
        )
        replay = copy.deepcopy(apt_block)
        self._replace_module_boundaries(replay)
        self.replay_tasks = self.root / "apt-replay.yml"
        self.replay_tasks.write_text(
            yaml.safe_dump([replay], sort_keys=False), encoding="utf-8"
        )

    def _replace_module_boundaries(self, value):
        if isinstance(value, list):
            for item in value:
                self._replace_module_boundaries(item)
            return
        if not isinstance(value, dict):
            return
        for key in list(value):
            replacement = {
                "ansible.builtin.get_url": "mock_get_url",
                "ansible.builtin.copy": "mock_copy",
                "ansible.builtin.apt": "mock_apt",
            }.get(key)
            if replacement:
                value[replacement] = value.pop(key)
            else:
                self._replace_module_boundaries(value[key])
        # The fixture runs as the current user, not necessarily root. This only
        # changes ownership metadata; all paths remain below the temp directory.
        file_module = value.get("ansible.builtin.file")
        if file_module:
            file_module.pop("owner", None)
            file_module.pop("group", None)

    def run(self, checksum_value="", rotate=False):
        playbook = [{
            "name": "X-04 temporary Fleet keyring replay",
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {
                "elastic_fleet_repo_source": "elastic",
                "_ef_pkg_mgr": "apt",
                "elastic_fleet_repo_gpgcheck": True,
                "elastic_fleet_repo_gpgkey": "mock://NEW-KEY",
                "elastic_fleet_repo_gpgkey_checksum": checksum_value,
                "elastic_fleet_repo_gpgkey_rotate": rotate,
                "elastic_fleet_repo_baseurl": "https://packages.example.test/apt",
                "elastic_fleet_task_retries": 1,
                "elastic_fleet_task_delay": 0,
                "elastic_fleet_dnf_lock_timeout": 1,
                "_ef_apt_keyring": str(self.keyring),
                "_ef_apt_source": str(self.source),
            },
            "tasks": [
                {
                    "name": "Replay the real Fleet apt repository block",
                    "ansible.builtin.include_tasks": str(self.replay_tasks),
                },
                {
                    "name": "Fixture sentinel after repository tasks",
                    "mock_copy": {
                        "content": "reached\n",
                        "dest": str(self.sentinel),
                    },
                },
            ],
        }]
        playbook_path = self.root / "playbook.yml"
        playbook_path.write_text(
            yaml.safe_dump(playbook, sort_keys=False), encoding="utf-8"
        )
        environment = os.environ.copy()
        environment.update({
            "ANSIBLE_LIBRARY": str(self.library),
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_RETRY_FILES_ENABLED": "0",
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False",
            "EF_MOCK_LOG": str(self.log),
        })
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook_path)],
            cwd=ROOT,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )

    def operations(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
        ]


class X04KeyringProtectionTests(unittest.TestCase):
    def run_case(self, existing=None, checksum_value="", rotate=False):
        with tempfile.TemporaryDirectory(prefix="fleet-x04-") as directory:
            fixture = KeyringReplay(directory)
            if existing is not None:
                fixture.keyring.write_bytes(existing)
            result = fixture.run(checksum_value=checksum_value, rotate=rotate)
            return {
                "result": result,
                "keyring": fixture.keyring.read_bytes() if fixture.keyring.exists() else None,
                "source": fixture.source.read_bytes() if fixture.source.exists() else None,
                "sentinel": fixture.sentinel.exists(),
                "operations": fixture.operations(),
            }

    def assert_refused_without_replacement(self, case):
        output = case["result"].stdout + case["result"].stderr
        self.assertNotEqual(case["result"].returncode, 0, output)
        self.assertEqual(case["keyring"], OLD_KEY, output)
        self.assertFalse(case["sentinel"], output)
        self.assertEqual(
            [operation for operation in case["operations"] if operation["operation"] == "get_url"],
            [],
            output,
        )

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_existing_unvalidated_old_key_is_refused_without_replacement(self):
        case = self.run_case(existing=OLD_KEY)
        self.assert_refused_without_replacement(case)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_rotation_without_a_checksum_is_refused(self):
        case = self.run_case(existing=OLD_KEY, rotate=True)
        self.assert_refused_without_replacement(case)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_checksum_divergence_requires_explicit_checked_rotation(self):
        case = self.run_case(existing=OLD_KEY, checksum_value=checksum(NEW_KEY))
        self.assert_refused_without_replacement(case)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_initial_download_control(self):
        case = self.run_case()
        output = case["result"].stdout + case["result"].stderr
        self.assertEqual(case["result"].returncode, 0, output)
        self.assertEqual(case["keyring"], NEW_KEY, output)
        self.assertIsNotNone(case["source"], output)
        self.assertTrue(case["sentinel"], output)
        downloads = [operation for operation in case["operations"] if operation["operation"] == "get_url"]
        self.assertEqual(len(downloads), 1, output)
        self.assertFalse(downloads[0]["force"], output)
        self.assertEqual(downloads[0]["checksum"], "", output)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_valid_explicit_checked_rotation_control(self):
        case = self.run_case(
            existing=OLD_KEY,
            checksum_value=checksum(NEW_KEY),
            rotate=True,
        )
        output = case["result"].stdout + case["result"].stderr
        self.assertEqual(case["result"].returncode, 0, output)
        self.assertEqual(case["keyring"], NEW_KEY, output)
        self.assertTrue(case["sentinel"], output)
        downloads = [operation for operation in case["operations"] if operation["operation"] == "get_url"]
        self.assertEqual(len(downloads), 1, output)
        self.assertTrue(downloads[0]["force"], output)
        self.assertEqual(downloads[0]["checksum"], checksum(NEW_KEY), output)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_rotation_with_wrong_checksum_cannot_replace_old_key(self):
        case = self.run_case(
            existing=OLD_KEY,
            checksum_value=checksum(b"WRONG-KEY\n"),
            rotate=True,
        )
        output = case["result"].stdout + case["result"].stderr
        self.assertNotEqual(case["result"].returncode, 0, output)
        self.assertEqual(case["keyring"], OLD_KEY, output)
        self.assertFalse(case["sentinel"], output)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_matching_checksum_is_an_idempotent_control(self):
        case = self.run_case(existing=NEW_KEY, checksum_value=checksum(NEW_KEY))
        output = case["result"].stdout + case["result"].stderr
        self.assertEqual(case["result"].returncode, 0, output)
        self.assertEqual(case["keyring"], NEW_KEY, output)
        self.assertTrue(case["sentinel"], output)
        self.assertEqual(
            [operation for operation in case["operations"] if operation["operation"] == "get_url"],
            [],
            output,
        )


class X04KeyringProtectionStaticTests(unittest.TestCase):
    def test_real_task_has_checksum_and_explicit_rotation_guards(self):
        defaults = yaml.safe_load((ROOT / "defaults/main.yml").read_text(encoding="utf-8"))
        self.assertIn("elastic_fleet_repo_gpgkey_checksum", defaults)
        self.assertIs(defaults["elastic_fleet_repo_gpgkey_rotate"], False)
        tasks = list(walk_tasks(yaml.safe_load((ROOT / "tasks/repository.yml").read_text(encoding="utf-8"))))
        by_name = {task.get("name"): task for task in tasks}
        download = by_name["Repository | Download Elastic GPG key"]["ansible.builtin.get_url"]
        self.assertEqual(download["force"], "{{ elastic_fleet_repo_gpgkey_rotate | bool }}")
        self.assertIn("elastic_fleet_repo_gpgkey_checksum", download["checksum"])
        validation = by_name["Repository | Validate Elastic apt keyring checksum and rotation"]
        self.assertIn("_ef_apt_keyring_existing.stat.checksum", str(validation))
        self.assertIn("elastic_fleet_repo_gpgkey_rotate", str(validation))


if __name__ == "__main__":
    unittest.main()
