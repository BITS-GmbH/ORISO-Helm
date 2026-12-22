"""The required dev check must run every automated observability test (Helm#150).

GitHub requires a check by its job name. A renamed job, a path filter or a test
in a second workflow would leave observability changes unchecked while the
branch rule still looks complete.
"""

from __future__ import annotations

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "validate-helm-chart.yml"
# Context in the dev ruleset "dev merge queue and required checks".
REQUIRED_CHECK = "Render, unit, and guardrail tests"
# Needs a release archive and a render as arguments; see its docstring.
MANUAL = {"signoz_collector_privacy_rehearsal.py"}


class ObservabilityRequiredGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.job, = [job for job in self.workflow["jobs"].values() if job.get("name") == REQUIRED_CHECK]

    def test_the_required_check_runs_for_every_pull_request_and_merge(self) -> None:
        triggers = self.workflow[True]  # YAML 1.1 reads the key `on` as true.
        self.assertFalse(triggers["pull_request"], "a path or branch filter skips the check")
        self.assertIn("merge_group", triggers)
        self.assertNotIn("if", self.job)

    def test_every_automated_observability_test_runs_in_the_required_check(self) -> None:
        commands = "\n".join(step.get("run", "") for step in self.job["steps"])
        self.assertIn("discover -s tests -p 'test_*.py'", commands)
        self.assertIn("tests/render_*_test.py", commands)
        missing = [
            path.name
            for pattern in ("*signoz*.py", "*otlp*.py")
            for path in sorted((ROOT / "tests").glob(pattern))
            if not path.name.startswith("test_")
            and not (path.name.startswith("render_") and path.name.endswith("_test.py"))
            and path.name not in MANUAL
            and f"python tests/{path.name}" not in commands
        ]
        self.assertEqual(missing, [], "not part of the required check")


if __name__ == "__main__":
    unittest.main()
