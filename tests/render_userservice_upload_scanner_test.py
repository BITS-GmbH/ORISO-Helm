#!/usr/bin/env python3
"""The UserService intake scanner is local to the pod and enabled on Dev only (#672)."""
from pathlib import Path
import subprocess
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1]
DEV = "values-dev.yaml"
PRE_DEV = "values-pre-dev.yaml"
PROD = "values-prod.yaml"
SCANNER = "userservice-upload-clamd"


def render(*overlays, extra=(), error=None):
    cmd = ["helm", "template", "intake-check", str(CHART)]
    for path in ("values.yaml.default", "tests/fixtures/values-render-domain.yaml",
                 "secrets.yaml.default", "tests/fixtures/render-required-secrets.yaml", *overlays):
        cmd.extend(["-f", str(CHART / path)])
    cmd.extend(["--set-string", "userService.smtpUser=smtp-canary-user",
                "--set-string", "userService.smtpPassword=smtp-canary-password", *extra])
    result = subprocess.run(cmd, text=True, capture_output=True, timeout=60)
    if error is not None:
        assert result.returncode and error in result.stderr, "missing validation: " + error
        return
    assert result.returncode == 0, result.stderr
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(result.stdout)
            if isinstance(d, dict)}


def pod(docs):
    return docs["Deployment", "userservice"]["spec"]["template"]


class UploadScannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dev = render(DEV)

    def test_is_off_elsewhere_and_can_be_removed(self):
        for overlays, extra in [((), ()), ((DEV, PRE_DEV), ()), ((PROD,), ()),
                                ((DEV,), ("--set", "userService.uploadScanner.enabled=false"))]:
            with self.subTest(overlays=overlays):
                docs = render(*overlays, extra=extra)
                self.assertNotIn(("ConfigMap", SCANNER), docs)
                template = pod(docs)
                self.assertNotIn("checksum/upload-scanner", template["metadata"]["annotations"])
                spec = template["spec"]
                self.assertNotIn("upload-clamd", str(spec))
                self.assertNotIn("CONSULTANT_PICTURE_SCANNER", str(spec))

    def test_dev_scanner_has_no_shared_port_or_secrets(self):
        spec = pod(self.dev)["spec"]
        app, scanner = spec["containers"]
        self.assertEqual(scanner["name"], "upload-clamd")
        init, = spec["initContainers"]
        self.assertEqual(init["name"], "upload-clamd-seed")
        self.assertEqual(init["image"], scanner["image"])
        self.assertRegex(scanner["image"], r"^docker\.io/clamav/clamav@sha256:[0-9a-f]{64}$")
        self.assertEqual(scanner["command"], ["/init-unprivileged"])
        self.assertNotIn(("Service", SCANNER), self.dev)
        self.assertNotIn("3310", str(self.dev["Service", "userservice"]))
        self.assertFalse(spec["automountServiceAccountToken"])
        for c in (init, scanner):
            self.assertNotIn("ports", c)
            self.assertNotIn("envFrom", c)
            self.assertNotIn("secretKeyRef", str(c))
            security = c["securityContext"]
            self.assertEqual((security["runAsUser"], security["runAsGroup"]), (100, 101))
            self.assertTrue(security["readOnlyRootFilesystem"])
            self.assertFalse(security["allowPrivilegeEscalation"])
            self.assertEqual(security["capabilities"]["drop"], ["ALL"])
            self.assertTrue(c["resources"]["limits"]["memory"])
        self.assertIn("readinessProbe", app)
        self.assertNotIn("readinessProbe", scanner)
        self.assertNotIn("startupProbe", scanner)
        self.assertEqual(scanner["livenessProbe"]["exec"]["command"], ["clamdscan", "--ping=1:1"])
        self.assertEqual(scanner["resources"]["limits"]["memory"], "3Gi")
        env = {e["name"]: e.get("value") for e in app["env"]}
        self.assertEqual(env["CONSULTANT_PICTURE_SCANNER_ENABLED"], "true")
        self.assertEqual(env["CONSULTANT_PICTURE_SCANNER_PORT"], "3310")
        self.assertEqual(env["CONSULTANT_PICTURE_SCANNER_TIMEOUT_MILLIS"], "10000")
        self.assertFalse(any("clam" in v["name"] for v in app["volumeMounts"]))

    def test_dev_storage_and_verdict_settings(self):
        template = pod(self.dev)
        self.assertRegex(template["metadata"]["annotations"]["checksum/upload-scanner"],
                         r"^[0-9a-f]{64}$")
        spec = template["spec"]
        scanner = spec["containers"][1]
        volumes = {v["name"]: v for v in spec["volumes"]}
        mounts = {m["mountPath"]: m for m in scanner["volumeMounts"]}
        scratch = volumes[mounts["/tmp"]["name"]]["emptyDir"]
        self.assertEqual(scratch, {"medium": "Memory", "sizeLimit": "256Mi"})
        self.assertEqual(mounts["/var/lib/clamav"]["name"],
                         spec["initContainers"][0]["volumeMounts"][0]["name"])
        config = mounts["/etc/clamav/clamd.conf"]
        self.assertTrue(config["readOnly"])
        self.assertEqual(config["subPath"], "clamd.conf")
        self.assertEqual(volumes[config["name"]]["configMap"]["name"], SCANNER)
        settings = self.dev["ConfigMap", SCANNER]["data"]["clamd.conf"].splitlines()
        for directive in ["TCPAddr 127.0.0.1", "TCPSocket 3310", "StreamMaxLength 5M",
                          "MaxFileSize 32M", "TemporaryDirectory /tmp", "AlertExceedsMax yes",
                          "AlertEncrypted yes", "ConcurrentDatabaseReload no"]:
            self.assertEqual([s for s in settings if s.split(" ")[0] == directive.split(" ")[0]],
                             [directive])
        media = self.dev["Deployment", "media-scanner"]["spec"]["template"]["spec"]
        self.assertEqual(next(c for c in media["containers"] if c["name"] == "clamav")
                         ["resources"]["limits"]["memory"], "3Gi")

    def test_scanner_address_must_match_the_local_userservice_client(self):
        for address in ("0.0.0.0", "127.0.0.2", "::", "localhost", "127.0.0.1\nTCPAddr 0.0.0.0", ""):
            with self.subTest(address=address):
                render(DEV, extra=("--set-string", "userService.uploadScanner.bindAddress=" + address),
                       error="userService.uploadScanner.bindAddress must match the loopback client")

    def test_invalid_activation_or_unpinned_image_stops_the_render(self):
        render(DEV, extra=("--set-string", "userService.uploadScanner.enabled=false"),
               error="userService.uploadScanner.enabled must be a boolean")
        render(DEV, extra=("--set", "mediaScanner.clamavImage=example.invalid/scanner:latest"),
               error="mediaScanner.clamavImage must be pinned")


if __name__ == "__main__":
    unittest.main()
