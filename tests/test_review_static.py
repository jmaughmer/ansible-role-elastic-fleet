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


class EF04ElasticsearchReachabilityTests(unittest.TestCase):
    def test_bootstrap_and_every_configured_node_must_be_healthy(self):
        probe = task_named(
            "tasks/elasticsearch_check.yml",
            "Elasticsearch | Probe every Elasticsearch host with the service token",
        )
        self.assertEqual(probe["loop"], "{{ _ef_es_probe_urls }}")
        bootstrap = task_named(
            "tasks/elasticsearch_check.yml",
            "Elasticsearch | Verify the selected bootstrap URL is healthy",
        )["ansible.builtin.assert"]
        self.assertIn("elastic_fleet_elasticsearch_url", str(bootstrap["that"]))
        self.assertIn("equalto', 200", str(bootstrap["that"]))
        connectivity = task_named(
            "tasks/elasticsearch_check.yml",
            "Elasticsearch | Verify connectivity and the service token",
        )["ansible.builtin.assert"]
        self.assertIn("_ef_es_unreachable | length == 0", connectivity["that"])


class EF05CertificateSANTests(unittest.TestCase):
    def test_missing_public_url_sans_fail_unless_explicitly_overridden(self):
        defaults = yaml.safe_load((ROOT / "defaults/main.yml").read_text())
        self.assertIs(defaults["elastic_fleet_allow_missing_certificate_sans"], False)
        check = task_named("tasks/certificates.yml", "Certificates | Verify Fleet Server URL SANs")
        assertions = check["ansible.builtin.assert"]
        self.assertIn("elastic_fleet_allow_missing_certificate_sans", str(assertions["that"]))
        self.assertIn("_ef_cert_san.rc", str(assertions["that"]))
        self.assertNotIn("ansible.builtin.debug", check)


class EF06PackageFlavorTests(unittest.TestCase):
    def test_exact_basic_install_is_detected_before_enrollment(self):
        flavor = task_named("tasks/facts.yml", "Facts | Read the installed Elastic Agent package flavor")
        self.assertEqual(flavor["ansible.builtin.slurp"]["src"], "/var/lib/elastic-agent/.flavor")
        check = task_named(
            "tasks/preflight.yml", "Preflight | Verify the installed package flavor supports Fleet Server"
        )["ansible.builtin.assert"]
        self.assertIn("_ef_package_flavor == 'servers'", str(check["that"]))
        self.assertIn("ELASTIC_AGENT_FLAVOR=servers", check["fail_msg"])


class EF07RunOnceConsistencyTests(unittest.TestCase):
    def test_all_run_once_inputs_are_compared_without_raw_credentials(self):
        record = task_named(
            "tasks/preflight.yml", "Preflight | Record the Fleet settings this host expects"
        )["ansible.builtin.set_fact"]["_ef_fleet_settings_fact"]
        for field in (
            "version", "kibana", "policy", "public_urls", "server_host", "output",
            "agent_policies", "agent_policy_description", "enrollment_token_name",
        ):
            self.assertIn(field, record)
        self.assertIn("api_key_sha256", record["kibana"])
        self.assertIn("password_sha256", record["kibana"])
        self.assertNotIn("api_key", record["kibana"])
        self.assertNotIn("password", record["kibana"])
        self.assertIn("ca_sha256", record["output"])
        verify = task_named(
            "tasks/preflight.yml", "Preflight | Verify every Fleet Server expects the same Fleet settings"
        )
        self.assertTrue(verify["run_once"])


class EF08EnrollmentTokenPaginationTests(unittest.TestCase):
    def test_token_lookup_reads_all_pages_and_rejects_duplicates(self):
        first = task_named(
            "tasks/agent_policies.yml",
            "Fleet | Look up the first page of enrollment tokens of the agent policies",
        )
        self.assertIn("page=1", first["ansible.builtin.uri"]["url"])
        remaining = task_named(
            "tasks/agent_policies.yml", "Fleet | Look up remaining enrollment token pages"
        )
        self.assertIn("page={{ item.page }}", remaining["ansible.builtin.uri"]["url"])
        plan = (ROOT / "tasks/enrollment_token_page_plan.yml").read_text()
        self.assertIn("_ef_token_total", plan)
        self.assertIn("range(2, _ef_token_page_count + 1)", plan)
        duplicate = task_named(
            "tasks/agent_policies.yml", "Fleet | Reject duplicate active enrollment tokens"
        )
        self.assertIn("_ef_enrollment_token_matches", str(duplicate["ansible.builtin.assert"]["that"]))


class X01MoleculeSafetyTests(unittest.TestCase):
    def test_vmids_are_required_and_raw_destroy_steps_are_removed(self):
        scenario = yaml.safe_load((ROOT / "molecule/default/molecule.yml").read_text())
        self.assertNotIn("destroy", scenario["scenario"]["test_sequence"])
        for platform in scenario["platforms"]:
            self.assertIn(":?", platform["newid"])
            self.assertNotRegex(platform["newid"], r"930[8-9]|9310")
        readme = (ROOT / "README.md").read_text()
        self.assertIn("Direct `molecule test` invocation is prohibited", readme)
        self.assertIn("/root/labnet/mlab test -s default", readme)


