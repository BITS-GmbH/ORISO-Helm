#!/usr/bin/env python3
"""Render contract for the MatrixRTC membership-token keepalive (Helm#716 review).

The policy gateway reads call memberships with one stored Matrix access token.
Its device is only marked as seen when the token is used, and Synapse deletes
devices unseen for `matrix.deleteStaleDevicesAfter` together with their tokens.
A daily CronJob therefore calls `/account/whoami` with the token: Synapse records
every authenticated request in `devices.last_seen`, so the device stays. A revoked
token fails the job instead of failing the next call.

Besides the rendered fields, the test runs the rendered script against a local
fake Synapse with the real `curl`, so the exit codes and the log are proven.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unittest

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELM_TIMEOUT_SECONDS = 180
NAME = "matrixrtc-membership-token-keepalive"
DIGEST_IMAGE = re.compile(r"^[a-z0-9][^@\s]*@sha256:[0-9a-f]{64}$")
CANARY_TOKEN = "syt_keepalive_canary_token_value"
REVOKED_TOKEN = "syt_keepalive_revoked_token_value"


def run_helm(*extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "helm", "template", "caritas", CHART_DIR,
            "-f", os.path.join(CHART_DIR, "values.yaml.default"),
            "-f", os.path.join(CHART_DIR, "tests", "fixtures", "values-render-domain.yaml"),
            "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
            "-f", os.path.join(CHART_DIR, "tests", "fixtures", "render-required-secrets.yaml"),
            "--set-string", "global.secrets.redisdefaultPass=test-redis-password",
            *extra,
        ],
        capture_output=True, text=True, check=False, timeout=HELM_TIMEOUT_SECONDS,
    )


def render(*extra: str) -> list[dict]:
    result = run_helm(*extra)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def keepalive(documents: list[dict]) -> dict | None:
    matches = [d for d in documents if d["kind"] == "CronJob" and d["metadata"]["name"] == NAME]
    assert len(matches) <= 1, matches
    return matches[0] if matches else None


def pod_spec(cronjob: dict) -> dict:
    return cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]


def container(cronjob: dict) -> dict:
    (only,) = pod_spec(cronjob)["containers"]
    return only


class FakeSynapse(http.server.BaseHTTPRequestHandler):
    """Answers whoami like Synapse: 200 for the canary token, 401 otherwise."""

    seen: list[tuple[str, str]] = []

    def do_GET(self):  # noqa: N802 (http.server API)
        FakeSynapse.seen.append((self.path, self.headers.get("Authorization", "")))
        if self.path == "/_matrix/client/v3/account/whoami" and \
                self.headers.get("Authorization") == f"Bearer {CANARY_TOKEN}":
            status, body = 200, {"user_id": "@matrixrtc-auth:matrix.render.oriso.internal",
                                 "device_id": "KEEPALIVEDEV", "is_guest": False}
        else:
            status, body = 401, {"errcode": "M_UNKNOWN_TOKEN", "error": "Invalid access token passed.",
                                 "soft_logout": False}
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


class MatrixRtcTokenKeepaliveRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.default = render()
        cls.cronjob = keepalive(cls.default)

    def test_default_renders_a_daily_forbid_cronjob(self):
        self.assertIsNotNone(self.cronjob, "keepalive CronJob not rendered with the default values")
        spec = self.cronjob["spec"]
        fields = spec["schedule"].split()
        self.assertEqual(len(fields), 5, spec["schedule"])
        self.assertTrue(fields[0].isdigit() and fields[1].isdigit(), f"not once a day: {spec['schedule']}")
        self.assertEqual(fields[2:], ["*", "*", "*"], f"not every day: {spec['schedule']}")
        self.assertEqual(spec["concurrencyPolicy"], "Forbid")
        self.assertLessEqual(spec["successfulJobsHistoryLimit"], 3)
        self.assertGreaterEqual(spec["failedJobsHistoryLimit"], 1)
        self.assertLessEqual(spec["failedJobsHistoryLimit"], 3)
        job = spec["jobTemplate"]["spec"]
        self.assertIn("activeDeadlineSeconds", job)
        self.assertEqual(pod_spec(self.cronjob)["restartPolicy"], "Never")

    def test_token_comes_from_the_existing_secret_only(self):
        env = {item["name"]: item for item in container(self.cronjob)["env"]}
        token = env["MATRIX_MEMBERSHIP_TOKEN"]
        self.assertNotIn("value", token)
        self.assertEqual(token["valueFrom"]["secretKeyRef"],
                         {"name": "matrixrtc-auth-secrets", "key": "matrix-membership-token"})
        self.assertEqual(env["MATRIX_BASE_URL"]["value"], "http://matrix-synapse:8008")
        # A manual token set in values must never reach the CronJob spec.
        docs = render("--set-string", f"matrixrtcAuth.membershipToken={CANARY_TOKEN}")
        self.assertNotIn(CANARY_TOKEN, yaml.safe_dump(keepalive(docs)))
        # curl gets the header on stdin, never the token in its argument list.
        self.assertNotIn("args", container(self.cronjob))
        script = container(self.cronjob)["command"][2]
        self.assertIn("--header @-", script)
        for line in script.splitlines():
            if "MATRIX_MEMBERSHIP_TOKEN" in line:
                self.assertNotIn("curl", line)

    def test_pod_is_hardened_with_resources(self):
        pod = pod_spec(self.cronjob)
        own = container(self.cronjob)
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
        context = own["securityContext"]
        self.assertIs(context["allowPrivilegeEscalation"], False)
        self.assertIs(context["readOnlyRootFilesystem"], True)
        self.assertEqual(context["capabilities"], {"drop": ["ALL"]})
        for kind in ("requests", "limits"):
            self.assertEqual(set(own["resources"][kind]), {"cpu", "memory"}, own["resources"])

    def test_image_is_the_digest_pinned_curl_utility(self):
        image = container(self.cronjob)["image"]
        self.assertRegex(image, DIGEST_IMAGE)
        healthcheck = next(c["image"] for d in self.default
                           if d["kind"] == "Deployment" and d["metadata"]["name"] == "matrixrtc-auth-policy-gateway"
                           for c in d["spec"]["template"]["spec"]["initContainers"])
        self.assertEqual(image, healthcheck)

    def test_rendered_script_keeps_the_device_and_fails_on_a_revoked_token(self):
        curl = shutil.which("curl")
        self.assertIsNotNone(curl, "curl is needed to run the rendered keepalive script")
        own = container(self.cronjob)
        self.assertEqual(own["command"][:2], ["/bin/sh", "-ec"])
        script = own["command"][2]
        self.assertIn("/_matrix/client/v3/account/whoami", script)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSynapse)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"

            def run(token: str, base_url: str = base) -> subprocess.CompletedProcess:
                env = {"PATH": os.environ["PATH"], "MATRIX_BASE_URL": base_url,
                       "MATRIX_MEMBERSHIP_TOKEN": token}
                return subprocess.run(["sh", "-ec", script], env=env, capture_output=True,
                                      text=True, timeout=120, check=False)

            ok = run(CANARY_TOKEN)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn(("/_matrix/client/v3/account/whoami", f"Bearer {CANARY_TOKEN}"), FakeSynapse.seen)
            self.assertNotIn(CANARY_TOKEN, ok.stdout + ok.stderr)

            revoked = run(REVOKED_TOKEN)
            self.assertNotEqual(revoked.returncode, 0)
            self.assertIn("M_UNKNOWN_TOKEN", revoked.stderr)
            self.assertNotIn(REVOKED_TOKEN, revoked.stdout + revoked.stderr)

            for placeholder in ("", "pending-bootstrap", "changeme"):
                self.assertNotEqual(run(placeholder).returncode, 0, placeholder)
        finally:
            server.shutdown()
            server.server_close()

        # Synapse unreachable: fail as well, never pretend the device was kept.
        down = run(CANARY_TOKEN, "http://127.0.0.1:9")
        self.assertNotEqual(down.returncode, 0)
        self.assertNotIn(CANARY_TOKEN, down.stdout + down.stderr)

    def test_no_network_policy_blocks_the_path_to_synapse(self):
        docs = render(
            "--set", "networkPolicies.namespaceIngress.enabled=true",
            "--set", "networkPolicies.mariadbIngress.enabled=true",
            "--set", "networkPolicies.mongodbIngress.enabled=true",
            "--set", "networkPolicies.rabbitmqIngress.enabled=true",
            "--set", "networkPolicies.matrixPostgresIngress.enabled=true",
            "--set", "networkPolicies.keycloakIngress.enabled=true",
        )
        labels = pod_spec_labels(keepalive(docs))
        for policy in (d for d in docs if d["kind"] == "NetworkPolicy"):
            spec = policy["spec"]
            if "Egress" in spec.get("policyTypes", []) and selects(spec["podSelector"], labels):
                self.fail(f"{policy['metadata']['name']} restricts the keepalive's egress")
        synapse_ingress = [d["spec"] for d in docs if d["kind"] == "NetworkPolicy"
                           and "Ingress" in d["spec"].get("policyTypes", [])
                           and selects(d["spec"]["podSelector"], {"app": "matrix-synapse"})]
        self.assertTrue(synapse_ingress, "expected Synapse ingress policies with the default-deny on")
        self.assertTrue(any(admits(rule, labels, 8008) for spec in synapse_ingress for rule in spec.get("ingress", [])),
                        "no Synapse ingress rule admits the keepalive on 8008")

    def test_switches(self):
        self.assertIsNone(keepalive(render("--set", "matrixrtcAuth.membershipTokenKeepalive.enabled=false")))
        # Bootstrap off later: the gateway keeps using the token already in the Secret.
        self.assertIsNotNone(keepalive(render("--set", "matrixrtcAuth.bootstrap.enabled=false")))
        # An operator-supplied token is kept alive as well.
        self.assertIsNotNone(keepalive(render(
            "--set", "matrixrtcAuth.bootstrap.enabled=false",
            "--set-string", f"matrixrtcAuth.membershipToken={CANARY_TOKEN}")))
        schedule = keepalive(render("--set-string", "matrixrtcAuth.membershipTokenKeepalive.schedule=5 2 * * *"))
        self.assertEqual(schedule["spec"]["schedule"], "5 2 * * *")
        failed = run_helm("--set-string", "matrixrtcAuth.membershipTokenKeepalive.enabled=yes")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("membershipTokenKeepalive.enabled must be a boolean", failed.stderr)
        # `membershipTokenKeepalive: false` must not silently mean "on".
        failed = run_helm("--set", "matrixrtcAuth.membershipTokenKeepalive=false")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("membershipTokenKeepalive must be a map", failed.stderr)

    def test_installation_values_without_the_block_still_keep_the_token(self):
        # Operators deploy with their own values.yaml (from an older values.yaml.default),
        # so a missing block must mean "on" with the chart defaults.
        with open(os.path.join(CHART_DIR, "values.yaml.default"), encoding="utf-8") as handle:
            values = yaml.safe_load(handle)
        values["matrixrtcAuth"].pop("membershipTokenKeepalive", None)
        path = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"keepalive-values-{os.getpid()}.yaml")
        with open(path, "w", encoding="utf-8") as handle:
            yaml.safe_dump(values, handle)
        try:
            result = subprocess.run(
                ["helm", "template", "caritas", CHART_DIR, "-f", path,
                 "-f", os.path.join(CHART_DIR, "tests", "fixtures", "values-render-domain.yaml"),
                 "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
                 "-f", os.path.join(CHART_DIR, "tests", "fixtures", "render-required-secrets.yaml"),
                 "--set-string", "global.secrets.redisdefaultPass=test-redis-password"],
                capture_output=True, text=True, check=False, timeout=HELM_TIMEOUT_SECONDS)
        finally:
            os.unlink(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        cronjob = keepalive([d for d in yaml.safe_load_all(result.stdout) if d])
        self.assertIsNotNone(cronjob)
        self.assertRegex(container(cronjob)["image"], DIGEST_IMAGE)
        self.assertIn("resources", container(cronjob))

    def test_every_environment_overlay_keeps_it_on(self):
        # Pre-Dev deploys values-dev.yaml and then values-pre-dev.yaml.
        for overlays in (("values-dev.yaml",), ("values-dev.yaml", "values-pre-dev.yaml"), ("values-prod.yaml",)):
            with self.subTest(overlays=overlays):
                args = [arg for overlay in overlays for arg in ("-f", os.path.join(CHART_DIR, overlay))]
                self.assertIsNotNone(keepalive(render(*args)), overlays)


def pod_spec_labels(cronjob: dict) -> dict:
    return cronjob["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]


def selects(selector: dict, labels: dict) -> bool:
    if not all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for expression in selector.get("matchExpressions") or []:
        value = labels.get(expression["key"])
        operator = expression["operator"]
        if operator == "In" and value not in expression["values"]:
            return False
        if operator == "NotIn" and value in expression["values"]:
            return False
        if operator == "Exists" and value is None:
            return False
        if operator == "DoesNotExist" and value is not None:
            return False
    return True


def admits(rule: dict, labels: dict, port: int) -> bool:
    ports = rule.get("ports")
    if ports and not any(p.get("port") == port for p in ports):
        return False
    peers = rule.get("from")
    if not peers:
        return True
    return any("podSelector" in peer and "namespaceSelector" not in peer and selects(peer["podSelector"], labels)
               for peer in peers)


if __name__ == "__main__":
    unittest.main()
