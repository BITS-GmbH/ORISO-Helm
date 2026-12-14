#!/usr/bin/env python3
"""The cluster collector scrapes a cluster-wide Traefik only when asked to (Helm#468)."""

from __future__ import annotations

import sys

from render_ingress_nginx_scrape_test import (
    INGRESS_RECEIVER,
    cluster_config,
    collector_config,
    dev_cluster_docs,
)

TRAEFIK_RECEIVER = "prometheus/oriso-traefik"
TRAEFIK = ("--set-string", "global.observability.externalTraefikNamespace=traefik")


def assert_traefik_scrape(config: dict) -> None:
    job = config["receivers"][TRAEFIK_RECEIVER]["config"]["scrape_configs"][0]
    assert job["job_name"] == "traefik"
    discovery = job["kubernetes_sd_configs"][0]
    assert discovery["role"] == "pod"
    assert discovery["namespaces"]["names"] == ["traefik"]
    keep, address = job["relabel_configs"][:2]
    assert keep["action"] == "keep" and keep["regex"] == "traefik"
    assert address["replacement"] == "$$1:9100", address  # $$ = literal $ for the collector
    assert TRAEFIK_RECEIVER in config["service"]["pipelines"]["metrics/apps"]["receivers"]


def main() -> None:
    # Alone, it still creates the apps pipeline with only this receiver.
    only = cluster_config(*TRAEFIK)
    assert_traefik_scrape(only)
    assert only["service"]["pipelines"]["metrics/apps"]["receivers"] == [TRAEFIK_RECEIVER]

    both = cluster_config(
        "--set", "global.observability.appMetrics=true",
        "--set-string", "global.observability.externalIngressNginxNamespace=ingress-nginx",
        *TRAEFIK,
    )
    assert both["service"]["pipelines"]["metrics/apps"]["receivers"] == [
        "prometheus/oriso-apps", INGRESS_RECEIVER, TRAEFIK_RECEIVER,
    ]

    stock = cluster_config()
    assert TRAEFIK_RECEIVER not in stock["receivers"]
    assert "metrics/apps" not in stock["service"]["pipelines"]

    assert_traefik_scrape(collector_config(dev_cluster_docs()))
    print("PASS: the opt-in Traefik scrape renders only where it is set, and Dev sets it")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, KeyError, StopIteration) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        sys.exit(1)
