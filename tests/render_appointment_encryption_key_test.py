#!/usr/bin/env python3
"""UserService#1880 (ADR-042 §4): the appointment master key comes only from an existing Secret.

Invariants:
    1. Off by default: APPOINTMENT_ENCRYPTION_ENABLED is "false" and no master key env is rendered.
    2. On without a Secret name: rendering FAILS, so no pod starts without its key.
    3. On with a Secret name: the key and its id come by secretKeyRef from that Secret, never as a
       literal value, and the chart's own userservice-secret does not carry a master key.

Usage:  python3 tests/render_appointment_encryption_key_test.py   (requires helm + pyyaml)
"""

from __future__ import annotations

import os
import subprocess

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def render(*overrides: str) -> subprocess.CompletedProcess:
    command = [
        "helm", "template", "appointment-encryption-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
    ]
    for override in overrides:
        command += ["--set-string", override]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def documents(result: subprocess.CompletedProcess) -> list[dict]:
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def userservice_env(docs: list[dict]) -> dict:
    deployment = next(
        doc for doc in docs
        if doc.get("kind") == "Deployment"
        and "userservice" in doc.get("metadata", {}).get("name", "")
    )
    return {item["name"]: item for item in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_off_by_default() -> None:
    env = userservice_env(documents(render()))
    assert env["APPOINTMENT_ENCRYPTION_ENABLED"]["value"] == "false"
    assert "APPOINTMENT_ENCRYPTION_MASTER_KEY" not in env


def test_on_without_secret_fails() -> None:
    result = render("userService.appointmentEncryption.enabled=true")
    assert result.returncode != 0
    assert "existingSecret.name" in result.stderr


def test_on_reads_the_key_from_the_existing_secret_only() -> None:
    docs = documents(
        render(
            "userService.appointmentEncryption.enabled=true",
            "userService.appointmentEncryption.existingSecret.name=userservice-appointment-key",
            "userService.personalReminders.opaqueClaims=true",
            "userService.personalReminders.existingSecret.name=reminder-key",
        )
    )
    env = userservice_env(docs)
    assert env["APPOINTMENT_ENCRYPTION_ENABLED"]["value"] == "true"
    for name, key in (
        ("APPOINTMENT_ENCRYPTION_MASTER_KEY", "master-key"),
        ("APPOINTMENT_ENCRYPTION_MASTER_KEY_ID", "master-key-id"),
    ):
        assert "value" not in env[name]
        assert env[name]["valueFrom"]["secretKeyRef"] == {
            "name": "userservice-appointment-key",
            "key": key,
        }
    assert env["APPOINTMENT_ENCRYPTION_ROTATION_PERIOD"]["value"] == "P365D"
    chart_secret = next(
        doc for doc in docs
        if doc.get("kind") == "Secret" and doc.get("metadata", {}).get("name") == "userservice-secret"
    )
    assert not any("APPOINTMENT" in key for key in chart_secret.get("data", {}))


def test_the_previous_master_key_is_an_optional_ref_into_the_same_secret() -> None:
    # A master key change: the old key stays readable until UserService has re-wrapped.
    env = userservice_env(
        documents(
            render(
                "userService.appointmentEncryption.enabled=true",
                "userService.appointmentEncryption.existingSecret.name=userservice-appointment-key",
                "userService.personalReminders.opaqueClaims=true",
                "userService.personalReminders.existingSecret.name=reminder-key",
            )
        )
    )
    for name, key in (
        ("APPOINTMENT_ENCRYPTION_PREVIOUS_MASTER_KEY", "previous-master-key"),
        ("APPOINTMENT_ENCRYPTION_PREVIOUS_MASTER_KEY_ID", "previous-master-key-id"),
    ):
        assert "value" not in env[name]
        assert env[name]["valueFrom"]["secretKeyRef"] == {
            "name": "userservice-appointment-key",
            "key": key,
            "optional": True,
        }


def test_a_string_false_keeps_it_off() -> None:
    # --set-string and quoted overlays give "false"; it must not count as on.
    env = userservice_env(documents(render("userService.appointmentEncryption.enabled=false")))
    assert env["APPOINTMENT_ENCRYPTION_ENABLED"]["value"] == "false"
    assert "APPOINTMENT_ENCRYPTION_MASTER_KEY" not in env


def test_on_without_an_existing_secret_map_fails_with_the_clear_message() -> None:
    result = subprocess.run(
        [
            "helm", "template", "appointment-encryption-test", CHART_DIR,
            "-f", os.path.join(CHART_DIR, "values.yaml.default"),
            "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
            "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
            "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
            "--set-string", "userService.smtpUser=smtp-canary-user",
            "--set-string", "userService.smtpPassword=smtp-canary-password",
            "--set-json", 'userService.appointmentEncryption={"enabled":true}',
        ],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert "existingSecret.name" in result.stderr
    assert "nil pointer" not in result.stderr


def test_the_chart_owned_secret_is_refused() -> None:
    # keycloak-secret-env: charts/keycloak/templates/keycloak-secret.yaml.
    for name in ("userservice-secret", "keycloak-backend-client-secrets", "keycloak-secret-env"):
        result = render(
            "userService.appointmentEncryption.enabled=true",
            f"userService.appointmentEncryption.existingSecret.name={name}",
        )
        assert result.returncode != 0, name
        assert "chart-owned" in result.stderr, name


if __name__ == "__main__":
    test_off_by_default()
    test_on_without_secret_fails()
    test_on_reads_the_key_from_the_existing_secret_only()
    test_the_previous_master_key_is_an_optional_ref_into_the_same_secret()
    test_a_string_false_keeps_it_off()
    test_on_without_an_existing_secret_map_fails_with_the_clear_message()
    test_the_chart_owned_secret_is_refused()
    print("PASS: appointment master key only from an existing Secret, off by default")
