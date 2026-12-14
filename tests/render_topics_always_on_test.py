#!/usr/bin/env python3
"""Topics are always on; no hidden server switch (ORISO-Frontend#2926).

Frank decided on 11 Dec 2026 that the tenant switches "Themen nutzen" and "Themen in der
Registrierung" leave the Träger admin and the registration topic filter is always on.
The chart no longer offers a values key for it (`global.topicsEnabled` fed UserService,
`global.featureTopicsEnabled` fed AgencyService). `FEATURE_TOPICS_ENABLED` stays as a fixed
literal "true" for both services: images that still read `feature.topics.enabled` (UserService's
code default is `false`) keep topics on, a rollback to such an image cannot switch topics off,
and images without the property ignore it. Drop the literal once no environment can run an image
that reads the property. `TOPIC_ENRICHMENT_ENABLED` is no longer injected: AgencyService never read it.
Its ConfigMap key stays one release so pods of the previous ReplicaSet can still restart.
The seeded tenants carry both topic settings as `true`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "FEATURE_TOPICS_ENABLED"
OVERLAYS = ((), ("values-dev.yaml",), ("values-dev.yaml", "values-pre-dev.yaml"), ("values-prod.yaml",))


def render(*overlays: str) -> list[dict]:
    command = [
        "helm", "template", "topics-always-on-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
    ]
    for overlay in overlays:
        command += [overlay] if overlay.startswith("--") or "=" in overlay else ["-f", os.path.join(CHART_DIR, overlay)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def named(documents: list[dict], kind: str, name: str) -> dict:
    return next(
        doc for doc in documents
        if doc.get("kind") == kind and doc.get("metadata", {}).get("name") == name
    )


def container_env(documents: list[dict], service: str) -> dict[str, dict]:
    deployment = named(documents, "Deployment", service)
    return {entry["name"]: entry for entry in deployment["spec"]["template"]["spec"]["containers"][0].get("env", [])}


def test_topics_are_fixed_on_for_both_services() -> None:
    for overlays in OVERLAYS:
        documents = render(*overlays)
        for service in ("agencyservice", "userservice"):
            config = named(documents, "ConfigMap", f"{service}-configmap-env")["data"]
            assert config.get(KEY) == "true", f"{service}: {KEY} must be a fixed true ({overlays})"
            env = container_env(documents, service)
            reference = env.get(KEY, {}).get("valueFrom", {}).get("configMapKeyRef", {})
            assert reference == {"key": KEY, "name": f"{service}-configmap-env"}, (
                f"{service}: the Deployment must inject {KEY} from its ConfigMap ({overlays})"
            )
            assert "TOPIC_ENRICHMENT_ENABLED" not in env, f"{service}: Deployment still injects TOPIC_ENRICHMENT_ENABLED"
        # Transitional: the dead key stays in the ConfigMap for one release, so pods of the
        # previous ReplicaSet that still reference it can restart (no CreateContainerConfigError).
        agency_config = named(documents, "ConfigMap", "agencyservice-configmap-env")["data"]
        assert "TOPIC_ENRICHMENT_ENABLED" in agency_config, "keep TOPIC_ENRICHMENT_ENABLED one release for old pods"
        assert "TOPIC_ENRICHMENT_ENABLED" not in named(documents, "ConfigMap", "userservice-configmap-env")["data"]


def test_topics_cannot_be_switched_off_by_values() -> None:
    documents = render("values-dev.yaml", "--set-string", "global.topicsEnabled=false",
                       "--set-string", "global.featureTopicsEnabled=false")
    for service in ("agencyservice", "userservice"):
        config = named(documents, "ConfigMap", f"{service}-configmap-env")["data"]
        assert config.get(KEY) == "true", f"{service}: a values key still switches topics off"


# Seed files and the tenants that carry a settings object. Tenant 3 is seeded with NULL settings.
SEEDED_TENANTS = {
    "charts/mariadb/sql-schemas/tenantservice-schema.sql": {1, 2, 4, 20, 21, 22, 23},
    "files/tenant-bootstrap.sql": {1},
}
TENANT_ROW = re.compile(r"^\s*\((\d+),'")
SQL_STRING = re.compile(r"'((?:[^'\\]|\\.)*)'")


def seeded_tenant_settings(seed: str) -> dict[int, dict]:
    """Parse each seeded tenant row's settings JSON (the object with feature* keys)."""
    settings: dict[int, dict] = {}
    with open(os.path.join(CHART_DIR, seed), encoding="utf-8") as handle:
        for line in handle:
            row = TENANT_ROW.match(line)
            if not row:
                continue
            for literal in SQL_STRING.findall(line):
                if not literal.startswith("{"):
                    continue
                value = json.loads(re.sub(r"\\(.)", r"\1", literal))
                if isinstance(value, dict) and any(key.startswith("feature") for key in value):
                    settings[int(row.group(1))] = value
    return settings


def test_seeded_tenants_have_topics_on() -> None:
    for seed, expected_tenants in SEEDED_TENANTS.items():
        settings = seeded_tenant_settings(seed)
        assert set(settings) == expected_tenants, f"{seed}: tenants with settings {sorted(settings)}"
        for tenant_id, tenant_settings in settings.items():
            for key in ("featureTopicsEnabled", "topicsInRegistrationEnabled"):
                assert tenant_settings.get(key) is True, f"{seed}: tenant {tenant_id} {key} must be true"


def test_values_no_longer_declare_the_switch() -> None:
    for values_file in ("values.yaml.default", "values-dev.yaml", "values-pre-dev.yaml", "values-prod.yaml"):
        with open(os.path.join(CHART_DIR, values_file), encoding="utf-8") as handle:
            values = yaml.safe_load(handle) or {}
        global_values = values.get("global") or {}
        for key in ("topicsEnabled", "featureTopicsEnabled"):
            assert key not in global_values, f"{values_file} still declares global.{key}"


if __name__ == "__main__":
    test_topics_are_fixed_on_for_both_services()
    test_topics_cannot_be_switched_off_by_values()
    test_values_no_longer_declare_the_switch()
    test_seeded_tenants_have_topics_on()
    print("topics always on: ok")
