#!/usr/bin/env python3
"""Render guard for the live-chat abuse protection (ORISO-Helm#99).

Two switches: the Synapse module that limits uploads per user (on by default) and
the ALTCHA proof of work before an anonymous live chat (off until its Secret and
the matching Frontend are in place). A half-configured bot check must not render.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import unittest

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULE_FILE = "oriso_upload_rate_limit.py"
# The image the group policy module insists on (templates/matrix/matrix-group-policy.yaml).
SYNAPSE_DIGEST = "sha256:5f868df1f5772907c6dbe973a9b69ab530a5d6bb317c011a3788f7ad78eb1292"
ALTCHA_ON = [
    "--set",
    "userService.altcha.enabled=true",
    "--set",
    "userService.altcha.existingSecret.name=live-chat-altcha",
]


def helm_template(*extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "helm",
            "template",
            "live-chat-abuse",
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
        timeout=180,
    )


def render(*extra: str) -> list[dict]:
    result = helm_template(*extra)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def find(documents: list[dict], kind: str, name: str) -> dict:
    return next(d for d in documents if d["kind"] == kind and d["metadata"]["name"] == name)


def synapse_modules(documents: list[dict]) -> list[dict]:
    config = find(documents, "ConfigMap", "matrix-homeserver-oidc")["data"]["homeserver.yaml"]
    return yaml.safe_load(config).get("modules") or []


def userservice_env(*extra: str) -> dict[str, dict]:
    deployment = find(render(*extra), "Deployment", "userservice")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return {entry["name"]: entry for entry in container["env"]}


def upload_module(files_per_minute: int) -> dict:
    return {
        "module": "oriso_upload_rate_limit.UploadRateLimit",
        "config": {"files_per_minute": files_per_minute},
    }


class UploadRateLimitTest(unittest.TestCase):
    def test_uploads_are_limited_by_default(self):
        self.assertEqual(synapse_modules(render()), [upload_module(20)])

    def test_values_without_the_block_keep_the_limit(self):
        self.assertEqual(
            synapse_modules(render("--set", "matrix.uploadRateLimit=null")), [upload_module(20)]
        )

    def test_the_number_of_files_can_be_changed(self):
        documents = render("--set", "matrix.uploadRateLimit.filesPerMinute=7")
        self.assertEqual(synapse_modules(documents), [upload_module(7)])

    def test_it_can_be_switched_off(self):
        self.assertEqual(
            synapse_modules(render("--set", "matrix.uploadRateLimit.enabled=false")), []
        )

    def test_it_stands_beside_the_group_policy_module(self):
        documents = render(
            "--set", "matrix.groupPolicy.enabled=true",
            "--set", "matrix.groupPolicy.existingSecret.name=synthetic-group-policy",
            "--set", "matrix.groupPolicy.tokenRevision=1",
            "--set", f"matrix.image=matrixdotorg/synapse@{SYNAPSE_DIGEST}",
        )
        self.assertEqual(
            [module["module"] for module in synapse_modules(documents)],
            ["oriso_group_policy.GroupPolicy", "oriso_upload_rate_limit.UploadRateLimit"],
        )

    def test_a_limit_that_is_not_a_positive_whole_number_does_not_render(self):
        for value in ("0", "-3", "2.5", "many"):
            with self.subTest(value=value):
                result = helm_template("--set", f"matrix.uploadRateLimit.filesPerMinute={value}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("matrix.uploadRateLimit.filesPerMinute", result.stderr)

    def test_synapse_can_import_the_module(self):
        documents = render()
        source = pathlib.Path(CHART_DIR, "files", "matrix", MODULE_FILE).read_text()
        config_map = find(documents, "ConfigMap", "matrix-homeserver-oidc")
        self.assertEqual(config_map["data"][MODULE_FILE].strip(), source.strip())

        pod = find(documents, "Deployment", "matrix-synapse")["spec"]["template"]["spec"]
        volume = next(v for v in pod["volumes"] if v["name"] == "upload-rate-limit-module")
        self.assertEqual(
            volume["configMap"],
            {
                "name": "matrix-homeserver-oidc",
                "items": [{"key": MODULE_FILE, "path": MODULE_FILE}],
            },
        )
        container = pod["containers"][0]
        mount = next(m for m in container["volumeMounts"] if m["name"] == volume["name"])
        python_path = next(e["value"] for e in container["env"] if e["name"] == "PYTHONPATH")
        self.assertIn(mount["mountPath"], python_path.split(":"))


class LiveChatBotCheckTest(unittest.TestCase):
    def test_it_is_off_by_default_and_asks_for_no_secret(self):
        for extra in ([], ["--set", "userService.altcha=null"]):
            with self.subTest(extra=extra):
                env = userservice_env(*extra)
                self.assertEqual(env["ALTCHA_ENABLED"]["value"], "false")
                self.assertNotIn("ALTCHA_HMAC_KEY", env)

    def test_switched_on_it_reads_the_key_from_the_named_secret(self):
        env = userservice_env(*ALTCHA_ON)
        self.assertEqual(env["ALTCHA_ENABLED"]["value"], "true")
        self.assertEqual(
            env["ALTCHA_HMAC_KEY"]["valueFrom"]["secretKeyRef"],
            {"name": "live-chat-altcha", "key": "hmac-key"},
        )
        self.assertEqual(env["ALTCHA_MAX_NUMBER"]["value"], "50000")

    def test_large_numbers_are_not_written_in_scientific_notation(self):
        env = userservice_env(*ALTCHA_ON, "--set", "userService.altcha.maxNumber=1000000")
        self.assertEqual(env["ALTCHA_MAX_NUMBER"]["value"], "1000000")

    def test_a_half_configured_check_does_not_render(self):
        cases = {
            "existingSecret.name must name": ["--set", "userService.altcha.enabled=true"],
            "is chart-owned": [
                "--set", "userService.altcha.enabled=true",
                "--set", "userService.altcha.existingSecret.name=userservice-secret",
            ],
            "enabled must be true or false": ["--set", "userService.altcha.enabled=maybe"],
            "userService.altcha.maxNumber": [
                *ALTCHA_ON, "--set", "userService.altcha.maxNumber=0",
            ],
        }
        for message, extra in cases.items():
            with self.subTest(message=message):
                result = helm_template(*extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)


if __name__ == "__main__":
    unittest.main()
