#!/usr/bin/env python3
"""Render contract for the opt-in Traefik routes (ORISO-Helm#667, docs/traefik-migration.md).

- Off by default: no traefik.io resource, and every NGINX route stays as it is.
- On: the NGINX Ingresses are unchanged (both controllers side by side) and the
  Traefik routes reproduce their ordering, rewrites, limits, auth and blocks.
- Every referenced Middleware exists in the route's namespace.
- The Keycloak, application and MatrixRTC NetworkPolicies admit the Traefik pods.
- Settings without a faithful Traefik equivalent fail the render.
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from render_signoz_dev_observability_test import CHART_DIR, by_key, render  # noqa: E402

TRAEFIK = "traefik.io/v1alpha1"
ON = ("--set", "traefik.enabled=true", "--set", "signoz.orisoIngress.prepareRouteGateway=true")
FEATURES = (
    "--set", "mediaScanner.enabled=true",
    "--set", "mediaScanner.requestSecret.existingSecret=media-scanner-request-secret",
    "--set", "global.accountInactivity.accessGateEnabled=true",
    "--set", "global.keycloak.tokenRateLimit.enabled=true",
    "--set-string", "global.keycloak.serviceTechUserId=00000000-0000-4000-8000-000000000000",
)
TRAEFIK_PEER = {"app.kubernetes.io/name": "traefik"}
LIFECYCLE = {
    "matrixrtcLifecycle.enabled": "true",
    "matrixrtcLifecycle.existingSecret.name": "test-media-lifecycle",
    "matrixrtcLifecycle.livekit.existingConfigSecret.name": "test-livekit-lifecycle",
    "matrixrtcLifecycle.livekit.nodeIp": "203.0.113.10",
    "matrixrtcLifecycle.livekit.nodeHostname": "sfu-node-1",
    "matrixrtcLifecycle.tokenRevision": "initial",
}


def traefik_docs(docs):
    return [doc for doc in docs if doc.get("apiVersion") == TRAEFIK]


def routes(docs):
    """(ingressroute, route) pairs of every IngressRoute."""
    return [
        (doc, route)
        for doc in docs if doc["kind"] == "IngressRoute"
        for route in doc["spec"]["routes"]
    ]


def find_route(docs, fragment, body=False):
    matches = [
        route for doc, route in routes(docs)
        if doc["spec"]["entryPoints"] != ["web"] and fragment in route["match"] and ("!Method(`GET`)" in route["match"]) == body
    ]
    assert len(matches) == 1, (fragment, [r["match"] for r in matches])
    return matches[0]


def middleware_names(route):
    return [m["name"] for m in route.get("middlewares", [])]


def render_fails(*args):
    command = ["helm", "template", "caritas", CHART_DIR, "--namespace", "caritas"]
    for values in ("values.yaml.default", "tests/fixtures/values-render-domain.yaml",
                   "secrets.yaml.default", "tests/fixtures/render-required-secrets.yaml"):
        command += ["-f", os.path.join(CHART_DIR, values)]
    command += ["--set-string", "global.secrets.redisdefaultPass=test-redis-password",
                "--set-string", "global.emailLegalOrganisationName=ORISO", *args]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode != 0, f"render unexpectedly passed: {args}"
    return result.stderr


def peers(policy):
    rules = policy["spec"].get("ingress") or []
    return [peer for rule in rules for peer in rule.get("from", [])]


def assert_off_by_default():
    for overlay in ((), ("values-dev.yaml",), ("values-prod.yaml",)):
        docs = render(*overlay)
        assert not traefik_docs(docs), overlay
        for doc in docs:
            if doc["kind"] == "NetworkPolicy":
                assert all(p.get("podSelector", {}).get("matchLabels") != TRAEFIK_PEER for p in peers(doc))
        issuer = by_key(docs).get(("ClusterIssuer", "letsencrypt-prod"))
        if issuer:
            assert issuer["spec"]["acme"]["solvers"][0]["http01"]["ingress"]["class"] == "nginx"


def assert_side_by_side(docs_off, docs_on):
    ingresses = lambda docs: {d["metadata"]["name"]: d for d in docs if d["kind"] == "Ingress"}
    assert ingresses(docs_off) == ingresses(docs_on), "enabling Traefik must not change any NGINX Ingress"


def assert_route_contract(docs):
    tdocs = traefik_docs(docs)
    middlewares = {(d["metadata"]["namespace"], d["metadata"]["name"]) for d in tdocs if d["kind"] == "Middleware"}
    for doc, route in routes(tdocs):
        namespace = doc["metadata"]["namespace"]
        assert doc["metadata"]["labels"]["ingress.oriso.org/controller"] == "traefik"
        for name in middleware_names(route):
            assert (namespace, name) in middlewares, (doc["metadata"]["name"], name)
        if doc["spec"]["entryPoints"] == ["websecure"]:
            assert doc["spec"]["tls"]["secretName"] == "dev-oriso-org-tls", doc["metadata"]["name"]
            assert "hsts" in middleware_names(route)[0], route["match"]
        assert "Host(`" in route["match"], route["match"]

    priority = lambda fragment: find_route(tdocs, fragment)["priority"]
    # ingress-nginx orders regex locations by path length; the narrow routes must win.
    assert priority("identity-suggestions") > priority("(users|conversations|useradmin|appointments|matrix)")
    token = [r for _, r in routes(tdocs) if "openid-connect/token" in r["match"] and "!Method" not in r["match"]]
    limited = next(r for r in token if "ClientIP" not in r["match"])
    exempt_route = next(r for r in token if "ClientIP" in r["match"])
    assert limited["priority"] > priority("PathPrefix(`/auth`)")
    assert exempt_route["priority"] > limited["priority"]
    assert priority("login/?") > priority("PathPrefix(`/_matrix`)")
    assert priority("/_matrix/media/v3/download") > priority("PathPrefix(`/_matrix/media_proxy`)") > priority("PathPrefix(`/_matrix`)")
    assert priority("/service/matrix/(.*)") > priority("/sessions/.*/room/?(.*)")
    assert priority("Path(`/signoz`)") > priority("PathPrefix(`/signoz`)")
    assert priority("Path(`/service/tenant/public`)") > priority("/service/tenant/public/(.+)")
    spa = "Host(`dev.oriso.org`) && PathPrefix(`/`)"
    assert priority(spa) == min(r["priority"] for d, r in routes(tdocs) if d["spec"]["entryPoints"] == ["websecure"] and "dev.oriso.org" in r["match"])

    # Rewrites
    rewrites = {d["metadata"]["name"]: d["spec"]["replacePathRegex"] for d in tdocs if d["kind"] == "Middleware" and "replacePathRegex" in d["spec"]}
    assert rewrites["traefik-strip-service"] == {"regex": "^/service/(.*)", "replacement": "/$1"}
    assert rewrites["traefik-rewrite-tenant-id"]["regex"].endswith(".*$"), "nginx rewrite drops the rest of the URI"
    assert rewrites["traefik-rewrite-livekit-sfu"] == {"regex": "^/livekit/sfu/?(.*)$", "replacement": "/$1"}
    assert "traefik-strip-service" in middleware_names(find_route(tdocs, "(agencies|agencyadmin)"))
    assert "traefik-strip-service" not in middleware_names(find_route(tdocs, "PathPrefix(`/service/liveproxy`)"))

    # Uploads: GET/HEAD stream unbuffered, bodies are limited like proxy-body-size.
    upload = find_route(tdocs, "PathPrefix(`/_matrix`)", body=True)
    assert "traefik-max-body-10485760" in middleware_names(upload)
    assert not any("max-body" in m for m in middleware_names(find_route(tdocs, "PathPrefix(`/_matrix`)")))
    sizes = {d["metadata"]["name"]: d["spec"]["buffering"]["maxRequestBodyBytes"] for d in tdocs if d["kind"] == "Middleware" and "buffering" in d["spec"]}
    assert sizes["traefik-max-body-10485760"] == 10485760 and sizes["traefik-max-body-1048576"] == 1048576

    # WebSocket signaling: no buffering for the upgrade, no access log (tokens in the query).
    sfu = find_route(tdocs, "/livekit/sfu/")
    assert sfu["services"] == [{"name": "livekit", "port": 7880}]
    assert sfu["observability"] == {"accessLogs": False}

    # Access restriction, rate limits, authentication, CORS
    assert "traefik-deny-all" in middleware_names(find_route(tdocs, "/_matrix/client/v1/media/download"))
    assert "(?i)" in find_route(tdocs, "login/?")["match"]
    limits = {d["metadata"]["name"]: d["spec"]["rateLimit"] for d in tdocs if d["kind"] == "Middleware" and "rateLimit" in d["spec"]}
    assert limits["traefik-ratelimit-matrix-login"] == {"average": 6, "period": "1m", "burst": 12}
    assert limits["traefik-ratelimit-public-entry"] == {"average": 5, "period": "1s", "burst": 10}
    assert limits["traefik-ratelimit-keycloak-token"] == {"average": 5, "period": "1s", "burst": 25}
    exempt = [r for _, r in routes(tdocs) if "ClientIP(`10.0.0.0/8`)" in r["match"]]
    assert exempt and all("traefik-ratelimit-keycloak-token" not in middleware_names(r) for r in exempt)
    assert "traefik-storybook-auth" in middleware_names(find_route(tdocs, "/storybook-admin/(.*)"))
    assert middleware_names(find_route(tdocs, "identity-suggestions"))[:3] == ["traefik-hsts", "traefik-cors-service", "traefik-ratelimit-public-entry"]

    # /_synapse: only /_synapse/client reaches Synapse; the rest (admin API) is refused, not handed to the SPA.
    synapse_client = find_route(tdocs, "PathPrefix(`/_synapse/client`)")
    synapse_deny = find_route(tdocs, "(?i)^/_synapse/`")
    assert "traefik-deny-all" in middleware_names(synapse_deny)
    assert synapse_client["priority"] > synapse_deny["priority"] > find_route(tdocs, spa)["priority"]

    # Account inactivity gate on every gated API route, never on Keycloak or the SPA.
    gate = next(d for d in tdocs if d["metadata"]["name"] == "traefik-account-inactivity-gate")
    assert gate["spec"]["forwardAuth"]["authRequestHeaders"] == ["Authorization", "Cookie", "X-Tenant-Id", "tenantId"]
    for fragment in ("(agencies|agencyadmin)", "/service/internal", "identity-suggestions", "/service/tenant/([0-9]+)", "PathPrefix(`/service/liveproxy`)"):
        assert "traefik-account-inactivity-gate" in middleware_names(find_route(tdocs, fragment)), fragment
    for fragment in ("PathPrefix(`/auth`)", spa, "/media/(.+)"):
        assert "traefik-account-inactivity-gate" not in middleware_names(find_route(tdocs, fragment)), fragment

    # Redirects and the call host
    http = next(d for d in tdocs if d["metadata"]["name"] == "http-redirect-traefik")
    assert http["spec"]["entryPoints"] == ["web"] and "tls" not in http["spec"]
    assert find_route(tdocs, "Host(`acmedev.oriso.org`)")["services"][0]["name"] == "element-call"


def assert_network_policies(docs, namespaces):
    keyed = by_key(docs)
    for name in ("keycloak-ingress", "application-ingress", "matrixrtc-auth-policy-gateway"):
        traefik = [p for p in peers(keyed[("NetworkPolicy", name)]) if p.get("podSelector", {}).get("matchLabels") == TRAEFIK_PEER]
        assert len(traefik) == 1, name
        assert traefik[0]["namespaceSelector"]["matchExpressions"][0]["values"] == namespaces, name


def assert_service_origins(docs, scheme):
    tdocs = traefik_docs(docs)
    # All three UserService routes must use the deployment host on both controllers.
    expected = {"userservice-" + suffix + "-ingress" for suffix in ("rewrite", "public-entry", "error-reports")}
    found = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Ingress" and d["metadata"]["name"] in expected}
    assert found.keys() == expected
    origin = scheme + "://" + found["userservice-rewrite-ingress"]["spec"]["rules"][0]["host"]
    for ingress in found.values():
        annotations = ingress["metadata"]["annotations"]
        assert annotations["nginx.ingress.kubernetes.io/cors-allow-origin"] == origin
        assert annotations["nginx.ingress.kubernetes.io/cors-allow-credentials"] == "false"
    cors = next(d for d in tdocs if d["metadata"]["name"] == "traefik-cors-service")["spec"]["headers"]
    assert cors["accessControlAllowOriginList"] == [origin] and cors["accessControlAllowCredentials"] is False

def main():
    assert_off_by_default()

    dev_features = ("values-dev.yaml",)
    off = render(*dev_features, helm_args=(*FEATURES, "--set", "signoz.orisoIngress.prepareRouteGateway=true"))
    on = render(*dev_features, helm_args=(*FEATURES, *ON, "--set", "networkPolicies.namespaceIngress.enabled=true"))
    off_np = render(*dev_features, helm_args=(*FEATURES, "--set", "signoz.orisoIngress.prepareRouteGateway=true", "--set", "networkPolicies.namespaceIngress.enabled=true"))
    assert_side_by_side(off_np, on)
    assert_route_contract(on)
    assert_service_origins(on, "https")
    assert_service_origins(render(helm_args=(*ON, "--set", "global.enableTls=false")), "http")
    assert_network_policies(on, ["traefik", "caritas"])
    lifecycle_off = [d for d in off if d["kind"] == "IngressRoute"]
    assert not lifecycle_off

    k3s = render(*dev_features, helm_args=(*ON, "--set", "networkPolicies.namespaceIngress.enabled=true", "--set", "traefik.controller.namespace=kube-system"))
    assert_network_policies(k3s, ["kube-system", "caritas"])
    same_ns = render(*dev_features, helm_args=(*ON, "--set", "networkPolicies.namespaceIngress.enabled=true", "--set-string", "traefik.controller.namespace="))
    assert_network_policies(same_ns, ["caritas"])

    issuer = by_key(render(helm_args=("--set-string", "cert-manager.http01IngressClass=traefik")))[("ClusterIssuer", "letsencrypt-prod")]
    assert issuer["spec"]["acme"]["solvers"][0]["http01"]["ingress"]["class"] == "traefik"

    for args, message in (
        (("--set", "traefik.enabled=true", "--set", "ipAnonymizer.enabled=true", "--set-string", "ipAnonymizer.sessionKey=MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="), "ipAnonymizer"),
        (("--set-string", "traefik.enabled=yes"), "traefik.enabled must be a boolean"),
        (("--set", "traefik.enabled=true", *(arg for key, value in LIFECYCLE.items() for arg in ("--set" if value == "true" else "--set-string", f"{key}={value}"))), "X-Original-URI"),
        (("--set", "traefik.enabled=true", "--set-string", "matrix.maxUploadSize=10mb"), "nginx size syntax"),
        (("--set", "traefik.enabled=true", "--set", "signoz.enabled=true"), "prepareRouteGateway"),
        (("--set-string", "cert-manager.http01IngressClass=Bad Class"), "http01IngressClass"),
    ):
        stderr = render_fails(*args)
        assert re.search(re.escape(message), stderr), (message, stderr[-400:])
    print("PASS: Traefik routes are opt-in, mirror the NGINX contracts and are admitted by the NetworkPolicies")


if __name__ == "__main__":
    main()
