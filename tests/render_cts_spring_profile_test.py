#!/usr/bin/env python3
"""Helm#703: ConsultingTypeService gets an explicit Spring profile.

Without SPRING_PROFILES_ACTIVE the CTS image starts its built-in "local"
developer profile (debug=true, SQL printed to stdout outside the JSON logs).
The chart now sets it like agency/tenant/user service: "prod" by default and in
prod, "dev" on Dev, and "prod" when a values file has no key at all.
"""

from __future__ import annotations

import os
import subprocess
import sys

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIGMAP = "consultingtypeservice-configmap-env"
KEY = "SPRING_PROFILES_ACTIVE"


def render(overlay: str | None = None, extra: list[str] | None = None) -> list[dict]:
    command = [
        "helm", "template", "cts-spring-profile-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
    ]
    if overlay:
        command += ["-f", os.path.join(CHART_DIR, f"values-{overlay}.yaml")]
    command += [
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
    ]
    command += extra or []
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def profile(documents: list[dict]) -> str:
    configmap = next(
        doc for doc in documents
        if doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == CONFIGMAP
    )
    deployment = next(
        doc for doc in documents
        if doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] == "consultingtypeservice"
    )
    env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    wired = [item for item in env if item["name"] == KEY]
    assert len(wired) == 1, wired
    assert wired[0]["valueFrom"]["configMapKeyRef"] == {"name": CONFIGMAP, "key": KEY}
    return configmap["data"][KEY]


def test_default_is_prod() -> None:
    assert profile(render()) == "prod"


def test_dev_matches_the_other_services() -> None:
    assert profile(render("dev")) == "dev"


def test_prod_is_prod() -> None:
    assert profile(render("prod")) == "prod"


def test_values_without_the_key_still_get_prod() -> None:
    # Hand-kept values files that predate the key must not fall back to "local".
    documents = render(extra=["--set", "consultingTypeService.springProfilesActive=null"])
    assert profile(documents) == "prod"


def main() -> int:
    test_default_is_prod()
    test_dev_matches_the_other_services()
    test_prod_is_prod()
    test_values_without_the_key_still_get_prod()
    print("ok render_cts_spring_profile_test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
