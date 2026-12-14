#!/usr/bin/env python3
"""Render the real chart with every snippet migration on and snippet annotations disabled.

Also renders the checked-in Pre-Dev and Prod stacks, which switch both on for the
bundled controller (ORISO-Helm#536, Frank's decision of 10 Dec 2026).
"""

import re

from render_signoz_dev_observability_test import by_key, render

SNIPPET = re.compile(r"^nginx\.ingress\.kubernetes\.io/[a-z-]+-snippet$")
SHUTDOWN = ("--set", "nginxController.disableSnippetAnnotations=true")
MIGRATIONS = (
    "nginxController.useStandardRoutePolicies",
    "matrix.routeServerDiscoveryViaSynapse",
    "signoz.orisoIngress.useRouteGateway",
)
# Turn on every optional route that rendered a snippet before the migration.
FEATURES = (
    "--set", "nginxController.enabled=true",
    "--set", "nginxController.scopeToReleaseNamespace=true",
    "--set", "mediaScanner.enabled=true",
    "--set", "mediaScanner.blockDirectMediaAccess=true",
    "--set-string", "mediaScanner.requestSecret.existingSecret=media-scanner-request",
    "--set", "global.observability.webVitals.enabled=true",
    "--set", "signoz.otelCollector.ports.otlp-rum.enabled=true",
    "--set", "healthDashboard.enabled=true",
    # Prepares the gateway only; useRouteGateway is the switch that moves the routes.
    "--set", "signoz.orisoIngress.prepareRouteGateway=true",
)


def settings(skip=None):
    args = list(FEATURES)
    for key in MIGRATIONS:
        args += ["--set", f"{key}={str(key != skip).lower()}"]
    return tuple(args)


# The deployed stacks, layered as their deploy commands do.
ENVIRONMENTS = {
    "Pre-Dev": ("values-dev.yaml", "values-pre-dev.yaml"),
    "Prod": ("values-prod.yaml",),
}
SCOPED_ACCOUNT = "ingress-nginx-scoped"
HSTS = {
    "hsts": "true",
    "hsts-max-age": "31536000",
    "hsts-include-subdomains": "true",
    "hsts-preload": "false",
}


def snippet_ingresses(docs):
    return sorted(
        doc["metadata"]["name"]
        for (kind, _), doc in docs.items()
        if kind == "Ingress"
        for key in (doc["metadata"].get("annotations") or {})
        if SNIPPET.match(key)
    )


def cluster_secret_grants(docs):
    """ClusterRoles that let any subject read Secrets cluster-wide.

    A binding to a ClusterRole the chart does not render (cluster-admin, edit, ...)
    or to an aggregated one cannot be checked from its rules, so it counts too.
    """
    roles = {name: doc for (kind, name), doc in docs.items() if kind == "ClusterRole"}
    unchecked = {
        doc["roleRef"]["name"]
        for (kind, _), doc in docs.items()
        if kind == "ClusterRoleBinding"
        and (doc["roleRef"]["name"] not in roles or roles[doc["roleRef"]["name"]].get("aggregationRule"))
    }
    return sorted(unchecked | {
        name
        for name, doc in roles.items()
        for rule in doc.get("rules") or []
        if {"", "*"} & set(rule.get("apiGroups") or [])
        and {"secrets", "*"} & set(rule.get("resources") or [])
        and {"get", "list", "watch", "*"} & set(rule.get("verbs") or [])
    })


def assert_environment(name, overlays):
    docs = by_key(render(*overlays))
    assert not snippet_ingresses(docs), f"{name}: snippet annotations left: {snippet_ingresses(docs)}"
    # The scoped controller serves only the release namespace.
    elsewhere = sorted(
        f"{doc['metadata']['namespace']}/{key[1]}"
        for key, doc in docs.items()
        if key[0] == "Ingress" and doc["metadata"].get("namespace", "caritas") != "caritas"
    )
    assert not elsewhere, f"{name}: Ingresses the scoped controller would not serve: {elsewhere}"

    controller = docs[("ConfigMap", "ingress-nginx-controller")]["data"]
    assert controller["allow-snippet-annotations"] == "false", name
    assert controller["annotations-risk-level"] == "High", name
    for key, value in HSTS.items():
        assert controller.get(key) == value, f"{name}: {key}={controller.get(key)!r}"

    pod = docs[("Deployment", "ingress-nginx-controller")]["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == SCOPED_ACCOUNT, f"{name}: {pod['serviceAccountName']}"
    args = next(c for c in pod["containers"] if c["name"] == "controller")["args"]
    assert "--watch-namespace=$(POD_NAMESPACE)" in args, f"{name}: controller watches every namespace"

    # No cluster-wide Secret access, and the previous identity is gone.
    assert not cluster_secret_grants(docs), f"{name}: cluster-wide Secret access: {cluster_secret_grants(docs)}"
    assert ("ClusterRoleBinding", "ingress-nginx") not in docs, f"{name}: previous cluster binding still rendered"
    assert ("ServiceAccount", "ingress-nginx") not in docs, f"{name}: previous controller identity still rendered"
    secrets = [
        rule
        for rule in docs[("Role", SCOPED_ACCOUNT)]["rules"]
        if "secrets" in rule.get("resources", [])
    ]
    assert secrets, f"{name}: the scoped Role must still read the release namespace's TLS Secrets"
    assert docs[("RoleBinding", SCOPED_ACCOUNT)]["metadata"]["namespace"] == "caritas", name
    return len([key for key in docs if key[0] == "Ingress"])


def main():
    for name, overlays in ENVIRONMENTS.items():
        count = assert_environment(name, overlays)
        print(f"PASS: {name}: {count} Ingresses without snippets, controller false/High with HSTS, namespace-scoped Secrets")

    docs = by_key(render("values-dev.yaml", helm_args=(*settings(), *SHUTDOWN)))
    ingresses = [doc for (kind, _), doc in docs.items() if kind == "Ingress"]
    assert ingresses, "the activated profile renders no Ingress"
    snippets = sorted(
        doc["metadata"]["name"]
        for doc in ingresses
        for key in (doc["metadata"].get("annotations") or {})
        if SNIPPET.match(key)
    )
    assert not snippets, f"snippet annotations left after the shutdown: {snippets}"
    controller = docs[("ConfigMap", "ingress-nginx-controller")]["data"]
    assert controller["allow-snippet-annotations"] == "false"
    assert controller["annotations-risk-level"] == "High"

    # A migration left off must still stop the shutdown on the real chart.
    for key in MIGRATIONS:
        try:
            render("values-dev.yaml", helm_args=(*settings(skip=key), *SHUTDOWN))
        except AssertionError as error:
            # Only the shutdown guard counts; another validation failing would hide a gap.
            assert "cannot disable ingress snippets" in str(error), f"{key}: {error}"
            continue
        raise AssertionError(f"shutdown rendered although {key} was off")

    print(f"PASS: {len(ingresses)} Ingresses render without snippets; each skipped migration blocks the shutdown")


if __name__ == "__main__":
    main()
