#!/usr/bin/env python3
"""Chart resource defaults (Helm #701), replacing the opt-in contract of #583.

Every container renders requests and a memory limit without any values entry;
overrides deep-merge into the defaults, `{}` keeps them, and the documented
CPU-limit exceptions hold. Database claim requests and the MongoDB init
container's other fields stay as they were."""

import base64
import json
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
# The defaults are plain YAML inside the oriso.resourceDefaults define.
_HELPERS = (ROOT / "templates/_helpers.tpl").read_text(encoding="utf-8")
DEFAULTS = yaml.safe_load(_HELPERS.split('{{- define "oriso.resourceDefaults" }}', 1)[1].split("{{- end }}", 1)[0])
BASE = [
    "-f", str(ROOT / "values.yaml.default"),
    "-f", str(ROOT / "secrets.yaml.default"),
    "-f", str(ROOT / "tests/fixtures/values-render-domain.yaml"),
    "-f", str(ROOT / "tests/fixtures/render-required-secrets.yaml"),
    "--set-string", "global.secrets.redisdefaultPass=test-redis-password",
    "--set-string", "userService.smtpUser=smtp-validation-user",
    "--set-string", "userService.smtpPassword=smtp-validation-password",
]
DEV = ["-f", str(ROOT / "values-dev.yaml")]
# Optional workloads that neither the default nor the Dev render enables.
OPTIONAL = DEV + [
    "-f", str(ROOT / "values-dev-clickhouse-signal-backup.yaml"),
    "--set", "ipAnonymizer.enabled=true",
    "--set-string", "ipAnonymizer.sessionKey=" + base64.b64encode(b"k" * 32).decode(),
]
# (workload, container) with no CPU limit on purpose; see README "Container resources".
NO_CPU_LIMIT = {("userservice", "userservice"), ("agencyservice", "agencyservice"),
                ("consultingtypeservice", "consultingtypeservice"), ("tenantservice", "tenantservice"),
                ("keycloak", "keycloak"), ("mariadb", "mariadb"),
                ("mongodb", "mongodb"), ("matrix-postgres", "postgres"), ("matrix-synapse", "synapse"),
                ("livekit", "livekit"), ("workload-resources-clickhouse", "clickhouse"),
                ("workload-resources-zookeeper", "zookeeper")}


