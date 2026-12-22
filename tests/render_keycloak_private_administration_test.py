#!/usr/bin/env python3
"""Check optional public edge restrictions without contacting any deployment."""

import re
from render_keycloak_token_rate_limit_test import selected_ingress
from render_signoz_dev_observability_test import by_key, render
from render_traefik_routes_test import ON, middleware_names, render_fails, routes

FLAG = "global.keycloak.privateAdministration"
NAME = "keycloak-private-administration"
LIMIT = "keycloak-token-rate-limit-ingress"
DENY = "traefik-deny-all"


def check_default():
    for overlays in ((), ("values-dev.yaml",), ("values-prod.yaml",)):
        docs = by_key(render(*overlays))
        assert ("Ingress", NAME) not in docs
    docs = by_key(render(helm_args=ON))
    assert ("IngressRoute", NAME + "-traefik") not in docs
    assert FLAG in render_fails("--set-string", FLAG + "=false")
    assert "master" in render_fails("--set", FLAG + "=true", "--set", "global.keycloak.realm=master")


def check_enabled(limited, traefik):
    args = ("--set", FLAG + "=true", "--set", "global.keycloak.tokenRateLimit.enabled=" + str(limited).lower())
    docs = render(helm_args=args + (ON if traefik else ()))
    index = by_key(docs)
    block = index[("Ingress", NAME)]
    annotations = block["metadata"]["annotations"]
    assert block["spec"]["ingressClassName"] == "nginx"
    assert annotations["nginx.ingress.kubernetes.io/denylist-source-range"] == "0.0.0.0/0,::/0"
    assert annotations["nginx.ingress.kubernetes.io/use-regex"] == "true"
    assert not any(key.endswith("-snippet") for key in annotations)
    main = index[("Ingress", "main-ingress")]["spec"]["rules"][0]
    assert block["spec"]["rules"][0]["host"] == main["host"]
    assert any(p["path"] == "/admin" and p["backend"]["service"]["name"] == "admin"
               for p in main["http"]["paths"])
    assert any(p["path"] == "/auth" and p["backend"]["service"]["name"] == "keycloak"
               for p in main["http"]["paths"])
    ingresses = {name: doc for (kind, name), doc in index.items() if kind == "Ingress"}
    denied = [p["path"] for p in block["spec"]["rules"][0]["http"]["paths"]]
    for path in ("/auth/admin", "/auth/admin/master/console/", "/auth/realms/master",
                 "/auth/realms/master/protocol/openid-connect/token", "/auth/realms/master/account"):
        assert selected_ingress(ingresses, main["host"], path) == NAME, path
    for path in ("/admin/login", "/auth/resources/", "/auth/realms/online-beratung/account",
                 "/auth/realms/online-beratung/protocol/openid-connect/token", "/auth/realms/masterclass/"):
        expected = LIMIT if limited and path.endswith("/token") else "main-ingress"
        assert selected_ingress(ingresses, main["host"], path) == expected, path

    master_token = "/auth/realms/master/protocol/openid-connect/token"
    matches = [p for p in denied if re.match(p, master_token)]
    if limited:
        token = index[("Ingress", LIMIT)]["spec"]["rules"][0]["http"]["paths"][0]["path"]
        assert max(map(len, matches)) > len(token), "NGINX sorts matching regexes by length"
    if not traefik:
        assert ("IngressRoute", NAME + "-traefik") not in index
        return
    blocked = index[("IngressRoute", NAME + "-traefik")]["spec"]["routes"]
    assert len(blocked) == len(denied)
    assert ("Middleware", DENY) in index
    for pattern in denied:
        route, = [r for r in blocked if f"PathRegexp(`(?i)^{pattern}`)" in r["match"]]
        assert DENY in middleware_names(route)
        assert route["services"][0]["name"] == "keycloak"
    # Both POST variants and rate-limit exemptions must have lower priority.
    if limited:
        master_priority = max(r["priority"] for r in blocked if any(p in r["match"] for p in matches))
        public_priorities = [r["priority"] for doc, r in routes(docs)
                             if doc["metadata"]["name"] == LIMIT + "-traefik"]
        assert master_priority > max(public_priorities)


if __name__ == "__main__":
    check_default()
    for limited in (False, True):
        for traefik in (False, True):
            check_enabled(limited, traefik)
    print("PASS: optional private Keycloak administration and public realm routing on both controllers")
