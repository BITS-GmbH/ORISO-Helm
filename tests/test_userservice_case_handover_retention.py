"""Check the UserService case handover retention setting (UserService#1115) through Helm."""

import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
NAME = "CASE_HANDOVER_RETENTION_DAYS"


class UserServiceCaseHandoverRetentionTest(unittest.TestCase):
    def assert_retention_days(self, expected, *extra_args):
        command = ["helm", "template", "caritas", str(ROOT), "--namespace", "caritas"]
        for values in (
            "values.yaml.default",
            "secrets.yaml.default",
            "tests/fixtures/values-render-domain.yaml",
            "tests/fixtures/render-required-secrets.yaml",
            "values-dev.yaml",
        ):
            command.extend(["-f", str(ROOT / values)])
        command.extend([
            "--set-string", "global.emailLegalOrganisationName=Render Test Foundation",
            "--show-only", "templates/userservice/userservice-configmap-env.yaml",
            "--show-only", "templates/userservice/userservice-deployment.yaml",
            *extra_args,
        ])
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        documents = {
            (doc["kind"], doc["metadata"]["name"]): doc
            for doc in yaml.safe_load_all(result.stdout)
            if doc
        }
        config = documents["ConfigMap", "userservice-configmap-env"]
        containers = documents["Deployment", "userservice"]["spec"]["template"]["spec"]["containers"]
        userservice = next(item for item in containers if item["name"] == "userservice")
        self.assertEqual(config["data"].get(NAME), expected)
        self.assertEqual([env for env in userservice["env"] if env["name"] == NAME], [{
            "name": NAME,
            "valueFrom": {"configMapKeyRef": {"name": "userservice-configmap-env", "key": NAME}},
        }])

    def test_dev_ships_with_deletion_off(self):
        self.assert_retention_days("0")

    def test_an_installation_without_the_value_keeps_deletion_off(self):
        self.assert_retention_days("0", "--set", "userService.caseHandoverRetentionDays=null")
        self.assert_retention_days("0", "--set-string", "userService.caseHandoverRetentionDays=")

    def test_an_approved_period_is_passed_through(self):
        self.assert_retention_days("365", "--set", "userService.caseHandoverRetentionDays=365")

    def test_a_negative_value_stays_off_in_the_application(self):
        self.assert_retention_days("-1", "--set", "userService.caseHandoverRetentionDays=-1")


if __name__ == "__main__":
    unittest.main()
