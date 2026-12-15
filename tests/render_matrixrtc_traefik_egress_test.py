#!/usr/bin/env python3
"""Render contract: with Traefik, the MatrixRTC services may reach Traefik's websecure pod port.

Both services check callers against https://<domain>/_matrix/federation/v1/openid/userinfo.
NetworkPolicy is evaluated after Service DNAT, so with Traefik the port is websecure (8443),
not 443. With 443 only, Dev refused the check after the Traefik switch and every call
failed with 503 ("Call service unavailable").
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from render_media_lifecycle_test import ENABLED, find, render  # noqa: E402

POLICIES = ("matrixrtc-auth-policy-gateway", "matrixrtc-authorization-service")
TRAEFIK = {"traefik.enabled": "true"}


def traefik_rules(docs, name):
    return [
        rule for rule in find(docs, "NetworkPolicy", name)["spec"]["egress"]
        for peer in rule.get("to", [])
        if peer.get("podSelector", {}).get("matchLabels") == {"app.kubernetes.io/name": "traefik"}
    ]


class MatrixrtcTraefikEgressTest(unittest.TestCase):
    def test_traefik_websecure_port_is_allowed_for_both_services(self):
        docs = render({**ENABLED, **TRAEFIK})
        for name in POLICIES:
            rules = traefik_rules(docs, name)
            self.assertEqual(len(rules), 1, name)
            self.assertEqual(rules[0]["ports"], [{"protocol": "TCP", "port": 8443}], name)
            namespaces = rules[0]["to"][0]["namespaceSelector"]["matchExpressions"][0]["values"]
            self.assertIn("traefik", namespaces, name)

    def test_port_follows_values(self):
        docs = render({**ENABLED, **TRAEFIK, "traefik.controller.websecurePort": "9443"})
        for name in POLICIES:
            self.assertEqual(traefik_rules(docs, name)[0]["ports"][0]["port"], 9443, name)

    def test_no_traefik_rule_without_traefik(self):
        docs = render(ENABLED)
        for name in POLICIES:
            self.assertEqual(traefik_rules(docs, name), [], name)


if __name__ == "__main__":
    unittest.main()