def render(*extra):
    result = subprocess.run(["helm", "template", "workload-resources", str(ROOT), *BASE, *extra],
                            text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def pod_spec(doc):
    spec = doc.get("spec") or {}
    kind = doc.get("kind")
    if kind in {"Deployment", "StatefulSet", "DaemonSet", "Job"}:
        return spec["template"]["spec"]
    if kind == "CronJob":
        return spec["jobTemplate"]["spec"]["template"]["spec"]
    if kind == "ClickHouseInstallation":
        return spec["templates"]["podTemplates"][0]["spec"]
    return None


def containers(docs):
    """(workload, container name, resources) for every init and main container."""
    for doc in docs:
        spec = pod_spec(doc)
        if spec:
            for item in (spec.get("initContainers") or []) + spec["containers"]:
                yield doc["metadata"]["name"], item["name"], item.get("resources")


def resources_of(docs, workload, name=None):
    # SigNoz objects carry the release name ("workload-resources-..."), Dev calls it caritas.
    workload = workload.replace("caritas-", "workload-resources-", 1)
    found = [r for w, c, r in containers(docs) if w == workload and c == (name or workload)]
    # A Job and a CronJob may share a name (keycloak-reconcile-smtp); they must agree.
    if not found or any(r != found[0] for r in found):
        raise AssertionError(f"{workload}/{name}: {found}")
    return found[0]


class WorkloadResourceDefaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.default = render()
        cls.dev = render(*DEV)
        cls.optional = render(*OPTIONAL)

    def test_every_container_declares_requests_and_a_memory_limit(self):
        for label, docs in (("default", self.default), ("dev", self.dev), ("optional", self.optional)):
            seen = 0
            for workload, name, resources in containers(docs):
                seen += 1
                with self.subTest(render=label, container=f"{workload}/{name}"):
                    self.assertTrue(resources, "no resources")
                    self.assertIn("cpu", resources.get("requests", {}))
                    self.assertIn("memory", resources.get("requests", {}))
                    self.assertIn("memory", resources.get("limits", {}))
            self.assertGreater(seen, 30, label)
        self.assertIn("ip-anonymizer", {w for w, _, _ in containers(self.optional)})

    def test_defaults_render_from_the_defaults_file(self):
        for workload, name, key in (("userservice", None, "userservice"), ("tenantservice", None, "tenantservice"),
                                    ("admin", None, "admin"), ("matrix-postgres", "postgres", "matrixPostgres"),
                                    ("matrix-synapse", "synapse", "synapse"), ("frontend", None, "frontend")):
            with self.subTest(workload=workload):
                self.assertEqual(resources_of(self.default, workload, name), DEFAULTS[key])

    def test_documented_workloads_have_no_cpu_limit(self):
        checked = set()
        for workload, name, resources in containers(self.optional):
            if (workload, name) in NO_CPU_LIMIT:
                checked.add((workload, name))
                with self.subTest(container=f"{workload}/{name}"):
                    # MariaDB on Dev is Guaranteed on purpose (#691).
                    if name != "mariadb":
                        self.assertNotIn("cpu", resources.get("limits", {}))
        self.assertEqual(checked, NO_CPU_LIMIT)
        # AddonService needs a signing key to render; render_addonservice_test renders it.
        self.assertNotIn("cpu", DEFAULTS["addonservice"]["limits"])

    def test_empty_override_keeps_the_defaults(self):
        docs = render("--set-json", "userService.resources={}", "--set-json", "online-counseling-mongodb.resources={}",
                      "--set-json", "signoz.otelCollector.resources={}")
        self.assertEqual(resources_of(docs, "userservice"), resources_of(self.default, "userservice"))
        self.assertEqual(resources_of(docs, "mongodb"), resources_of(self.default, "mongodb"))

    def test_partial_overrides_keep_the_other_defaults(self):
        docs = render(*DEV,
                      "--set-string", "userService.resources.limits.memory=3Gi",
                      "--set-string", "online-counseling-mongodb.resources.requests.cpu=400m",
                      "--set-string", "signoz.otelCollector.resources.limits.memory=2Gi",
                      "--set-string", "jobResources.pythonScript.limits.memory=256Mi")
        user = resources_of(docs, "userservice")
        self.assertEqual(user["limits"], {"memory": "3Gi"})
        # Dev sets only the memory request (#724); the CPU request still comes from the default.
        self.assertEqual(user["requests"], {"cpu": DEFAULTS["userservice"]["requests"]["cpu"],
                                            "memory": resources_of(self.dev, "userservice")["requests"]["memory"]})
        mongo = resources_of(docs, "mongodb")
        self.assertEqual(mongo["requests"]["cpu"], "400m")
        self.assertEqual(mongo["requests"]["memory"], resources_of(self.dev, "mongodb")["requests"]["memory"])
        self.assertEqual(mongo["limits"], resources_of(self.dev, "mongodb")["limits"])
        collector = resources_of(docs, "caritas-signoz-otel-collector", "collector")
        self.assertEqual(collector["limits"]["memory"], "2Gi")
        self.assertEqual(collector["requests"], resources_of(self.dev, "caritas-signoz-otel-collector", "collector")["requests"])
        smtp = resources_of(docs, "keycloak-reconcile-smtp", "reconcile-smtp")
        self.assertEqual(smtp["limits"], {"cpu": "500m", "memory": "256Mi"})
        self.assertEqual(smtp["requests"], DEFAULTS["pythonScript"]["requests"])

    def test_resources_stay_on_the_selected_containers(self):
        expected = {
            "userservice": ("userService.resources", {"requests": {"cpu": "200m", "memory": "512Mi"},
                                                      "limits": {"memory": "1Gi"}}),
            "mariadb": ("online-counseling-mariadb.resources", {"requests": {"cpu": "300m", "memory": "768Mi"},
                                                               "limits": {"cpu": "1", "memory": "2Gi"}}),
            "mongodb": ("online-counseling-mongodb.resources", {"requests": {"cpu": "400m", "memory": "1Gi"},
                                                               "limits": {"cpu": "2", "memory": "3Gi"}}),
        }
        args = []
        for key, value in expected.values():
            args += ["--set-json", f"{key}={json.dumps(value)}"]
        adjusted = render(*args)
        for name, (_, value) in expected.items():
            with self.subTest(workload=name):
                self.assertEqual(resources_of(adjusted, name), value)

        def statefulset(docs, name):
            return next(d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"] == name)
        for name in ("mariadb", "mongodb"):
            self.assertEqual(statefulset(adjusted, name)["spec"]["volumeClaimTemplates"],
                             statefulset(self.default, name)["spec"]["volumeClaimTemplates"])
        self.assertEqual(statefulset(adjusted, "mongodb")["spec"]["template"]["spec"]["initContainers"],
                         statefulset(self.default, "mongodb")["spec"]["template"]["spec"]["initContainers"])


if __name__ == "__main__":
    unittest.main()
