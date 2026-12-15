#!/usr/bin/env python3
"""Reisen (journeys, ADR-036 part E) switches are declared in the chart (ORISO-Admin#1737).

Two runtime switches turn Reisen on:
- Admin `VITE_JOURNEYS_ENABLED`: the Reisen editor on the Funktionszugriff tiles.
- UserService `ERSTANTWORT_JOURNEYFIRSTREPLY_ENABLED`: the first reply from the journey.

Both were set by hand on Dev and were lost when the chart re-rendered the Admin
(Reisen visible on Dev on 2026-11-24, gone by 2026-12-07). Declaring them here keeps
Dev on across deploys. On by default; Pre-Dev and Prod explicitly opt out. Pre-Dev is rendered on top
of values-dev.yaml, as it is deployed, and keeps both off until Frank decides.
"""

from __future__ import annotations

import os
import subprocess

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ADMIN_KEY = "VITE_JOURNEYS_ENABLED"
USERSERVICE_KEY = "ERSTANTWORT_JOURNEYFIRSTREPLY_ENABLED"


def render(*overlays: str, extra: tuple[str, ...] = ()) -> list[dict]:
    command = [
        "helm", "template", "journeys-switches-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
    ]
    for overlay in overlays:
        command += ["-f", os.path.join(CHART_DIR, overlay)]
    command += list(extra)
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def named(documents: list[dict], kind: str, name: str) -> dict:
    return next(
        doc for doc in documents
        if doc.get("kind") == kind and doc.get("metadata", {}).get("name") == name
    )


def switches(*overlays: str) -> tuple[str, str]:
    documents = render(*overlays)
    admin = named(documents, "ConfigMap", "admin-configmap")["data"][ADMIN_KEY]
    userservice = named(documents, "ConfigMap", "userservice-configmap-env")["data"][USERSERVICE_KEY]
    return admin, userservice


def test_switches_are_on_by_default() -> None:
    assert switches() == ("true", "true")


def test_switches_are_on_for_dev() -> None:
    assert switches("values-dev.yaml") == ("true", "true")


def test_pre_dev_keeps_switches_off_despite_dev_overlay() -> None:
    assert switches("values-dev.yaml", "values-pre-dev.yaml") == ("false", "false")


def test_prod_keeps_switches_off() -> None:
    assert switches("values-prod.yaml") == ("false", "false")


def test_userservice_reads_the_switch_from_its_configmap() -> None:
    documents = render("values-dev.yaml")
    deployment = named(documents, "Deployment", "userservice")
    env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    switch = next(item for item in env if item["name"] == USERSERVICE_KEY)
    assert switch["valueFrom"]["configMapKeyRef"] == {
        "name": "userservice-configmap-env",
        "key": USERSERVICE_KEY,
    }


def test_admin_rolls_when_the_switch_changes() -> None:
    def checksum(enabled: str) -> str:
        documents = render(extra=("--set-string", f"admin.journeysEnabled={enabled}"))
        deployment = named(documents, "Deployment", "admin")
        return deployment["spec"]["template"]["metadata"]["annotations"]["checksum/config"]

    assert checksum("false") != checksum("true")


if __name__ == "__main__":
    test_switches_are_on_by_default()
    test_switches_are_on_for_dev()
    test_pre_dev_keeps_switches_off_despite_dev_overlay()
    test_prod_keeps_switches_off()
    test_userservice_reads_the_switch_from_its_configmap()
    test_admin_rolls_when_the_switch_changes()
    print("PASS: Reisen switches default on; Pre-Dev and Prod explicitly opt out")
