"""EF-09 execution-backed checks for unconditional Fleet credential suppression.

The replays include the role's real task files.  HTTP is confined to a temporary
loopback server; no Molecule scenario, live API, keystore, or service is used.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[1]
ES_SECRET = "fleet-super-secret-service-token"
POLICY_SECRET = "fleet-published-api-key-secret"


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


class LoopbackHandler(BaseHTTPRequestHandler):
    """Serve only the responses needed by the two real task replays."""

    def do_GET(self):
        self._respond()

    def do_POST(self):
        self._respond()

    def _respond(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        owner = self.server.owner
        path = urlsplit(self.path).path
        owner.requests.append({
            "method": self.command,
            "path": path,
            "authorization": self.headers.get("Authorization"),
        })

        if owner.kind == "elasticsearch" and path == "/":
            if owner.error:
                status, payload = 401, {"error": ES_SECRET}
            else:
                status, payload = 200, {"version": {"number": "9.5.4"}}
        elif path == "/api/fleet/agent_policies/agent-policy":
            status, payload = 404, {}
        elif path == "/api/fleet/agent_policies" and self.command == "POST":
            status, payload = 200, {}
        elif path == "/api/fleet/enrollment_api_keys" and self.command == "GET":
            if owner.error:
                status, payload = 500, {"error": POLICY_SECRET}
            else:
                status, payload = 200, {"total": 0, "perPage": 100, "items": []}
        elif path == "/api/fleet/enrollment_api_keys" and self.command == "POST":
            status, payload = 200, {"item": {"api_key": POLICY_SECRET}}
        else:
            status, payload = 404, {"error": "unexpected loopback path"}

        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        # Keep test output free of request URLs, headers, and response bodies.
        pass


class LoopbackServer:
    def __init__(self, kind, error=False):
        self.kind = kind
        self.error = error
        self.requests = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        self.httpd.daemon_threads = True
        self.httpd.owner = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.httpd.server_address
        return f"http://{host}:{port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class RealTaskReplay:
    """Run a real role task file with a loopback HTTP endpoint."""

    def __init__(self, directory, kind, server):
        self.directory = Path(directory)
        self.kind = kind
        self.server = server
        self.playbook = self.directory / "playbook.yml"

    def run(self, no_log_setting=None):
        if self.kind == "elasticsearch":
            task_file = ROOT / "tasks/elasticsearch_check.yml"
            variables = {
                "elastic_fleet_elasticsearch_hosts": [self.server.url],
                "elastic_fleet_elasticsearch_url": self.server.url,
                "elastic_fleet_service_token": ES_SECRET,
                "elastic_fleet_api_timeout": 5,
                "elastic_fleet_task_retries": 1,
                "elastic_fleet_task_delay": 0,
                "elastic_fleet_version": "9.5.4",
                "_ef_es_auth_headers": {"Authorization": f"Bearer {ES_SECRET}"},
                "_ef_es_ca_file": "",
            }
            tasks = [{
                "name": "Replay the real Elasticsearch credential tasks",
                "ansible.builtin.include_tasks": str(task_file),
            }]
            module_defaults = None
        else:
            task_file = ROOT / "tasks/agent_policies.yml"
            variables = {
                "elastic_fleet_agent_policies": [{"id": "agent-policy", "name": "Agent Policy"}],
                "elastic_fleet_policy_namespace": "default",
                "elastic_fleet_agent_policy_description": "loopback fixture",
                "elastic_fleet_enrollment_token_name": "Default",
                "elastic_fleet_public_urls": ["https://fleet.example.test:8220"],
                "elastic_fleet_task_retries": 1,
                "elastic_fleet_task_delay": 0,
                "elastic_fleet_kibana_api_key": "loopback-kibana-auth",
                "elastic_fleet_kibana_username": "",
                "elastic_fleet_kibana_password": "",
                "_ef_kibana_url": self.server.url,
                "_ef_kibana_headers": {"Authorization": "ApiKey loopback-kibana-auth"},
                "_ef_kibana_basic_auth": False,
                "expected_published_token": POLICY_SECRET,
            }
            tasks = [
                {
                    "name": "Replay the real agent policy and enrollment token tasks",
                    "ansible.builtin.include_tasks": str(task_file),
                },
                {
                    "name": "Fixture verifies publication without displaying the token",
                    "ansible.builtin.assert": {
                        "that": ["elastic_fleet_enrollment_tokens['agent-policy'] == expected_published_token"]
                    },
                    "no_log": True,
                },
            ]
            # This is the same authenticated uri default used by fleet_settings.yml.
            module_defaults = {
                "ansible.builtin.uri": {
                    "headers": "{{ _ef_kibana_headers }}",
                    "url_username": "{{ elastic_fleet_kibana_username if _ef_kibana_basic_auth | bool else omit }}",
                    "url_password": "{{ elastic_fleet_kibana_password if _ef_kibana_basic_auth | bool else omit }}",
                    "force_basic_auth": "{{ _ef_kibana_basic_auth | bool }}",
                    "validate_certs": True,
                    "timeout": 5,
                    "body_format": "json",
                }
            }

        play = {
            "name": "EF-09 temporary loopback replay",
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": variables,
            "tasks": tasks,
        }
        if module_defaults is not None:
            play["module_defaults"] = module_defaults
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


class EF09SecretSuppressionStaticTests(unittest.TestCase):
    def test_conditional_no_log_setting_is_removed_from_role_tasks(self):
        for path in (ROOT / "tasks").glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("elastic_fleet_no_log", text, str(path))

    def test_credential_bearing_replay_tasks_have_unconditional_no_log(self):
        names = {
            "tasks/elasticsearch_check.yml": [
                "Elasticsearch | Probe every Elasticsearch host with the service token",
                "Elasticsearch | Summarise probe results",
                "Elasticsearch | Verify connectivity and the service token",
            ],
            "tasks/agent_policies.yml": [
                "Fleet | Look up the first page of enrollment tokens of the agent policies",
                "Fleet | Look up remaining enrollment token pages",
                "Fleet | Collect enrollment tokens from every page",
                "Fleet | Create missing enrollment tokens",
                "Fleet | Publish the enrollment URLs and tokens",
            ],
            "tasks/enrollment_token_page_plan.yml": [
                "Plan additional enrollment token pages for {{ _ef_policy_tokens.item.id }}",
            ],
        }
        for relative_path, task_names in names.items():
            for name in task_names:
                self.assertIs(task_named(relative_path, name).get("no_log"), True, name)

    def test_molecule_and_default_settings_cannot_disable_suppression(self):
        scenario = yaml.safe_load((ROOT / "molecule/default/molecule.yml").read_text(encoding="utf-8"))
        fleet_vars = scenario["provisioner"]["inventory"]["group_vars"]["fleet_server"]
        self.assertIs(fleet_vars["elastic_fleet_no_log"], True)
        defaults = yaml.safe_load((ROOT / "defaults/main.yml").read_text(encoding="utf-8"))
        self.assertIs(defaults["elastic_fleet_no_log"], True)

    def test_molecule_credential_tasks_always_suppress_output(self):
        expected = {
            "molecule/default/prepare.yml": [
                "Create the keystore and the superuser",
                "Wait for the cluster",
                "Create the service tokens for Kibana and Fleet Server",
                "Keep the service tokens on the controller",
                "Configure Kibana",
                "Wait for Kibana",
            ],
            "molecule/default/verify.yml": [
                "Kibana is available",
                "The Fleet Server host is registered and active",
                "Default Elasticsearch output in Kibana points at the test cluster",
                "The agent policy has an enrollment token",
                "Assert the agent-policy enrollment token is active",
            ],
        }
        for relative_path, names in expected.items():
            for name in names:
                self.assertIs(task_named(relative_path, name).get("no_log"), True, name)


class EF09SecretSuppressionReplayTests(unittest.TestCase):
    def run_replay(self, kind, no_log_setting=None, error=False):
        with tempfile.TemporaryDirectory(prefix="fleet-ef09-") as directory:
            with LoopbackServer(kind, error=error) as server:
                result = RealTaskReplay(directory, kind, server).run(no_log_setting)
                requests = list(server.requests)
        return result, requests

    def assert_secrets_absent(self, result):
        output = result.stdout + result.stderr
        for secret in (ES_SECRET, POLICY_SECRET):
            if secret in output:
                self.fail("credential appeared in verbose replay output")

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_elasticsearch_false_setting_is_suppressed_in_verbose_replay(self):
        result, requests = self.run_replay("elasticsearch", no_log_setting=False)
        self.assertEqual(result.returncode, 0)
        self.assert_secrets_absent(result)
        self.assertEqual(requests[0]["authorization"], f"Bearer {ES_SECRET}")

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_elasticsearch_default_setting_is_suppressed_in_verbose_replay(self):
        result, _ = self.run_replay("elasticsearch")
        self.assertEqual(result.returncode, 0)
        self.assert_secrets_absent(result)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_elasticsearch_error_is_sanitized_in_verbose_replay(self):
        result, _ = self.run_replay("elasticsearch", no_log_setting=False, error=True)
        self.assertNotEqual(result.returncode, 0)
        self.assert_secrets_absent(result)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_enrollment_publication_false_setting_is_suppressed_in_verbose_replay(self):
        result, requests = self.run_replay("agent_policies", no_log_setting=False)
        self.assertEqual(result.returncode, 0)
        self.assert_secrets_absent(result)
        self.assertTrue(any(
            request["method"] == "POST" and request["path"] == "/api/fleet/enrollment_api_keys"
            for request in requests
        ))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_enrollment_publication_default_setting_is_suppressed_in_verbose_replay(self):
        result, _ = self.run_replay("agent_policies")
        self.assertEqual(result.returncode, 0)
        self.assert_secrets_absent(result)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed")
    def test_enrollment_lookup_error_is_sanitized_in_verbose_replay(self):
        result, _ = self.run_replay("agent_policies", no_log_setting=False, error=True)
        self.assertNotEqual(result.returncode, 0)
        self.assert_secrets_absent(result)


if __name__ == "__main__":
    unittest.main()
