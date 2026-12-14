#!/usr/bin/env python3
"""Public ingresses route only the Matrix client API and /_synapse/client to Synapse."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CLOSED = ("/_synapse", "/_synapse/admin", "/_synapse/admin/v1/server_version", "/_synapse/metrics")


def render(*extra: str) -> list[dict]:
    result = subprocess.run(
        [
            "helm", "template", "synapse-routes", str(ROOT),
            "-f", str(ROOT / "values.yaml.default"),
            "-f", str(ROOT / "tests/fixtures/values-render-domain.yaml"),
            "-f", str(ROOT / "tests/fixtures/values-public-entry-render.yaml"),
            *extra,
        ],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def check_path_rule(snippet: str) -> None:
    """nginx proxies the original path, so the edge must also refuse it there."""
    rule = re.search(r'if \(\$request_uri ~\* "([^"]+)"\) \{ return 404; \}', snippet)
    assert rule, f"missing original-path rule: {snippet!r}"
    for uri in (*CLOSED[1:], "//_synapse/admin", "/_SYNAPSE/admin", "/_synapse/clientx"):
        assert re.match(rule[1], uri, re.I), f"{uri} must be refused"
    for uri in ("/", "/_matrix/client/versions", "/_synapse/client", "/_synapse/client?a=b", "/_synapse/client/oidc/callback"):
        assert not re.match(rule[1], uri, re.I), f"{uri} must not be refused"


def main() -> None:
    documents = render("--set", "nginxController.enabled=true")
    by_name = {(d["kind"], d["metadata"]["name"]): d for d in documents}
    ingress = by_name["Ingress", "matrix-client-ingress"]
    check_path_rule(ingress["metadata"]["annotations"]["nginx.ingress.kubernetes.io/server-snippet"])
    switched = render("--set", "nginxController.enabled=true", "--set", "matrix.routeServerDiscoveryViaSynapse=true")
    for rendered in (documents, switched):
        controller = next(
            d for d in rendered if (d["kind"], d["metadata"]["name"]) == ("ConfigMap", "ingress-nginx-controller")
        )
        check_path_rule(controller["data"]["server-snippet"])
    paths = [
        (ingress["metadata"]["name"], path["path"])
        for ingress in documents
        if ingress["kind"] == "Ingress"
        for rule in ingress["spec"]["rules"]
        for path in rule["http"]["paths"]
        if path["backend"]["service"]["name"] == "matrix-synapse"
    ]
    # ingress-nginx matches every path on a use-regex host as a case-insensitive prefix regex.
    for uri in CLOSED:
        hits = [entry for entry in paths if re.match(entry[1], uri, re.I)]
        assert not hits, f"{uri} must not be routed to Synapse: {hits}"
    for uri in ("/_matrix/client/versions", "/_synapse/client/oidc/callback"):
        assert any(re.match(path, uri, re.I) for _, path in paths), f"{uri} must stay routed"
    print("PASS: Synapse public routes")


if __name__ == "__main__":
    main()
