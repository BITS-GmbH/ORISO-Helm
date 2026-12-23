#!/usr/bin/env python3
"""The two opt-ins can move independently, including while rolling back."""

import unittest
from pathlib import Path

from render_task_identity_activation_test import env_by_name, render

ROOT = Path(__file__).resolve().parents[1]
MODE = "frontend.appSession.mode"
STORE = "frontend.appSession.existingSecret"
IDENTITY = "agencyService.matrixIdentityOnly"
ENV = "SERVICE_ENCRYPTION_AGENCY_MATRIX_IDENTITY_ONLY"
ORIGIN = "https://public-entry.oriso.internal"
OPTIONS = ("--set-string", "global.keycloak.realm=synthetic")
FILES = tuple(
    arg for path in (
        "frontend/frontend-deployment",
        "frontend/frontend-configmap",
        "agencyservice/agencyservice-deployment",
        "userservice/userservice-deployment",
    ) for arg in ("--show-only", f"templates/{path}.yaml")
)


class RuntimeSettingsTest(unittest.TestCase):
    def generate(self, *args):
        result, docs = render(*FILES, *OPTIONS, *args, task_identity=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        pod = docs["Deployment", "frontend"]["spec"]["template"]["spec"]
        container = next(c for c in pod["containers"] if c["name"] == "frontend")
        app = {item["name"]: item for item in container.get("env", [])}
        agency = env_by_name(docs["Deployment", "agencyservice"])
        user = env_by_name(docs["Deployment", "userservice"])
        cfg = docs["ConfigMap", "frontend-configmap"]["data"]
        # The entrypoint publishes the mode only. No raw store URL in the chart.
        self.assertFalse(any(k.startswith("APP_SESSION_") for k in cfg))
        for service in (agency, user):
            self.assertFalse(any(k.startswith("APP_SESSION_") for k in service))
        self.assertNotIn(ENV, user)
        self.assertNotIn(ENV, app)
        self.assertEqual(agency["SERVICE_ENCRYPTION_APPKEY"]["valueFrom"]["secretKeyRef"], {
            "key": "SERVICE_ENCRYPTION_APPKEY", "name": "agencyservice-secret",
        })
        return {k: v for k, v in app.items() if k.startswith("APP_SESSION_")}, agency

    def test_existing_releases_unchanged(self):
        for overlays in ((), ("dev",), ("dev", "pre-dev"), ("prod",)):
            with self.subTest(overlays=overlays):
                app, agency = self.generate(*(
                    arg for name in overlays for arg in ("-f", str(ROOT / f"values-{name}.yaml"))
                ))
                self.assertEqual(app, {})
                self.assertNotIn(ENV, agency)

    def test_lifecycle_and_dedicated_reference(self):
        for mode in ("active", "drain"):
            app, agency = self.generate("--set-string", f"{MODE}={mode},{STORE}=app-sessions-2")
            self.assertNotIn(ENV, agency)
            self.assertEqual(len(app), 4)
            self.assertEqual(app["APP_SESSION_MODE"]["value"], mode)
            self.assertEqual(app["APP_SESSION_ORIGIN"]["value"], ORIGIN)
            self.assertEqual(app["APP_SESSION_ISSUER"]["value"], ORIGIN + "/auth/realms/synthetic")
            self.assertEqual(app["APP_SESSION_REDIS_URL"], {
                "name": "APP_SESSION_REDIS_URL",
                "valueFrom": {"secretKeyRef": {"name": "app-sessions-2", "key": "url"}},
            })
        app, _ = self.generate("--set-string", f"{MODE}=off,{STORE}=app-sessions-2")
        self.assertEqual(app, {})

    def test_identity_only_needs_no_app_change_and_keeps_encryption_key(self):
        for mode in ("off", "active"):
            app, agency = self.generate("--set", f"{IDENTITY}=true", "--set-string",
                                        f"{MODE}={mode},{STORE}=app-sessions-2")
            self.assertEqual(bool(app), mode == "active")
            self.assertEqual(agency[ENV], {"name": ENV, "value": "true"})

    def test_invalid_activation_rejected_without_printing_input(self):
        valid = f"{MODE}=active,{STORE}=app-sessions-2"
        for field, option, value in (
            (MODE, "--set", MODE + "=true"),
            (MODE, "--set-string", MODE + "=enable"),
            (STORE, "--set-string", MODE + "=active"),
            (STORE, "--set-string", MODE + "=drain"),
            (STORE, "--set-string", MODE + "=active," + STORE + "=invalid/sensitive"),
            ("appSession", "--set-string", "frontend.appSession.url=sensitive"),
            ("realm", "--set-string", valid + ",global.keycloak.realm=invalid/sensitive"),
            ("realm", "--set-string", valid + ",global.keycloak.realm=.."),
            ("enableTls", "--set", valid + ",global.enableTls=false"),
            (IDENTITY, "--set-string", IDENTITY + "=true"),
            (IDENTITY, "--set", IDENTITY + "=1"),
        ):
            with self.subTest(field=field, option=option):
                result, _ = render(*FILES, *OPTIONS, option, value, task_identity=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(field, result.stderr)
                self.assertNotIn("sensitive", result.stderr)


if __name__ == "__main__":
    unittest.main()
