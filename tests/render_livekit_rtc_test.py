#!/usr/bin/env python3
"""Helm#627: opt-in ICE and pprof settings for the host-network LiveKit SFU.

Defaults keep the rendered LiveKit config unchanged. livekit.rtc.udpPort maps to
LiveKit's rtc.udp_port and also makes the default rtc.tcp_port 7881 explicit;
livekit.rtc.interfaces maps to rtc.interfaces.includes;
livekit.debugHandlerPort maps to debug_handler.port.
They are refused with matrixrtcLifecycle, which uses its own config Secret.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

import yaml

CHART_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def helm(*extra: str) -> subprocess.CompletedProcess:
    command = [
        "helm", "template", "livekit-rtc-test", CHART_DIR,
        "-f", os.path.join(CHART_DIR, "values.yaml.default"),
        "-f", os.path.join(CHART_DIR, "secrets.yaml.default"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/values-render-domain.yaml"),
        "-f", os.path.join(CHART_DIR, "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "global.secrets.redisdefaultPass=test-redis-password",
        "--set-string", "userService.smtpUser=smtp-canary-user",
        "--set-string", "userService.smtpPassword=smtp-canary-password",
        *extra,
    ]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def render(*extra: str) -> list[dict]:
    result = helm(*extra)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def livekit_config(documents: list[dict]) -> dict:
    secret = next(
        doc for doc in documents
        if doc["kind"] == "Secret" and doc["metadata"].get("labels", {}).get("app.kubernetes.io/name") == "livekit"
    )
    return yaml.safe_load(secret["stringData"]["config.yaml"])


def livekit_image(documents: list[dict]) -> str:
    deployment = next(d for d in documents if d["kind"] == "Deployment" and d["metadata"]["name"] == "livekit")
    return deployment["spec"]["template"]["spec"]["containers"][0]["image"]


ALL_SET = (
    "--set", "livekit.rtc.udpPort=7882",
    "--set", "livekit.rtc.interfaces={eth0}",
    "--set", "livekit.debugHandlerPort=6060",
)


class LivekitRtcRenderTest(unittest.TestCase):
    def test_defaults_keep_the_config_unchanged(self):
        config = livekit_config(render())
        self.assertEqual(config["rtc"], {"use_external_ip": True})
        self.assertNotIn("debug_handler", config)

    def test_options_render_livekit_keys(self):
        config = livekit_config(render(*ALL_SET))
        self.assertEqual(config["rtc"], {
            "use_external_ip": True,
            "udp_port": 7882,
            "tcp_port": 7881,
            "interfaces": {"includes": ["eth0"]},
        })
        self.assertEqual(config["debug_handler"], {"port": 6060})

    def test_each_option_renders_alone(self):
        self.assertEqual(livekit_config(render("--set", "livekit.rtc.udpPort=7882"))["rtc"],
                         {"use_external_ip": True, "udp_port": 7882, "tcp_port": 7881})
        self.assertEqual(livekit_config(render("--set", "livekit.rtc.interfaces={eth0,enp7s0}"))["rtc"],
                         {"use_external_ip": True, "interfaces": {"includes": ["eth0", "enp7s0"]}})
        config = livekit_config(render("--set", "livekit.debugHandlerPort=6060"))
        self.assertEqual(config["rtc"], {"use_external_ip": True})
        self.assertEqual(config["debug_handler"], {"port": 6060})

    def test_invalid_values_fail(self):
        cases = {
            ("--set", "livekit.rtc.udpPort=abc"): "livekit.rtc.udpPort must be an integer",
            ("--set", "livekit.rtc.udpPort=70000"): "between 0 and 65535",
            ("--set", "livekit.debugHandlerPort=-1"): "livekit.debugHandlerPort must be an integer",
            ("--set", "livekit.debugHandlerPort=7880"): "must not reuse the LiveKit API",
            ("--set", "livekit.debugHandlerPort=7881"): "must not reuse the LiveKit API",
            ("--set", "livekit.rtc.interfaces={eth0;x}"): "is not a valid interface name",
            ("--set-string", "livekit.rtc.interfaces=eth0"): "must be a list of interface names",
            ("--set", "livekit.turn.enabled=true", "--set", "livekit.turn.domain=turn.example.org",
             "--set", "livekit.turn.tlsPort=0", "--set", "livekit.turn.udpPort=7882",
             "--set", "livekit.rtc.udpPort=7882"): "must differ from livekit.turn.udpPort",
        }
        for args, message in cases.items():
            with self.subTest(args=args):
                result = helm(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_refused_with_media_lifecycle(self):
        lifecycle = (
            "--set", "matrixrtcLifecycle.enabled=true",
            "--set", "matrixrtcLifecycle.existingSecret.name=test-media-lifecycle",
            "--set", "matrixrtcLifecycle.livekit.existingConfigSecret.name=test-livekit-lifecycle",
            "--set", "matrixrtcLifecycle.livekit.nodeIp=203.0.113.10",
            "--set", "matrixrtcLifecycle.livekit.nodeHostname=sfu-node-1",
            "--set", "matrixrtcLifecycle.tokenRevision=initial",
        )
        for option in (ALL_SET[0:2], ALL_SET[2:4], ALL_SET[4:6]):
            with self.subTest(option=option):
                result = helm(*lifecycle, *option)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("apply only without matrixrtcLifecycle", result.stderr)
        self.assertEqual(helm(*lifecycle).returncode, 0, "lifecycle alone must still render")

    def test_dev_overlay_enables_the_settings(self):
        config = livekit_config(render("-f", os.path.join(CHART_DIR, "values-dev.yaml")))
        self.assertEqual(config["rtc"], {
            "use_external_ip": True,
            "udp_port": 7882,
            "tcp_port": 7881,
            "interfaces": {"includes": ["eth0"]},
        })
        self.assertEqual(config["debug_handler"], {"port": 6060})

    def test_default_image_is_1_13_11_pinned_by_digest(self):
        # Helm#289 supersedes Helm#300's tag-only pin: keep the readable release tag
        # and add the OCI index digest the registry returned for v1.13.11.
        expected = "docker.io/livekit/livekit-server:v1.13.11@sha256:25cd902de7cacbd5f1f779f6a6ac1eae20ba8f56b0935934ce6b0ab80d1e3d20"
        self.assertEqual(livekit_image(render()), expected)
        for overlay in ("values-dev.yaml", "values-pre-dev.yaml", "values-prod.yaml"):
            with self.subTest(overlay=overlay):
                self.assertEqual(livekit_image(render("-f", os.path.join(CHART_DIR, overlay))), expected)

    def test_overlays_pin_the_image_over_an_operator_values_yaml(self):
        # Deploys that use an overlay load the operator's own, git-ignored
        # values.yaml (a copy of values.yaml.default made before Helm#289, so
        # tag-only) and then the overlay, which must carry the pin. Live Dev's
        # `helm deploy.txt` loads no overlay; its values.yaml must be updated by
        # hand (runbooks/account-inactivity-media-lifecycle.md).
        stale = "docker.io/livekit/livekit-server:v1.13.11"
        expected = "docker.io/livekit/livekit-server:v1.13.11@sha256:25cd902de7cacbd5f1f779f6a6ac1eae20ba8f56b0935934ce6b0ab80d1e3d20"
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as operator_values:
            yaml.safe_dump({"livekit": {"image": stale}}, operator_values)
        self.addCleanup(os.unlink, operator_values.name)
        for overlay in ("values-dev.yaml", "values-pre-dev.yaml", "values-prod.yaml"):
            with self.subTest(overlay=overlay):
                documents = render(
                    "-f", operator_values.name,
                    "-f", os.path.join(CHART_DIR, overlay),
                )
                self.assertEqual(livekit_image(documents), expected)

    def test_image_without_digest_is_refused(self):
        for image in ("docker.io/livekit/livekit-server:v1.13.11",
                      "docker.io/livekit/livekit-server:v1.13.11@sha256:abc",
                      "docker.io/livekit/livekit-server@sha256:" + "A" * 64,
                      "docker.io/livekit/livekit-server:@sha256:" + "0" * 64,
                      ":@sha256:" + "0" * 64):
            with self.subTest(image=image):
                result = helm("--set-string", f"livekit.image={image}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("livekit.image must be pinned by digest", result.stderr)
        digest_only = "docker.io/livekit/livekit-server@sha256:" + "0" * 64
        self.assertEqual(livekit_image(render("--set-string", f"livekit.image={digest_only}")), digest_only)


if __name__ == "__main__":
    unittest.main()
