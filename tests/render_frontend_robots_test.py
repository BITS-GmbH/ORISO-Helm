#!/usr/bin/env python3
"""The Dev overlay and inherited Pre-Dev overlay opt out of crawling."""

from render_signoz_dev_observability_test import by_key, render


def check(enabled, *overlays, args=()):
    docs = by_key(render(*overlays, helm_args=args))
    template = docs[("Deployment", "frontend")]["spec"]["template"]
    pod = template["spec"]
    app = next(c for c in pod["containers"] if c["name"] == "frontend")
    mounts = [m for m in app.get("volumeMounts", []) if m["name"] == "robots"]
    volumes = [v for v in pod.get("volumes", []) if v["name"] == "robots"]
    robots = docs.get(("ConfigMap", "frontend-robots"))
    assert ("checksum/robots" in template["metadata"]["annotations"]) == enabled
    if not enabled:
        assert not mounts and not volumes and robots is None
        return
    assert volumes == [{"name": "robots", "configMap": {"name": "frontend-robots"}}]
    assert mounts == [{"name": "robots", "mountPath": "/app/build/robots.txt",
                       "subPath": "robots.txt", "readOnly": True}]
    assert robots["data"]["robots.txt"].splitlines() == ["User-agent: *", "Disallow: /"]


if __name__ == "__main__":
    check(False)
    check(False, "values-prod.yaml")
    check(True, "values-dev.yaml")
    check(True, "values-dev.yaml", "values-pre-dev.yaml")
    check(True, args=("--set", "frontend.disallowCrawlers=true"))
    print("PASS: crawler exclusion is opt-in and does not mask other assets")
