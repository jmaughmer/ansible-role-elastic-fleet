# Changelog

## Unreleased

### Upgrade notes (action needed)

- **New `elastic_fleet_package_flavor` variable, default `servers`.** Fleet Server installation and rolling package upgrades now read the flavor from this variable instead of a hardcoded value (the effective default is unchanged). The Elastic Agent role overrides it to `basic` for per-policy agent enrollments.

### Added

- `--check` completes end to end: read-only Fleet and Elasticsearch `uri` GETs (including the readiness probes) run in check mode, the Fleet setup POST is skipped, and the README describes what `--check` previews versus skips.
- Explicit Elasticsearch or Kibana CAs take precedence over the Fleet Server CA fallback (`_ef_has_explicit_es_ca` / `_ef_has_explicit_kibana_ca`), so mixed CA deployments no longer silently reuse the wrong certificate.
- Validation: agent-policy `name` and `token_name` must be non-empty, and in FIPS mode a key given by `key.path` is checked on disk for an encrypted PEM header.
- The Fleet output comparison tolerates a persisted output without `ssl` (or with `ssl: null`) instead of crashing mid-run.
- `examples/requirements.yml` lists `community.general`, matching `requirements.yml`.

### Fixed

- An empty or truncated `.ansible-fleet-server-state.json` no longer crashes `facts.yml`; the state file is only parsed when it holds one complete JSON object, and malformed content is treated as "not enrolled yet".
- Enrollment tokens no longer accumulate across runs: `_ef_enrollment_found` resets before each lookup loop, and an empty `token_name` is rejected in preflight instead of reaching the Kibana API.
- Fleet Server rolling package upgrades pass `ELASTIC_AGENT_FLAVOR` like first install does, and `repoquery` version checks emit a proper newline per version instead of one glued string.
- `Enroll | Enroll as a Fleet Server` honours `elastic_fleet_no_log`, keeping the enrollment token out of task output.
- Tag drift: `elastic_fleet_enroll` now covers the enrollment and rolling-change includes, and the README tag list includes `elastic_fleet_system`.
- Dead variable `_ef_deployment_upgrade` removed, and `ssl_certificates` concatenations tolerate the variable being `None`.
- `molecule/default/verify.yml` gained the missing checks: package version, TLS directory/key/service-token/state-file modes and ownership, firewalld `:8220`, an HTTPS probe of Fleet Server `:8220` from the Kibana host, the default output configuration, and the enrollment token.
- Molecule verify reads the enrollment-token list via `json['items']`; `json.items` resolved the dict's `items()` method and `selectattr` died on it instead of asserting.
