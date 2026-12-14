#!/usr/bin/env python3
"""Guard MariaDB against eviction on Dev (Helm#576).

On 19 November a Dev worker went NotReady, MariaDB was evicted, and UserService
could not reach its database, so nobody could sign in. MariaDB ran as a
Burstable pod with a 320Mi request, no limit and priority 0 on a node full of
BestEffort pods. The Dev overlay now gives MariaDB:

* requests equal to limits, so its QoS class is Guaranteed (evicted last under
  node pressure, lowest OOM-kill score);
* the data-store PriorityClass from Helm#683 (still asserted here);
* a PodDisruptionBudget, so a voluntary drain cannot take the only replica.

Defaults and the Production overlay stay unchanged.
"""

from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


def render(*overlays):
    command = [
        "helm", "template", "mariadb-eviction", str(ROOT),
        "--namespace", "render-test",
        "-f", str(ROOT / "values.yaml.default"),
        "-f", str(ROOT / "secrets.yaml.default"),
        "-f", str(ROOT / "tests/fixtures/values-render-domain.yaml"),
        "-f", str(ROOT / "tests/fixtures/render-required-secrets.yaml"),
        "--set-string", "global.secrets.redisdefaultPass=test-redis-password",
        "--set-string", "userService.smtpUser=smtp-validation-user",
        "--set-string", "userService.smtpPassword=smtp-validation-password",
        "--set-string", "tenantService.smtpPasswordEncryptionSecret=render-test-secret",
        "--set-string",
        "consultingTypeService.smtpPasswordEncryptionSecret="
        "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
    ]
    for overlay in overlays:
        command.extend(["-f", str(ROOT / overlay)])
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def mariadb_pod(docs):
    sts = next(d for d in docs if d.get("kind") == "StatefulSet" and d["metadata"]["name"] == "mariadb")
    return sts["spec"]["template"]["spec"]


def mariadb_container(docs):
    return next(c for c in mariadb_pod(docs)["containers"] if c["name"] == "mariadb")


def mariadb_pdbs(docs):
    return [
        d for d in docs
        if d.get("kind") == "PodDisruptionBudget"
        and d["spec"]["selector"].get("matchLabels", {}).get("app") == "mariadb"
    ]


class MariadbEvictionResilienceTest(unittest.TestCase):
    def test_dev_overlay_makes_mariadb_guaranteed(self):
        resources = mariadb_container(render("values-dev.yaml"))["resources"]
        for kind in ("cpu", "memory"):
            with self.subTest(resource=kind):
                self.assertIn(kind, resources["requests"])
                self.assertEqual(resources["requests"][kind], resources["limits"][kind])

    def test_dev_overlay_keeps_the_datastore_priority(self):
        self.assertEqual(mariadb_pod(render("values-dev.yaml"))["priorityClassName"], "oriso-datastore")

    def test_dev_overlay_protects_the_single_replica_with_a_pdb(self):
        [pdb] = mariadb_pdbs(render("values-dev.yaml"))
        self.assertEqual(pdb["metadata"]["name"], "mariadb-pdb")
        self.assertEqual(pdb["spec"]["minAvailable"], 1)

    def test_default_and_production_render_no_pdb_and_stay_burstable(self):
        # Chart defaults (Helm #701): requests below a memory limit, no CPU limit.
        for overlays in ((), ("values-prod.yaml",)):
            with self.subTest(overlays=overlays):
                docs = render(*overlays)
                self.assertEqual(mariadb_pdbs(docs), [])
                resources = mariadb_container(docs)["resources"]
                self.assertNotIn("cpu", resources["limits"])
                self.assertNotEqual(resources["requests"]["memory"], resources["limits"]["memory"])


if __name__ == "__main__":
    unittest.main()
