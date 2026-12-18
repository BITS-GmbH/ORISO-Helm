#!/usr/bin/env python3
"""The SigNoz gateway collector reports its own ClickHouse write metrics on Dev (Helm#764)."""

import os
import tempfile

import yaml

from render_signoz_dev_observability_test import render, render_dev_fails, render_dev_with
from render_signoz_private_otlp_test import values as private_values


COLLECTOR = "caritas-signoz-otel-collector"
OFF = {"signoz": {"otelCollector": {"selfTelemetry": {"enabled": False}}}}


def collector_config(docs):
    return yaml.safe_load(docs["ConfigMap", COLLECTOR]["data"]["otel-collector-config.yaml"])


def main():
    enabled = collector_config(render_dev_with({}))
    disabled = collector_config(render_dev_with(OFF))

    assert enabled["receivers"]["prometheus/self"]["config"]["scrape_configs"] == [{
        "job_name": "signoz-otel-collector",
        "scrape_interval": "30s",
        "static_configs": [{"targets": ["127.0.0.1:8888"]}],
    }]
    # Loopback only: the metrics endpoint is not reachable from other pods.
    assert enabled["service"]["telemetry"] == {
        "logs": {"encoding": "json"},
        "metrics": {"level": "normal", "readers": [
            {"pull": {"exporter": {"prometheus": {"host": "127.0.0.1", "port": 8888}}}},
        ]},
    }
    assert enabled["processors"]["resource/self"]["attributes"] == [
        {"key": "service.name", "value": "signoz-otel-collector", "action": "upsert"},
        {"key": "deployment.environment", "value": "${env:ORISO_DEPLOYMENT_ENVIRONMENT}", "action": "upsert"},
        {"key": "k8s.cluster.name", "value": "oriso-dev", "action": "upsert"},
    ]
    assert enabled["processors"]["transform/self"]["metric_statements"] == [
        {"context": "metric", "statements": ['replace_pattern(name, "_total$", "")']},
    ]
    pipelines = enabled["service"]["pipelines"]
    assert pipelines["metrics/self"] == {
        "receivers": ["prometheus/self"],
        "processors": ["memory_limiter", "resource/self", "transform/self", "batch"],
        "exporters": ["metadataexporter", "signozclickhousemetrics"],
    }
    # Nothing else in the collector changes.
    assert {name: p for name, p in pipelines.items() if name != "metrics/self"} == disabled["service"]["pipelines"]

    assert "prometheus/self" not in disabled["receivers"]
    assert not {"resource/self", "transform/self"} & set(disabled["processors"])
    assert "metrics" not in disabled["service"]["telemetry"]

    # Off unless an environment opts in.
    defaults = yaml.safe_load(open(os.path.join(os.path.dirname(__file__), "..", "values.yaml.default"), encoding="utf-8"))
    assert defaults["signoz"]["otelCollector"]["selfTelemetry"] == {"enabled": False}

    error = render_dev_fails({"signoz": {"otelCollector": {"selfTelemetry": {"enabled": "true"}}}})
    assert "otelCollector.selfTelemetry.enabled must be a boolean" in error
    for name in ("", "Oriso Dev"):
        error = render_dev_fails({"signoz": {"clusterName": name}})
        assert "otelCollector.selfTelemetry requires signoz.clusterName" in error

    overlay = private_values()
    overlay["signoz"]["clusterName"] = "oriso-prod"
    overlay["signoz"]["otelCollector"]["selfTelemetry"] = {"enabled": True}
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
        yaml.safe_dump(overlay, handle)
    try:
        render("values-prod.yaml", handle.name)
    except AssertionError as error:
        assert "selfTelemetry is not available with otelCollector.privateOtlp" in str(error)
    else:
        raise AssertionError("private OTLP rendered with selfTelemetry on")
    finally:
        os.unlink(handle.name)

    print("PASS: SigNoz collector self-telemetry render contract")


if __name__ == "__main__":
    main()
