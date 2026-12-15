#!/usr/bin/env python3
"""UserService JVM memory on Dev and Pre-Dev: heap capped below the ergonomic default (#724).

The image starts the JVM with -XX:MaxRAMPercentage=75. At a 2 Gi limit that gives a
1.5 GB max heap and G1, which keeps ~400 MB of empty young generation resident while the
live set stays at 155-203 MB. -Xmx in JAVA_TOOL_OPTIONS takes precedence over
MaxRAMPercentage, so Dev caps the heap and lowers the request and limit to match.
Below a 1792 MiB limit the JVM would silently switch to SerialGC anyway, so Dev
names the collector explicitly; the other Java services already run SerialGC.
Pre-Dev is rendered on top of values-dev.yaml, as it is deployed, and inherits
the setting; Prod keeps its own values.
"""

from __future__ import annotations

import os
import subprocess

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def userservice(*overlays: str) -> dict:
    command = [
        "helm", "template", "userservice-jvm-memory-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
    ]
    for overlay in overlays:
        command += ["-f", os.path.join(CHART_DIR, overlay)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    deployment = next(
        doc for doc in yaml.safe_load_all(result.stdout)
        if isinstance(doc, dict)
        and doc.get("kind") == "Deployment"
        and doc.get("metadata", {}).get("name") == "userservice"
    )
    return deployment["spec"]["template"]["spec"]["containers"][0]


def env_of(container: dict) -> dict:
    return {item["name"]: item.get("value") for item in container.get("env", [])}


def test_default_render_sets_no_jvm_overrides() -> None:
    env = env_of(userservice())
    assert "JAVA_TOOL_OPTIONS" not in env
    assert "MALLOC_ARENA_MAX" not in env


DEV_STACKS = {
    "Dev": ("values-dev.yaml",),
    "Pre-Dev": ("values-dev.yaml", "values-pre-dev.yaml"),
}


def test_dev_and_pre_dev_cap_heap_and_right_size_memory() -> None:
    for name, stack in DEV_STACKS.items():
        container = userservice(*stack)
        env = env_of(container)
        assert env["JAVA_TOOL_OPTIONS"] == "-Xmx640m -XX:+UseSerialGC", name
        assert env["MALLOC_ARENA_MAX"] == "2", name
        resources = container["resources"]
        assert resources["requests"]["memory"] == "896Mi", name
        assert resources["limits"]["memory"] == "1280Mi", name


def test_prod_keeps_its_memory_settings() -> None:
    container = userservice("values-prod.yaml")
    env = env_of(container)
    assert "JAVA_TOOL_OPTIONS" not in env
    assert "MALLOC_ARENA_MAX" not in env
    assert container.get("resources") == userservice().get("resources")


if __name__ == "__main__":
    test_default_render_sets_no_jvm_overrides()
    test_dev_and_pre_dev_cap_heap_and_right_size_memory()
    test_prod_keeps_its_memory_settings()
    print("PASS: UserService JVM heap is capped on Dev and Pre-Dev, Prod unchanged")
