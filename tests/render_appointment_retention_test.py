#!/usr/bin/env python3
"""UserService#1880 (ADR-042 §2): the appointment retention runs as a dry run until switched off."""

from __future__ import annotations

import os
import subprocess

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def dry_run_value(*overrides: str) -> str:
    command = [
        "helm", "template", "appointment-retention-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
    ]
    for override in overrides:
        command += ["--set", override]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    deployment = next(
        doc for doc in yaml.safe_load_all(result.stdout)
        if isinstance(doc, dict) and doc.get("kind") == "Deployment"
        and "userservice" in doc.get("metadata", {}).get("name", "")
    )
    env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    return next(item["value"] for item in env if item["name"] == "APPOINTMENT_RETENTION_DRY_RUN")


def test_dry_run_by_default_and_switchable() -> None:
    assert dry_run_value() == "true"
    assert dry_run_value("userService.appointmentRetention.dryRun=false") == "false"


if __name__ == "__main__":
    test_dry_run_by_default_and_switchable()
    print("PASS: appointment retention is a dry run by default and can be switched off")
