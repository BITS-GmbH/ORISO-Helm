#!/usr/bin/env python3
"""Route /service/tenant/{id} and its public sub-routes to TenantService intact.

ORISO-TenantService#291: the ingress used to rewrite every
/service/tenant/{id}/... request to /tenant/{id}, so
POST /service/tenant/{id}/smtp-test-deliveries reached the tenant resource
and returned 405. This test renders the chart and replays ingress-nginx's
location match and rewrite for the paths the clients call.
"""

import re

from render_signoz_dev_observability_test import by_key, render

ANNOTATION_PREFIX = "nginx.ingress.kubernetes.io/"
INGRESS_KEY = ("Ingress", "tenantservice-id-ingress")

# Public path -> path TenantService must receive.
ROUTED = {
    "/service/tenant/2": "/tenant/2",
    "/service/tenant/2/": "/tenant/2",
    "/service/tenant/42/smtp-test-deliveries": "/tenant/42/smtp-test-deliveries",
    "/service/tenant/42/smtp-test-deliveries/": "/tenant/42/smtp-test-deliveries",
}
# Never routed here: unknown sub-routes, and the paths other TenantService
# ingresses own.
NOT_ROUTED = (
    "/service/tenant/2/anything",
    "/service/tenant/2/smtp-test-deliveriesX",
    "/service/tenant/2abc",
    "/service/tenant/public/online-beratung",
    "/service/tenant/access",
)
# Cluster-internal TenantService routes (UserService calls them on
# http://tenantservice:8081). No ingress on the host may reach them.
CLUSTER_INTERNAL = (
    "/service/tenant/40/internal/system-email-deliveries",
    "/service/tenant/40/deletion",
)


def nginx_rewrite(path_regex: str, target: str, request_path: str) -> str | None:
    """Mirror ingress-nginx: `location ~* "^<path>"` then `rewrite (?i)<path> <target> break`."""
    match = re.match("^" + path_regex, request_path, re.IGNORECASE)
    if not match:
        return None
    # nginx substitutes an unmatched optional group with an empty string.
    return re.sub(r"\$(\d)", lambda ref: match.group(int(ref.group(1))) or "", target)


def main() -> None:
    documents = by_key(render("values-dev.yaml"))
    ingress = documents[INGRESS_KEY]
    annotations = ingress["metadata"]["annotations"]
    assert annotations[ANNOTATION_PREFIX + "use-regex"] == "true"
    target = annotations[ANNOTATION_PREFIX + "rewrite-target"]
    (path,) = [
        entry
        for rule in ingress["spec"]["rules"]
        for entry in rule["http"]["paths"]
    ]
    assert path["backend"]["service"] == {"name": "tenantservice", "port": {"number": 8081}}
    assert path["pathType"] == "ImplementationSpecific"

    for request_path, expected in ROUTED.items():
        actual = nginx_rewrite(path["path"], target, request_path)
        assert actual == expected, f"{request_path}: expected {expected}, got {actual}"
    for request_path in NOT_ROUTED:
        actual = nginx_rewrite(path["path"], target, request_path)
        assert actual is None, f"{request_path} must not reach TenantService via this ingress, got {actual}"

    # Every TenantService route on the host, treated as an unanchored regex
    # prefix: the widest reading ingress-nginx can give a path once one
    # ingress on the host sets use-regex.
    tenant_paths = [
        entry["path"]
        for (kind, _), document in documents.items()
        if kind == "Ingress"
        for rule in document["spec"].get("rules", [])
        for entry in rule.get("http", {}).get("paths", [])
        if entry["backend"]["service"]["name"] == "tenantservice"
    ]
    assert path["path"] in tenant_paths
    for request_path in CLUSTER_INTERNAL:
        for tenant_path in tenant_paths:
            assert not re.match("^" + tenant_path, request_path, re.IGNORECASE), (
                f"{request_path} reaches TenantService through {tenant_path}"
            )

    print("PASS: /service/tenant/{id} keeps its public sub-routes and hides internal ones")


if __name__ == "__main__":
    main()
