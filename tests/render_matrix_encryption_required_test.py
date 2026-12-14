#!/usr/bin/env python3
"""Render guard for Q6 (ORISO-Frontend#2337): Matrix room encryption cannot be
switched off. UserService refuses to render with matrixEncryptionEnabled other
than "true", and Synapse encrypts every new room by default."""

from __future__ import annotations

import os
import subprocess
import sys

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELM_TIMEOUT_SECONDS = 180


def helm_template(*extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "helm",
            "template",
            "matrix-encryption-required",
            CHART_DIR,
            "-f",
            os.path.join(CHART_DIR, "values.yaml.default"),
            "-f",
            os.path.join(CHART_DIR, "tests", "fixtures", "values-render-domain.yaml"),
            "-f",
            os.path.join(CHART_DIR, "secrets.yaml.default"),
            "-f",
            os.path.join(CHART_DIR, "tests", "fixtures", "render-required-secrets.yaml"),
            "--set-string",
            "global.secrets.redisdefaultPass=test-redis-password",
            *extra,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=HELM_TIMEOUT_SECONDS,
    )


def rendered(*extra: str) -> list[dict]:
    result = helm_template(*extra)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def config_map_data(documents: list[dict], name: str) -> dict:
    return next(
        document["data"]
        for document in documents
        if document.get("kind") == "ConfigMap"
        and document["metadata"]["name"] == name
    )


def homeserver(documents: list[dict]) -> dict:
    return next(
        yaml.safe_load(document["data"]["homeserver.yaml"])
        for document in documents
        if document.get("kind") == "ConfigMap"
        and "homeserver.yaml" in (document.get("data") or {})
    )


def main() -> int:
    default = rendered()
    assert config_map_data(default, "userservice-configmap-env")[
        "MATRIX_ENCRYPTION_ENABLED"
    ] == "true"
    assert homeserver(default)["encryption_enabled_by_default_for_room_type"] == "all"

    dev = rendered("-f", os.path.join(CHART_DIR, "values-dev.yaml"))
    assert config_map_data(dev, "userservice-configmap-env")[
        "MATRIX_ENCRYPTION_ENABLED"
    ] == "true"
    assert homeserver(dev)["encryption_enabled_by_default_for_room_type"] == "all"

    # A YAML boolean true is still on; a missing key falls back to on.
    assert config_map_data(
        rendered("--set", "userService.matrixEncryptionEnabled=true"),
        "userservice-configmap-env",
    )["MATRIX_ENCRYPTION_ENABLED"] == "true"
    assert config_map_data(
        rendered("--set", "userService.matrixEncryptionEnabled=null"),
        "userservice-configmap-env",
    )["MATRIX_ENCRYPTION_ENABLED"] == "true"

    for flag, value in (
        ("--set-string", "false"),
        ("--set", "false"),
        ("--set-string", ""),
        ("--set-string", "TRUE"),
    ):
        result = helm_template(flag, f"userService.matrixEncryptionEnabled={value}")
        assert result.returncode != 0, f"{flag} {value!r} rendered"
        assert "matrixEncryptionEnabled must be" in result.stderr, result.stderr

    print("PASS: Matrix room encryption cannot be switched off (Q6, ORISO-Frontend#2337)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, StopIteration, KeyError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        sys.exit(1)