class X02PrepareDNSTests(unittest.TestCase):
    def test_dhcp_resolver_is_preferred_and_package_prime_is_guarded(self):
        resolver = task_named(
            "molecule/default/prepare.yml", "Point resolv.conf at a verified DHCP DNS resolver"
        )["ansible.builtin.raw"]
        self.assertIn('device show "$iface"', resolver)
        self.assertIn('try_resolver "$dns"', resolver)
        self.assertIn('try_resolver "$gw"', resolver)
        self.assertNotIn("${dns:-$gw}", resolver)
        prime = task_named(
            "molecule/default/prepare.yml", "Prime DNS and package metadata"
        )["ansible.builtin.raw"]
        self.assertIn("command -v dnf", prime)


class X04SharedAptSourceTests(unittest.TestCase):
    def test_shared_source_is_signed_and_conflicts_fail_closed(self):
        repository = (ROOT / "tasks/repository.yml").read_text()
        self.assertNotIn("else 'Trusted: yes'", repository)
        source = task_named(
            "tasks/repository.yml", "Repository | Configure Elastic apt source"
        )["ansible.builtin.copy"]
        self.assertEqual(source["content"], "{{ _ef_apt_source_desired }}")
        conflict = task_named(
            "tasks/repository.yml", "Repository | Reject conflicting shared Elastic apt source"
        )["ansible.builtin.assert"]
        self.assertIn("_ef_apt_source_existing.content", str(conflict["that"]))
        required = task_named(
            "tasks/repository.yml", "Repository | Require signed shared Elastic apt sources"
        )["ansible.builtin.assert"]
        self.assertIn("elastic_fleet_repo_gpgcheck", str(required["that"]))


class X05SatelliteOverrideTests(unittest.TestCase):
    def test_stale_role_owned_overrides_are_removed_and_recorded(self):
        remove = task_named(
            "tasks/repository.yml", "Repository | Remove stale role-owned Satellite content overrides"
        )
        self.assertIn("--remove={{ item }}", remove["ansible.builtin.command"]["argv"])
        self.assertIn("_ef_sat_previous_overrides", remove["loop"])
        record = task_named(
            "tasks/repository.yml", "Repository | Record role-owned Satellite content override keys"
        )["ansible.builtin.copy"]
        self.assertEqual(record["dest"], "{{ _ef_sat_override_state }}")
        self.assertEqual(record["mode"], "0600")
        self.assertIn(".ansible-satellite-repo-overrides.json", (ROOT / "vars/main.yml").read_text())


class X07KibanaFailoverExampleTests(unittest.TestCase):
    def test_fleet_examples_use_the_kibana_vip(self):
        for relative in (
            "examples/inventory/group_vars/fleet_server/main.yml",
            "README.md",
        ):
            text = (ROOT / relative).read_text()
            self.assertIn('elastic_fleet_kibana_url: "https://kibana.example.com:5601"', text)
            self.assertNotIn('elastic_fleet_kibana_url: "https://kb-1.example.com:5601"', text)


class X09AdditiveFirewallPolicyTests(unittest.TestCase):
    def test_stale_rule_and_trust_policy_is_explicit(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("additive", readme)
        self.assertIn("does not manage fapolicyd trust files", readme)
        firewall = (ROOT / "tasks/firewall.yml").read_text()
        self.assertIn("intentionally additive", firewall)


class EF01EnrollmentRecoveryTests(unittest.TestCase):
    def test_unrecognized_enrollment_requires_explicit_confirmation(self):
        defaults = yaml.safe_load((ROOT / "defaults/main.yml").read_text())
        self.assertIs(defaults["elastic_fleet_force_unrecognized_enrollment"], False)
        check = task_named(
            "tasks/preflight.yml", "Preflight | Confirm replacement of an unrecognized enrollment"
        )["ansible.builtin.assert"]
        self.assertIn("elastic_fleet_force_unrecognized_enrollment", str(check["that"]))
        variables = (ROOT / "vars/main.yml").read_text()
        self.assertIn("_ef_enroll_force", variables)
        self.assertIn("['--force'] if _ef_enroll_force", variables)

    def test_enrollment_restores_state_and_prior_service_on_failure(self):
        enrollment = task_named("tasks/enroll_host.yml", "Enroll | Enroll Fleet Server with recovery")
        rescue_names = [task["name"] for task in enrollment["rescue"]]
        self.assertIn("Enroll | Restore the previous enrollment record", rescue_names)
        self.assertIn("Enroll | Remove an incomplete enrollment record", rescue_names)
        self.assertIn("Enroll | Restore the prior running Elastic Agent service", rescue_names)
        self.assertIn("Enroll | Restore the prior stopped Elastic Agent service", rescue_names)
        self.assertIn("_ef_enroll_state_completed", enrollment["block"][3]["ansible.builtin.set_fact"])

    def test_rolling_rescue_recovers_the_failed_batch(self):
        rolling = (ROOT / "tasks/restart_batch.yml").read_text()
        self.assertIn("Rolling | Start Elastic Agent after failed batch", rolling)
        self.assertIn('loop: "{{ _ef_batch }}"', rolling)
        self.assertIn("Rolling | Wait for recovered Fleet Servers", rolling)
        self.assertIn("_ef_wait_ignore_errors: true", rolling)
        ready = task_named("tasks/wait_ready.yml", "Ready | Wait for Fleet Server on {{ _ef_wait_host }}")
        self.assertIn("_ef_wait_ignore_errors", ready["ignore_errors"])


if __name__ == "__main__":
    unittest.main()
