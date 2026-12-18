#!/usr/bin/env python3
"""Contracts for ORISO-managed SigNoz dashboards, alerts, and conformance."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "files" / "signoz" / "signoz_observability.py"
ASSETS = ROOT / "files" / "signoz"

SPEC = importlib.util.spec_from_file_location("signoz_observability", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class AssetContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dashboards, self.alerts = MODULE.load_assets(ASSETS)
        self.dashboards, self.alerts = MODULE.materialize_assets(
            self.dashboards,
            self.alerts,
            environment="pre-dev",
            cluster_name="oriso-predev",
            channel_name="oriso-alerts-slack",
        )

    def test_heartbeat_is_bound_to_current_collector_data_and_one_webhook(self) -> None:
        rule = MODULE._heartbeat_alert("dev", "oriso-dev", "watchdog-only", enabled=True)
        condition = rule["condition"]
        query = condition["compositeQuery"]["queries"][0]["spec"]["query"]
        self.assertIn("time()", query)
        self.assertIn("otelcol_receiver_accepted_metric_points", query)
        self.assertIn('"k8s.cluster.name"="oriso-dev"', query)
        self.assertEqual(rule["annotations"]["oriso_evaluated_at"], "{{$value}}")
        self.assertFalse(condition.get("alertOnAbsent"))
        self.assertEqual(condition["thresholds"]["spec"][0]["channels"], ["watchdog-only"])
        self.assertEqual(rule["notificationSettings"]["renotify"], {
            "enabled": True, "interval": "1m", "alertStates": ["firing"],
        })

    def test_heartbeat_webhook_requires_tls_auth_and_firing_only(self) -> None:
        client = Mock()
        hook = {
            "url": "https://receiver.example.invalid/watchdog",
            "send_resolved": False,
            "http_config": {"basic_auth": {"username": "fixture", "password": "fixture-only"}},
        }

        def configure(replacements):
            client.request.return_value = {
                "data": [{"name": "watchdog-only", "type": "webhook", "data": json.dumps({
                    "webhook_configs": [hook | replacements],
                })}],
            }

        configure({})
        MODULE.require_heartbeat_channel(client, "watchdog-only")
        for replacements in (
            {"send_resolved": True},
            {"url": "http://receiver.example.invalid/watchdog"},
            {"http_config": {}},
            {"http_config": hook["http_config"] | {"tls_config": {"insecure_skip_verify": True}}},
        ):
            with self.subTest(replacements=replacements):
                configure(replacements)
                with self.assertRaisesRegex(RuntimeError, "dedicated HTTPS"):
                    MODULE.require_heartbeat_channel(client, "watchdog-only")

    def test_platform_rule_readback_detects_query_evaluation_and_route_drift(self) -> None:
        dashboards, alerts = MODULE.load_assets(ASSETS, platform_alerts=True)
        scope = {"environment": "dev", "cluster_name": "oriso-dev", "channel_name": "oriso-alerts-slack"}
        dashboards, alerts = MODULE.materialize_assets(dashboards, alerts, **scope)
        MODULE.validate_asset_contract(dashboards, alerts, **scope)
        expected = next(item for item in alerts if item["_orisoSlug"] == MODULE.NODE_NOT_READY_SLUG)
        baseline = json.loads(json.dumps(expected))
        def validate(current):
            return MODULE.validate_live_alert(
                current, expected, environment=scope["environment"], channel_name=scope["channel_name"],
            )

        validate(baseline)
        for drift, error in (
            (("condition", "selectedQueryName"), "query"),
            (("evaluation", "spec", "frequency"), "evaluation"),
            (("notificationSettings", "groupBy"), "grouping"),
            (("condition", "thresholds", "kind"), "threshold"),
        ):
            with self.subTest(drift=drift):
                current = json.loads(json.dumps(baseline))
                value = current
                for key in drift[:-1]:
                    value = value[key]
                value[drift[-1]] = "wrong"
                with self.assertRaisesRegex(RuntimeError, f"stored alert {error} drift"):
                    validate(current)

    def test_platform_capacity_tiers_are_exclusive_and_routes_are_checked(self) -> None:
        dashboards, alerts = MODULE.load_assets(ASSETS, platform_alerts=True)
        scope = {"environment": "dev", "cluster_name": "oriso-dev", "channel_name": "oriso-alerts-slack"}
        dashboards, alerts = MODULE.materialize_assets(dashboards, alerts, **scope)
        MODULE.validate_asset_contract(dashboards, alerts, **scope)
        expected = next(item for item in alerts if item["_orisoSlug"] == "platform-pvc-capacity")
        thresholds = expected["condition"]["thresholds"]["spec"]
        self.assertEqual([(item["name"], item["target"], item["op"]) for item in thresholds], [
            ("info", 1, "equal"), ("warning", 2, "equal"), ("critical", 3, "equal"),
        ])
        self.assertNotIn("severity", expected["labels"])
        current = json.loads(json.dumps(expected))
        current["labels"]["severity"] = "warning"
        with self.assertRaisesRegex(RuntimeError, "stored alert threshold drift"):
            MODULE.validate_live_alert(
                current, expected, environment=scope["environment"], channel_name=scope["channel_name"],
            )
        del current["labels"]["severity"]
        current["condition"]["thresholds"]["spec"][2]["channels"] = ["another-channel"]
        with self.assertRaisesRegex(RuntimeError, "stored alert route drift"):
            MODULE.validate_live_alert(
                current, expected, environment=scope["environment"], channel_name=scope["channel_name"],
            )

    def test_platform_ingress_and_restart_rules_keep_only_operator_grouping(self) -> None:
        _, alerts = MODULE.load_assets(ASSETS, platform_alerts=True)
        rules = {item["_orisoSlug"]: item for item in alerts}
        expected_groups = {
            "platform-ingress-5xx": ["environment", "namespace", "ingress"],
            "platform-anonymizer-unavailable": ["environment", "k8s.namespace.name", "k8s.deployment.name"],
            "platform-container-restarts": ["environment", "k8s.namespace.name", "k8s.pod.name", "k8s.container.name"],
        }
        for slug, groups in expected_groups.items():
            with self.subTest(slug=slug):
                rule = rules[slug]
                self.assertEqual(rule["notificationSettings"]["groupBy"], groups)
                self.assertEqual(rule["labels"]["severity"], "critical")
                self.assertEqual(rule["condition"]["thresholds"]["spec"][0]["target"], 0)

    def test_keycloak_failure_spike_uses_scoped_scrapes_and_disjoint_baseline(self) -> None:
        slug = "platform-keycloak-login-failures"
        _, alerts = MODULE.load_assets(ASSETS, platform_alerts=True)
        rule = next(alert for alert in alerts if alert["_orisoSlug"] == slug)
        self.assertEqual(rule["labels"]["severity"], "warning")
        self.assertEqual(rule["notificationSettings"]["groupBy"], ["environment"])
        query = MODULE._platform_query(slug, "dev", "oriso-dev", guarded=True)["query"]
        for matcher in ('"service.name"="keycloak"', '"k8s_namespace_name"="caritas"',
                        '"event"="login"', '"error"!=""', '"error"!="none"', "[1h:1m] offset 10m"):
            self.assertIn(matcher, query)
        readiness = MODULE._platform_query(slug, "dev", "oriso-dev", guarded=False)["query"]
        self.assertIn('"up"', readiness)
        self.assertIn("present_over_time", readiness)
        self.assertNotIn("sum_over_time", readiness)

    def test_crashloop_queries_exclude_only_unambiguous_terminal_pod_uids(self) -> None:
        scope = '"deployment.environment"="dev","k8s.cluster.name"="oriso-dev"'
        pod = '"deployment.environment", "k8s.cluster.name", "k8s.namespace.name", "k8s.pod.name", "k8s.pod.uid"'
        phase = '{"k8s.pod.phase",' + scope + ',"k8s.pod.uid"!=""}'
        status = '{"k8s.container.status.reason",' + scope + ',"k8s.container.status.reason"="CrashLoopBackOff"}'
        for guarded in (False, True):
            with self.subTest(guarded=guarded):
                query = MODULE._platform_query("platform-crashloop-backoff", "dev", "oriso-dev", guarded=guarded)["query"]
                self.assertIn(f"last_over_time({phase}[5m]) == 3", query)
                self.assertIn(f"last_over_time({phase}[5m]) == 4", query)
                self.assertIn(f"count by ({pod}) (present_over_time({phase}[5m])) == 1", query)
                status_checks = (
                    (f"(last_over_time({status}[30s]) > bool 0)", f"present_over_time({status}[30s])")
                    if guarded else (f"present_over_time({status}[5m])",)
                )
                for check in status_checks:
                    self.assertIn(f"{check} unless on ({pod})", query)

    def test_certificate_expiry_uses_the_certificate_namespace_and_clock(self) -> None:
        slug = "platform-certificate-expiring"
        _, alerts = MODULE.load_assets(ASSETS, platform_alerts=True)
        rule = next(alert for alert in alerts if alert["_orisoSlug"] == slug)
        self.assertEqual(rule["labels"]["severity"], "warning")
        self.assertEqual(rule["notificationSettings"]["groupBy"], ["environment", "namespace", "name"])
        query = MODULE._platform_query(slug, "dev", "oriso-dev", guarded=True)["query"]
        for matcher in ('"service.name"="cert-manager"', '"namespace"="caritas"',
                        "certmanager_certificate_expiration_timestamp_seconds", "time()", "1814400"):
            self.assertIn(matcher, query)

    def test_assets_cover_diagnosis_and_platform_failure_modes(self) -> None:
        self.assertEqual(
            {item["name"] for item in self.dashboards},
            {
                "oriso-live-chat-pre-dev",
                "oriso-service-reliability-pre-dev",
                "oriso-platform-health-pre-dev",
            },
        )
        self.assertEqual(len(self.alerts), 6)
        encoded = json.dumps(
            {"dashboards": self.dashboards, "alerts": self.alerts},
            sort_keys=True,
        )
        for metric in (
            "oriso.live_chat.queue.visibility",
            "oriso.live_chat.routing.decisions",
            "oriso.live_chat.availability.store.operations",
            "oriso.matrix.room.creation",
            "oriso.matrix.event.processing",
            "oriso.matrix.side_effect.operations",
            "userservice.provisioning.compensation.attempts",
            "userservice.outbound.http.calls",
            "userservice.replica.constraint.violated",
            "k8s.volume.available",
            "otelcol_receiver_accepted_metric_points",
        ):
            self.assertIn(metric, encoded)

        MODULE.validate_asset_contract(
            self.dashboards,
            self.alerts,
            environment="pre-dev",
            cluster_name="oriso-predev",
            channel_name="oriso-alerts-slack",
        )

    def test_assets_are_native_current_signoz_schemas_and_environment_scoped(
        self,
    ) -> None:
        for dashboard in self.dashboards:
            self.assertEqual(dashboard["schemaVersion"], "v6")
            self.assertEqual(dashboard["generateName"], False)
            self.assertEqual(dashboard["spec"]["variables"], [])
            for query in MODULE.dashboard_builder_queries(dashboard):
                self.assertIn(
                    "deployment.environment = 'pre-dev'", query["filter"]["expression"]
                )

        for alert in self.alerts:
            self.assertEqual(alert["schemaVersion"], "v2alpha1")
            self.assertEqual(alert["version"], "v5")
            self.assertFalse(alert["disabled"])
            self.assertEqual(alert["notificationSettings"]["groupBy"], ["environment"])
            threshold = alert["condition"]["thresholds"]["spec"][0]
            self.assertEqual(threshold["channels"], ["oriso-alerts-slack"])
            query = alert["condition"]["compositeQuery"]["queries"][0]["spec"]
            self.assertIn(
                "deployment.environment = 'pre-dev'", query["filter"]["expression"]
            )

    def test_deployment_identity_uses_a_current_scoped_gauge(self) -> None:
        dashboards, alerts = MODULE.load_assets(ASSETS, deployment_identity=True)
        dashboards, alerts = MODULE.materialize_assets(
            dashboards, alerts, environment="dev", cluster_name="oriso-dev",
            channel_name="oriso-alerts-slack",
        )
        MODULE.validate_asset_contract(
            dashboards, alerts, environment="dev", cluster_name="oriso-dev",
            channel_name="oriso-alerts-slack",
        )
        alert = next(item for item in alerts if item["_orisoSlug"] == "deployment-identity-mismatch")
        self.assertFalse(alert["disabled"])
        query = alert["condition"]["compositeQuery"]["queries"][0]["spec"]
        self.assertEqual(query["aggregations"], [{
            "metricName": "oriso.deployment.identity.mismatch",
            "temporality": "", "timeAggregation": "latest", "spaceAggregation": "max",
        }])
        self.assertIn("deployment.environment = 'dev'", query["filter"]["expression"])
        self.assertIn("k8s.cluster.name = 'oriso-dev'", query["filter"]["expression"])
        threshold = alert["condition"]["thresholds"]["spec"][0]
        self.assertEqual((threshold["op"], threshold["target"]), ("above", 0))
        self.assertEqual(threshold["channels"], ["oriso-alerts-slack"])

    def test_assets_never_expose_protected_identifiers_or_content(self) -> None:
        encoded = json.dumps(
            {"dashboards": self.dashboards, "alerts": self.alerts},
            sort_keys=True,
        ).lower()
        for forbidden in (
            "user.id",
            "user_id",
            "room.id",
            "room_id",
            "message.body",
            "email",
            "username",
            "access_token",
            "password",
        ):
            self.assertNotIn(forbidden, encoded)

    def test_platform_cpu_panel_reads_the_emitted_cores_gauge(self) -> None:
        platform = next(item for item in self.dashboards if item["name"] == "oriso-platform-health-pre-dev")
        cpu = platform["spec"]["panels"]["pod-cpu"]
        query, = MODULE.dashboard_builder_queries(cpu)
        self.assertEqual(cpu["spec"]["display"]["name"], "Pod CPU usage (cores)")
        self.assertEqual(query["aggregations"], [{
            "metricName": "k8s.pod.cpu.usage",
            "temporality": "",
            "timeAggregation": "avg",
            "spaceAggregation": "max",
        }])
        self.assertEqual([field["name"] for field in query["groupBy"]], ["k8s.namespace.name"])
        self.assertEqual(
            query["filter"]["expression"],
            "deployment.environment = 'pre-dev' AND k8s.cluster.name = 'oriso-predev'",
        )

    def test_platform_dashboard_carries_the_load_test_view(self) -> None:
        platform = next(item for item in self.dashboards if item["name"] == "oriso-platform-health-pre-dev")
        expected = {
            "node-cpu": ("k8s.node.cpu.usage", ["k8s.node.name"], True),
            "node-memory": ("k8s.node.memory.working_set", ["k8s.node.name"], True),
            "pod-cpu-by-pod": ("k8s.pod.cpu.usage", ["k8s.namespace.name", "k8s.pod.name"], True),
            "pod-memory-by-pod": ("k8s.pod.memory.working_set", ["k8s.namespace.name", "k8s.pod.name"], True),
            "pod-cpu-limit": ("k8s.pod.cpu_limit_utilization", ["k8s.namespace.name", "k8s.pod.name"], True),
            "pod-memory-limit": ("k8s.pod.memory_limit_utilization", ["k8s.namespace.name", "k8s.pod.name"], True),
            # Application metrics carry no k8s.cluster.name, so they are scoped by environment only.
            "http-outcomes": ("http.server.requests.count", ["service.name", "outcome"], False),
            "span-calls": ("signoz_calls_total", ["service.name"], False),
            "collector-logs": ("otelcol_receiver_accepted_log_records", ["service.name"], True),
            "http-slowest": ("http.server.requests.max", ["service.name"], False),
            # Agents and the gateway collector (Helm#764); exporter separates sending from ClickHouse writes.
            "agent-metric-send-failures": ("otelcol_exporter_send_failed_metric_points", ["service.name", "exporter"], True),
            "agent-log-send-failures": ("otelcol_exporter_send_failed_log_records", ["service.name", "exporter"], True),
            "collector-span-write-failures": ("otelcol_exporter_send_failed_spans", ["service.name", "exporter"], True),
            "collector-export-queue": ("otelcol_exporter_queue_size", ["service.name", "exporter"], True),
        }
        for panel_id, (metric, groups, cluster) in expected.items():
            query, = MODULE.dashboard_builder_queries(platform["spec"]["panels"][panel_id])
            self.assertEqual(query["aggregations"][0]["metricName"], metric, panel_id)
            self.assertEqual([field["name"] for field in query["groupBy"]], groups, panel_id)
            scope = "deployment.environment = 'pre-dev'"
            if cluster:
                scope += " AND k8s.cluster.name = 'oriso-predev'"
            self.assertEqual(query["filter"]["expression"], scope, panel_id)

    def test_platform_node_condition_panel_preserves_each_node_status(self) -> None:
        platform = next(item for item in self.dashboards if item["name"] == "oriso-platform-health-pre-dev")
        node = platform["spec"]["panels"]["node-condition"]
        query, = MODULE.dashboard_builder_queries(node)
        self.assertEqual(query["aggregations"], [{
            "metricName": "k8s.node.condition",
            "temporality": "",
            "timeAggregation": "latest",
            "spaceAggregation": "max",
        }])
        self.assertEqual([field["name"] for field in query["groupBy"]], ["condition", "k8s.node.name"])
        self.assertEqual(
            query["filter"]["expression"],
            "deployment.environment = 'pre-dev' AND k8s.cluster.name = 'oriso-predev'",
        )


class ApiPayloadContractTest(unittest.TestCase):
    def setUp(self) -> None:
        dashboards, alerts = MODULE.load_assets(ASSETS)
        _, self.alerts = MODULE.materialize_assets(
            dashboards,
            alerts,
            environment="pre-dev",
            cluster_name="oriso-predev",
            channel_name="oriso-alerts-slack",
        )

    def test_query_range_payload_executes_current_builder_query(self) -> None:
        payload = MODULE.build_query_range_payload(
            {
                "name": "A",
                "signal": "metrics",
                "aggregations": [
                    {
                        "metricName": "oriso.live_chat.routing.decisions",
                        "timeAggregation": "rate",
                        "spaceAggregation": "sum",
                    }
                ],
                "filter": {"expression": "deployment.environment = 'pre-dev'"},
                "groupBy": [],
            },
            start_ms=1_000,
            end_ms=61_000,
        )

        self.assertEqual(payload["schemaVersion"], "v1")
        self.assertEqual(payload["requestType"], "time_series")
        self.assertEqual(
            payload["compositeQuery"]["queries"][0]["type"], "builder_query"
        )
        self.assertTrue(payload["noCache"])

    def test_signal_data_detection_distinguishes_empty_from_fresh_results(self) -> None:
        self.assertFalse(
            MODULE.response_has_signal_data(
                {"status": "success", "data": {"data": {"results": []}}}
            )
        )
        self.assertTrue(
            MODULE.response_has_signal_data(
                {
                    "status": "success",
                    "data": {
                        "data": {
                            "results": [
                                {"aggregations": [{"series": [{"values": [[1, 1.0]]}]}]}
                            ]
                        }
                    },
                }
            )
        )
        self.assertFalse(
            MODULE.response_has_positive_signal_data(
                {
                    "status": "success",
                    "data": {
                        "data": {
                            "results": [
                                {"aggregations": [{"series": [{"values": [[1, 0.0]]}]}]}
                            ]
                        }
                    },
                }
            )
        )
        self.assertTrue(
            MODULE.response_has_positive_signal_data(
                {
                    "status": "success",
                    "data": {
                        "data": {
                            "results": [
                                {
                                    "aggregations": [
                                        {
                                            "series": [
                                                {
                                                    "values": [
                                                        {
                                                            "timestamp": 1,
                                                            "value": "2.5",
                                                        }
                                                    ]
                                                }
                                            ]
                                        }
                                    ]
                                }
                            ]
                        }
                    },
                }
            )
        )

    def test_alerts_reference_the_existing_channel_by_name(self) -> None:
        for alert in self.alerts:
            self.assertEqual(alert["preferredChannels"], ["oriso-alerts-slack"])
            self.assertEqual(
                alert["condition"]["thresholds"]["spec"][0]["channels"],
                ["oriso-alerts-slack"],
            )

    def test_test_rule_payload_never_reuses_the_managed_rule_name(self) -> None:
        payload = MODULE.build_test_rule(self.alerts, "unencrypted-room")
        managed = next(
            item for item in self.alerts if item["_orisoSlug"] == "unencrypted-room"
        )
        self.assertEqual(payload["alert"], managed["alert"] + " [test]")
        self.assertNotIn("_orisoSlug", payload)
        self.assertIn("_orisoSlug", managed, "the catalog copy must stay intact")
        with self.assertRaisesRegex(RuntimeError, "unknown catalog alert"):
            MODULE.build_test_rule(self.alerts, "no-such-alert")

    def test_environment_separation_query_does_not_corrupt_dev_cluster_name(
        self,
    ) -> None:
        query = {
            "filter": {
                "expression": (
                    "deployment.environment = 'dev' AND "
                    "k8s.cluster.name = 'oriso-dev'"
                )
            }
        }

        opposite = MODULE.opposite_environment_query(
            query, environment="dev", cluster_name="oriso-dev"
        )

        self.assertEqual(
            opposite["filter"]["expression"],
            "deployment.environment = 'pre-dev' AND "
            "k8s.cluster.name = 'oriso-predev'",
        )

    def test_api_error_redaction_never_prints_notification_credentials(self) -> None:
        detail = MODULE.redact_sensitive(
            '{"api_url":"https://hooks.slack.'
            + 'com/services/T/B/secret","token":"top-secret"}'
        )

        self.assertNotIn("hooks.slack.com", detail)
        self.assertNotIn("top-secret", detail)
        self.assertIn("[REDACTED]", detail)


class UpsertContractTest(unittest.TestCase):
    class Client:
        def __init__(self, responses: dict[tuple[str, str], object]) -> None:
            self.responses = responses
            self.calls: list[tuple[str, str, object, tuple[int, ...]]] = []

        def request(
            self,
            method: str,
            path: str,
            payload: object = None,
            expected: tuple[int, ...] = (200,),
        ) -> object:
            self.calls.append((method, path, payload, expected))
            return self.responses.get((method, path))

    def setUp(self) -> None:
        dashboards, alerts = MODULE.load_assets(ASSETS)
        self.dashboards, self.alerts = MODULE.materialize_assets(
            dashboards,
            alerts,
            environment="pre-dev",
            cluster_name="oriso-predev",
            channel_name="oriso-alerts-slack",
        )

    def test_empty_install_creates_dashboards_and_rules_but_no_channel(
        self,
    ) -> None:
        client = self.Client(
            {
                ("GET", "/api/v1/channels"): {
                    "status": "success",
                    "data": [
                        {"id": "c", "name": "oriso-alerts-slack", "type": "slack"}
                    ],
                },
                ("GET", "/api/v2/dashboards"): {
                    "status": "success",
                    "data": {"dashboards": []},
                },
                ("GET", "/api/v2/rules"): {"status": "success", "data": []},
            }
        )

        MODULE.require_channel(client, "oriso-alerts-slack")
        MODULE.upsert_dashboards(client, self.dashboards)
        MODULE.upsert_alerts(client, self.alerts)

        created_paths = [
            path for method, path, _, _ in client.calls if method == "POST"
        ]
        self.assertNotIn("/api/v1/channels", created_paths)
        self.assertFalse(
            [
                path
                for method, path, _, _ in client.calls
                if "channels" in path and method != "GET"
            ]
        )
        self.assertEqual(created_paths.count("/api/v2/dashboards"), 3)
        self.assertEqual(created_paths.count("/api/v2/rules"), 6)
        rule_payloads = [
            payload
            for method, path, payload, _ in client.calls
            if method == "POST" and path == "/api/v2/rules"
        ]
        self.assertTrue(all("_orisoSlug" not in payload for payload in rule_payloads))

    def test_disabled_identity_rule_is_only_reconciled_when_owned(self) -> None:
        _, alerts = MODULE.load_assets(ASSETS, deployment_identity=False)
        _, alerts = MODULE.materialize_assets(
            [], alerts, environment="dev", cluster_name="oriso-dev",
            channel_name="oriso-alerts-slack",
        )
        alert = next(item for item in alerts if item["_orisoSlug"] == "deployment-identity-mismatch")
        self.assertTrue(alert["disabled"])
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            MODULE.build_test_rule([alert], "deployment-identity-mismatch")

        listing = ("GET", "/api/v2/rules")
        for records in ([], [{"id": "manual", "alert": alert["alert"]}]):
            client = self.Client({listing: {"status": "success", "data": records}})
            MODULE.upsert_alerts(client, [alert])
            self.assertEqual([method for method, *_ in client.calls], ["GET"])

        current = {
            "id": "managed", "alert": alert["alert"], "labels": {"managed_by": "oriso_helm"},
        }
        client = self.Client({listing: {"status": "success", "data": [current]}})
        MODULE.upsert_alerts(client, [alert])
        method, path, payload, _ = client.calls[-1]
        self.assertEqual((method, path), ("PUT", "/api/v2/rules/managed"))
        self.assertTrue(payload["disabled"])
        self.assertNotIn("_orisoSlug", payload)

    def test_missing_channel_is_reported_not_created(self) -> None:
        client = self.Client(
            {("GET", "/api/v1/channels"): {"status": "success", "data": []}}
        )
        with self.assertRaisesRegex(RuntimeError, "created by hand"):
            MODULE.require_channel(client, "oriso-alerts-slack")
        self.assertEqual(
            [(m, p) for m, p, _, _ in client.calls], [("GET", "/api/v1/channels")]
        )

    def test_existing_assets_are_updated_by_stable_identity(self) -> None:
        dashboard = self.dashboards[0]
        alert = self.alerts[0]
        client = self.Client(
            {
                ("GET", "/api/v2/dashboards"): {
                    "status": "success",
                    "data": {
                        "dashboards": [
                            {"id": "dashboard-id", "name": dashboard["name"]}
                        ]
                    },
                },
                ("GET", "/api/v2/rules"): {
                    "status": "success",
                    "data": [{"id": "rule-id", "alert": alert["alert"]}],
                },
            }
        )

        MODULE.upsert_dashboards(client, [dashboard])
        MODULE.upsert_alerts(client, [alert])

        self.assertIn(
            ("PUT", "/api/v2/dashboards/dashboard-id"),
            [(method, path) for method, path, _, _ in client.calls],
        )
        dashboard_payload = next(
            payload
            for method, path, payload, _ in client.calls
            if method == "PUT" and path.endswith("dashboard-id")
        )
        self.assertNotIn("generateName", dashboard_payload)
        self.assertIn(
            ("PUT", "/api/v2/rules/rule-id"),
            [(method, path) for method, path, _, _ in client.calls],
        )


class LiveConformanceContractTest(unittest.TestCase):
    def setUp(self) -> None:
        dashboards, alerts = MODULE.load_assets(ASSETS)
        self.dashboards, self.alerts = MODULE.materialize_assets(
            dashboards,
            alerts,
            environment="pre-dev",
            cluster_name="oriso-predev",
            channel_name="oriso-alerts-slack",
        )

    def test_live_dashboard_contract_rejects_a_removed_environment_filter(self) -> None:
        expected = self.dashboards[0]
        current = json.loads(json.dumps(expected))
        query = MODULE.dashboard_builder_queries(current)[0]
        query["filter"]["expression"] = "outcome = 'failure'"

        with self.assertRaisesRegex(RuntimeError, "stored dashboard query drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_dashboard_contract_rejects_a_disabled_query(self) -> None:
        expected = self.dashboards[0]
        current = json.loads(json.dumps(expected))
        MODULE.dashboard_builder_queries(current)[0]["disabled"] = True

        with self.assertRaisesRegex(RuntimeError, "stored dashboard query drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_alert_contract_rejects_a_different_notification_channel(self) -> None:
        expected = self.alerts[0]
        current = json.loads(json.dumps(expected))
        current["condition"]["thresholds"]["spec"][0]["channels"] = ["other"]

        with self.assertRaisesRegex(RuntimeError, "stored alert route drift"):
            MODULE.validate_live_alert(
                current,
                expected,
                environment="pre-dev",
                channel_name="oriso-alerts-slack",
            )

    def test_live_alert_contract_rejects_a_disabled_query(self) -> None:
        expected = self.alerts[0]
        current = json.loads(json.dumps(expected))
        current["condition"]["compositeQuery"]["queries"][0]["spec"]["disabled"] = True

        with self.assertRaisesRegex(RuntimeError, "stored alert query drift"):
            MODULE.validate_live_alert(
                current,
                expected,
                environment="pre-dev",
                channel_name="oriso-alerts-slack",
            )

    def test_collector_staleness_enables_and_checks_native_absence(self) -> None:
        expected = next(alert for alert in self.alerts if alert["_orisoSlug"] == "collector-staleness")
        self.assertIs(expected["condition"].get("alertOnAbsent"), True)
        self.assertEqual(expected["condition"].get("absentFor"), 1)
        for alert in self.alerts:
            if alert is not expected:
                self.assertNotIn("alertOnAbsent", alert["condition"])

        for drift in ({"alertOnAbsent": False}, {"absentFor": 0}, {"absentFor": True}):
            with self.subTest(drift=drift):
                current = json.loads(json.dumps(expected))
                current["condition"].update(drift)
                with self.assertRaisesRegex(RuntimeError, "stored alert absence drift"):
                    MODULE.validate_live_alert(
                        current,
                        expected,
                        environment="pre-dev",
                        channel_name="oriso-alerts-slack",
                    )

    def test_live_dashboard_contract_rejects_queries_swapped_between_panels(
        self,
    ) -> None:
        """Two panels showing each other's data must not compare equal."""
        expected = next(
            dashboard
            for dashboard in self.dashboards
            if len(MODULE.dashboard_panel_queries(dashboard)) >= 2
        )
        current = json.loads(json.dumps(expected))
        panels = current["spec"]["panels"]
        first, second = list(panels)[:2]
        first_queries = panels[first]["spec"]["queries"]
        panels[first]["spec"]["queries"] = panels[second]["spec"]["queries"]
        panels[second]["spec"]["queries"] = first_queries

        with self.assertRaisesRegex(RuntimeError, "stored dashboard query drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_dashboard_contract_rejects_a_renamed_panel(self) -> None:
        expected = self.dashboards[0]
        current = json.loads(json.dumps(expected))
        panel_id = next(iter(current["spec"]["panels"]))
        current["spec"]["panels"][panel_id]["spec"]["display"][
            "name"
        ] = "Something else"

        with self.assertRaisesRegex(RuntimeError, "panel title drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_dashboard_contract_rejects_an_added_having_clause(self) -> None:
        """A restrictive HAVING blanks a panel while the query still succeeds."""
        expected = self.dashboards[0]
        current = json.loads(json.dumps(expected))
        MODULE.dashboard_builder_queries(current)[0]["having"] = {
            "expression": "A > 1000000"
        }

        with self.assertRaisesRegex(RuntimeError, "stored dashboard query drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_dashboard_contract_rejects_a_panel_removed_from_the_grid(
        self,
    ) -> None:
        """A panel left in spec.panels but dropped from the layout is invisible."""
        expected = self.dashboards[0]
        current = json.loads(json.dumps(expected))
        current["spec"]["layouts"][0]["spec"]["items"].pop()

        with self.assertRaisesRegex(RuntimeError, "stored dashboard layout drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_dashboard_contract_rejects_a_changed_group_by_context(
        self,
    ) -> None:
        expected = self.dashboards[0]
        current = json.loads(json.dumps(expected))
        query = next(
            query
            for query in MODULE.dashboard_builder_queries(current)
            if query["groupBy"]
        )
        query["groupBy"][0]["fieldContext"] = "resource"

        with self.assertRaisesRegex(RuntimeError, "stored dashboard query drift"):
            MODULE.validate_live_dashboard(current, expected, environment="pre-dev")

    def test_live_alert_contract_rejects_an_added_having_clause(self) -> None:
        expected = self.alerts[0]
        current = json.loads(json.dumps(expected))
        current["condition"]["compositeQuery"]["queries"][0]["spec"]["having"] = {
            "expression": "A > 1000000"
        }

        with self.assertRaisesRegex(RuntimeError, "stored alert query drift"):
            MODULE.validate_live_alert(
                current,
                expected,
                environment="pre-dev",
                channel_name="oriso-alerts-slack",
            )

    def test_collector_freshness_uses_the_alert_evaluation_window(self) -> None:
        """The freshness probe must not look further back than the alert does."""
        staleness = next(
            alert
            for alert in self.alerts
            if alert.get("_orisoSlug") == "collector-staleness"
        )
        self.assertEqual(MODULE.eval_window_minutes(staleness), 5)
        self.assertEqual(
            MODULE.eval_window_minutes({"evaluation": {"spec": {"evalWindow": "2h"}}}),
            120,
        )
        with self.assertRaisesRegex(
            RuntimeError, "unsupported alert evaluation window"
        ):
            MODULE.eval_window_minutes({"evaluation": {"spec": {"evalWindow": ""}}})

if __name__ == "__main__":
    unittest.main()
