"""AddonService exports traces and metrics to SigNoz like the other Spring Boot services (ORISO-AddonService#17)."""

import unittest

from test_namespace_ingress_policy import ADDON, render


FLAGS = ("MANAGEMENT_TRACING_EXPORT_OTLP_ENABLED", "MANAGEMENT_OTLP_METRICS_EXPORT_ENABLED")
ENDPOINTS = {
    "MANAGEMENT_OPENTELEMETRY_TRACING_EXPORT_OTLP_ENDPOINT": "/v1/traces",
    "MANAGEMENT_OTLP_METRICS_EXPORT_URL": "/v1/metrics",
}


def addonservice(documents):
    found = {(d["kind"], d["metadata"]["name"]): d for d in documents}
    data = found[("ConfigMap", "addonservice-configmap-env")]["data"]
    container = found[("Deployment", "addonservice")]["spec"]["template"]["spec"]["containers"][0]
    return data, {item["name"]: item for item in container["env"]}, found


class AddonServiceOtlpTest(unittest.TestCase):
    def test_dev_exports_with_the_same_settings_as_userservice(self):
        data, env, found = addonservice(render(*ADDON))
        userservice = found[("ConfigMap", "userservice-configmap-env")]["data"]
        for key, path in ENDPOINTS.items():
            self.assertTrue(data[key].endswith(path), key)
            self.assertEqual(data[key], userservice[key])
        for key in (*FLAGS, *ENDPOINTS):
            self.assertEqual(env[key]["valueFrom"]["configMapKeyRef"],
                             {"key": key, "name": "addonservice-configmap-env"})
        for flag in FLAGS:
            self.assertEqual(data[flag], "true")
        attributes = env["OTEL_RESOURCE_ATTRIBUTES"]["value"]
        self.assertRegex(attributes, r"^deployment\.environment=dev,service\.version=[^,]+$")
        self.assertEqual(env["MANAGEMENT_TRACING_SAMPLING_PROBABILITY"]["value"], "1.0")

    def test_off_without_observability(self):
        data, env, _ = addonservice(render(*ADDON, dev=False))
        for flag in FLAGS:
            self.assertEqual(data[flag], "false")
        self.assertNotIn("OTEL_RESOURCE_ATTRIBUTES", env)
        self.assertNotIn("MANAGEMENT_TRACING_SAMPLING_PROBABILITY", env)


if __name__ == "__main__":
    unittest.main()
