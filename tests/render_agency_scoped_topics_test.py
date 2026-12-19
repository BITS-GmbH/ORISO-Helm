#!/usr/bin/env python3
"""Verify the AgencyService topic client and the catalogue mode of its receiver."""

import unittest

from render_task_identity_activation_test import env_by_name, render

AGENCY = "agencyservice"
TOPICS = "consultingtypeservice"
SCOPED = "CONSULTING_TYPE_SERVICE_SCOPED_API_URL"
LEGACY = "CONSULTING_TYPE_SERVICE_API_URL"
SINGLE = "global.multitenancyWithSingleDomainEnabled"
OPT_IN = "agencyService.scopedTopicsEnabled"
URL = "agencyService.scopedTopicsUrl"
FLAGS = ("--namespace", "topic-check") + tuple(
    arg
    for service in (AGENCY, TOPICS, "userservice")
    for resource in ("configmap-env", "deployment")
    for arg in ("--show-only", f"templates/{service}/{service}-{resource}.yaml")
)


class AgencyTopicsTest(unittest.TestCase):
    def check_mode(
        self, *args, single, tenant_catalogues, scoped,
        expected_url="http://consultingtypeservice:8080",
    ):
        result, docs = render(*FLAGS, *args, task_identity=False)
        self.assertEqual(result.returncode, 0, result.stderr)

        def config(service):
            return docs["ConfigMap", f"{service}-configmap-env"]["data"]

        def env(service):
            return env_by_name(docs["Deployment", service])

        for service in ("userservice", AGENCY):
            self.assertEqual(
                config(service)["FEATURE_MULTITENANCY_WITH_SINGLE_DOMAIN_ENABLED"], single
            )
            self.assertEqual(config(service)[LEGACY], "http://consultingtypeservice.topic-check:8080")
        self.assertEqual(config(TOPICS)["MULTITENANCY_ENABLED"], tenant_catalogues)
        self.assertEqual(
            env(TOPICS)["MULTITENANCY_ENABLED"]["valueFrom"]["configMapKeyRef"],
            {"name": "consultingtypeservice-configmap-env", "key": "MULTITENANCY_ENABLED"},
        )
        self.assertEqual(config("userservice")[SCOPED], "http://consultingtypeservice:8080")
        self.assertEqual(
            env(AGENCY)[LEGACY]["valueFrom"]["configMapKeyRef"],
            {"name": "agencyservice-configmap-env", "key": LEGACY},
        )
        if scoped:
            self.assertEqual(config(AGENCY).get(SCOPED), expected_url)
            self.assertEqual(
                env(AGENCY)[SCOPED]["valueFrom"]["configMapKeyRef"],
                {"name": "agencyservice-configmap-env", "key": SCOPED, "optional": True},
            )
        else:
            self.assertNotIn(SCOPED, config(AGENCY))
            self.assertNotIn(SCOPED, env(AGENCY))

    def test_scoped_url_requires_opt_in_and_tenant_catalogues(self):
        for args, single, catalogues, scoped in (
            ((), "true", "false", False),
            (("--set", f"{SINGLE}=false"), "false", "true", False),
            (("--set", f"{OPT_IN}=true"), "true", "false", False),
            (("--set", f"{SINGLE}=false,{OPT_IN}=true"), "false", "true", True),
            (("--set", f"global.multitenancyEnabled=false,{SINGLE}=false,{OPT_IN}=true"),
             "false", "false", False),
        ):
            with self.subTest(args=args):
                self.check_mode(*args, single=single, tenant_catalogues=catalogues, scoped=scoped)

    def test_only_the_enabled_agency_client_receives_the_environment_url(self):
        for url in ("http://catalogue-v2:8091", "https://topics"):
            with self.subTest(url=url):
                self.check_mode(
                    "--set", f"{SINGLE}=false,{OPT_IN}=true", "--set-string", f"{URL}={url}",
                    single="false", tenant_catalogues="true", scoped=True, expected_url=url,
                )
        self.check_mode(
            "--set-string", f"{URL}=unused", "--set", f"{SINGLE}=false",
            single="false", tenant_catalogues="true", scoped=False,
        )

    def test_scoped_url_requires_a_short_service_name_without_subdomain_or_path(self):
        for url in ("", "http://topics.svc:8080", "http://topics/path", "http://topics:0",
                    "https://topics:65536", "http://user@topics:8080", "invalid"):
            with self.subTest(url=url):
                result, _ = render(
                    *FLAGS, "--set", f"{SINGLE}=false,{OPT_IN}=true", "--set-string", f"{URL}={url}",
                    task_identity=False,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(URL, result.stderr)

    def test_upgrading_a_legacy_quoted_false_does_not_change_the_catalogue(self):
        for opt_in in ((), ("--set", f"{OPT_IN}=false")):
            with self.subTest(opt_in=opt_in):
                self.check_mode(
                    "--set-string", f"{SINGLE}=false", *opt_in,
                    single="false", tenant_catalogues="false", scoped=False
                )

    def test_legacy_ambiguous_values_require_a_separate_mode_migration(self):
        result, _ = render(
            *FLAGS, "--set-string", f"{SINGLE}=false", "--set", f"{OPT_IN}=true",
            task_identity=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unquoted", result.stderr)

    def test_quoted_false_cannot_enable_the_new_client(self):
        result, _ = render(*FLAGS, "--set-string", f"{OPT_IN}=false", task_identity=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{OPT_IN} must be a boolean", result.stderr)

    def test_invalid_mode_cannot_silently_select_a_shared_catalogue(self):
        for key in ("global.multitenancyEnabled", SINGLE):
            with self.subTest(key=key):
                result, _ = render(
                    *FLAGS, "--set-string", f"{key}=invalid", task_identity=False
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{key} must be true or false", result.stderr)


if __name__ == "__main__":
    unittest.main()
