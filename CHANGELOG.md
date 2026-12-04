# Changelog

## Unreleased

### Upgrade notes (action needed)

- **New `elastic_fleet_package_flavor` variable, default `servers`.** Fleet Server installation and rolling package upgrades now read the flavor from this variable instead of a hardcoded value (the effective default is unchanged). The Elastic Agent role overrides it to `basic` for per-policy agent enrollments.

### Added

- `--check` completes end to end: read-only Fleet and Elasticsearch `uri` GETs run in check mode, the Fleet setup POST is skipped, and the README describes what `--check` previews versus skips.
- Explicit Elasticsearch or Kibana CAs take precedence over the Fleet Server CA fallback (`_ef_has_explicit_es_ca` / `_ef_has_explicit_kibana_ca`), so mixed CA deployments no longer silently reuse the wrong certificate.
- Validation: `elastic_fleet_elastic_host_entries` entries must be mappings with a `host`, `name` and an `is_default` flag; `name` and `token_name` must be non-empty; TLS material given for a custom output must be non-empty strings; in FIPS mode a key given by `key.path` is checked for an encrypted PEM header on disk.
- Preflight fails cleanly when the persisted output object lacks `ssl` or carries `ssl: null`, instead of crashing mid-run.
- `examples/requirements.yml` lists `community.general`, matching `requirements.yml`.

### Fixed

- An empty or truncated `elastic-fleet-state.json` no longer crashes `facts.yml`; the state file is only parsed when it holds a JSON object, and malformed content is treated as no state.
- Enrollment tokens no longer accumulate across policies: `_ef_enrollment_found` resets per policy, and an absent `token_name` falls back to the policy name instead of an empty key.
- Fleet Server rolling package upgrades pass `ELASTIC_AGENT_FLAVOR` like first install does, and `repoquery` version checks emit a proper newline per version instead of one glued string.
- `Enroll | Enroll as a Fleet Server` honours `elastic_fleet_no_log`, keeping the enrollment token out of task output.
- Tag drift: `elastic_fleet_enroll` now covers the enrollment and rolling-change includes, and the README tag list includes `elastic_fleet_system`.
- Dead variable `_ef_deployment_upgrade` removed, and `ssl_certificates` concatenations tolerate the variable being `None`.
- `molecule/default/verify.yml` gained the missing checks: package version, unit-file modes and ownership, firewalld `:8220`, an HTTPS probe of Fleet Server `:8220` from the Kibana host, the default output configuration, and the enrollment token.
- Molecule verify reads the enrollment-token list via `json['items']`; `json.items` resolved the dict's `items()` method and `selectattr` died on it instead of asserting.
