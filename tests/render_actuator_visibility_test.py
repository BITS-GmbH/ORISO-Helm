#!/usr/bin/env python3
"""Check the effective container settings, including ConfigMap overrides."""

from render_signoz_dev_observability_test import JAVA_SERVICES, by_key, render


def check(*overlays):
    objects = by_key(render(*overlays))
    for service in JAVA_SERVICES:
        pod = objects[("Deployment", service)]["spec"]["template"]["spec"]
        container = next(c for c in pod["containers"] if c["name"] == service)
        env = {e["name"]: e for e in container["env"]}
        for suffix in ("DETAILS", "COMPONENTS"):
            key = "MANAGEMENT_ENDPOINT_HEALTH_SHOW_" + suffix
            ref = env[key]["valueFrom"]["configMapKeyRef"]
            data = objects[("ConfigMap", ref["name"])]["data"]
            assert data[ref["key"]] == "when-authorized", (service, overlays, key)
        if service == "agencyservice":
            assert env["MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE"]["value"] == "health"


if __name__ == "__main__":
    check()
    for overlay in ("values-dev.yaml", "values-pre-dev.yaml", "values-prod.yaml"):
        check(overlay)
    print("PASS: Java health visibility and AgencyService web exposure")
