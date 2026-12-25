"""Focused static checks for review remediations; no live services are used."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def tasks(relative_path):
    return yaml.safe_load((ROOT / relative_path).read_text())


def walk_tasks(value):
    if isinstance(value, list):
        for item in value:
            yield from walk_tasks(item)
    elif isinstance(value, dict):
        if "name" in value:
            yield value
        for child in value.values():
            yield from walk_tasks(child)


def task_named(relative_path, name):
    return next(task for task in walk_tasks(tasks(relative_path)) if task.get("name") == name)


class EF02OutputComparisonTests(unittest.TestCase):
    def test_complete_output_is_compared_and_default_flags_are_written(self):
        compare = task_named(
            "tasks/fleet_settings.yml", "Fleet | Compare the Elasticsearch output"
        )["ansible.builtin.set_fact"]
        desired = compare["_ef_output_desired"]
        current = compare["_ef_output_current_normalized"]
        self.assertEqual(desired["type"], "elasticsearch")
        self.assertIs(desired["is_default"], True)
        self.assertIs(desired["is_default_monitoring"], True)
        for field in ("name", "type", "hosts", "ssl", "is_default", "is_default_monitoring"):
            self.assertIn(field, current)

        decide = task_named(
            "tasks/fleet_settings.yml", "Fleet | Decide whether the Elasticsearch output differs"
        )["ansible.builtin.set_fact"]["_ef_output_needs_update"]
        for field in ("name", "type", "hosts", "is_default", "is_default_monitoring"):
            self.assertIn(field, decide)

        update = task_named(
            "tasks/fleet_settings.yml", "Fleet | Update the Elasticsearch output"
        )
        self.assertEqual(update["when"], "_ef_output_needs_update")
        self.assertIn("_ef_output_desired", update["ansible.builtin.uri"]["body"])


class EF03FirewallDefaultTests(unittest.TestCase):
    def test_firewall_management_is_opt_in(self):
        defaults = yaml.safe_load((ROOT / "defaults/main.yml").read_text())
        self.assertIs(defaults["elastic_fleet_manage_firewall"], False)
        scenario = (ROOT / "molecule/default/molecule.yml").read_text()
        self.assertIn("elastic_fleet_manage_firewall: false", scenario)
        verify = task_named("molecule/default/verify.yml", "Firewalld allows 8220/tcp")
        self.assertIn("elastic_fleet_manage_firewall", str(verify["when"]))


if __name__ == "__main__":
    unittest.main()
