"""Namespace default-deny egress (Helm#756): chart pods keep the peers they need, nothing more."""

import unittest

from test_namespace_ingress_policy import ADDON, MATRIXRTC_POLICIES, NAMESPACE, pods, policies, render, selects


NODES = "10.0.0.0/16"
TRAEFIK_ON = (
    "--set", "traefik.enabled=true",
    "--set", "signoz.orisoIngress.prepareRouteGateway=true",
    "--set-string", "traefik.controller.namespace=traefik",
)
ENABLED = (
    *TRAEFIK_ON,
    "--set", "networkPolicies.namespaceEgress.enabled=true",
    "--set", f"networkPolicies.namespaceEgress.nodeCidrs={{{NODES}}}",
)
TRAEFIK = {"app.kubernetes.io/name": "traefik"}
DNS = {"k8s-app": "kube-dns"}
PRIVATE = {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"}


def egress_policies(documents):
    return {name: p for name, p in policies(documents).items() if "Egress" in p["spec"].get("policyTypes", [])}


def peer_matches(peer, labels, namespace, ip):
    if "ipBlock" in peer:
        return ip is not None and peer["ipBlock"]["cidr"] == ip[0] and ip[1] not in peer["ipBlock"].get("except", [])
    if ip is not None:
        return False
    if "namespaceSelector" in peer:
        if not selects(peer["namespaceSelector"], {"kubernetes.io/metadata.name": namespace}):
            return False
    elif namespace != NAMESPACE:
        return False
    return selects(peer.get("podSelector") or {}, labels)


def may_connect(all_policies, source, port, labels=None, namespace=NAMESPACE, ip=None):
    """True when an egress policy selecting `source` allows the destination.

    `ip` is (cidr the rule must name, a range that must not be excepted)."""
    for policy in all_policies.values():
        if not selects(policy["spec"]["podSelector"], source):
            continue
        for rule in policy["spec"].get("egress") or []:
            ports = [p.get("port") for p in rule.get("ports", [])]
            if ports and port not in ports:
                continue
            if not rule.get("to") or any(peer_matches(peer, labels or {}, namespace, ip) for peer in rule["to"]):
                return True
    return False


class NamespaceEgressPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        documents = render(*ADDON, *ENABLED)
        cls.policies = egress_policies(documents)
        rendered = pods(documents)
        cls.pods = {name: labels for name, (labels, _, host_network) in rendered.items() if not host_network}
        cls.all_pods = [labels for labels, _, _ in rendered.values()]
        cls.baseline = policies(render(*ADDON, *TRAEFIK_ON))

    def test_off_by_default(self):
        for documents in (render(dev=False), render(*ADDON)):
            self.assertEqual(set(egress_policies(documents)), set(MATRIXRTC_POLICIES))

    def test_rejects_bad_settings(self):
        with self.assertRaisesRegex(AssertionError, "namespaceEgress.enabled must be a boolean"):
            render("--set-string", "networkPolicies.namespaceEgress.enabled=true")
        with self.assertRaisesRegex(AssertionError, "namespaceEgress.nodeCidrs must list"):
            render("--set", "networkPolicies.namespaceEgress.enabled=true")

    def test_denies_by_default_for_the_whole_namespace(self):
        self.assertEqual(self.policies["namespace-default-deny-egress"]["spec"], {"podSelector": {}, "policyTypes": ["Egress"]})

    def test_base_policy_leaves_matrixrtc_pods_alone(self):
        base = self.policies["namespace-egress"]["spec"]["podSelector"]
        for workload, labels in self.pods.items():
            with self.subTest(workload=workload):
                self.assertEqual(selects(base, labels), labels.get("app") not in MATRIXRTC_POLICIES)
        for name in MATRIXRTC_POLICIES:
            self.assertEqual(self.policies[name], self.baseline[name])

    def test_every_pod_keeps_dns_namespace_controller_and_api(self):
        for workload, labels in self.pods.items():
            if labels.get("app") in MATRIXRTC_POLICIES:
                continue
            with self.subTest(workload=workload):
                self.assertTrue(may_connect(self.policies, labels, 53, DNS, namespace="kube-system"))
                self.assertTrue(may_connect(self.policies, labels, 3306, {"app": "mariadb"}))
                self.assertTrue(may_connect(self.policies, labels, 8443, TRAEFIK, namespace="traefik"))
                self.assertTrue(may_connect(self.policies, labels, 6443, ip=(NODES, NODES)))
                self.assertFalse(may_connect(self.policies, labels, 8080, {"app": "x"}, namespace="other"))
                if labels.get("app.kubernetes.io/component") != "otel-agent":
                    self.assertFalse(may_connect(self.policies, labels, 10250, ip=(NODES, NODES)))

    def test_kubelet_only_for_the_node_agent(self):
        [agent] = [labels for name, labels in self.pods.items() if labels.get("app.kubernetes.io/component") == "otel-agent"]
        self.assertTrue(may_connect(self.policies, agent, 10250, ip=(NODES, NODES)))

    def test_cluster_collector_scrapes_external_cert_manager(self):
        # values-dev.yaml: externalCertManagerNamespace=cert-manager, appMetrics=true (Helm#757 review).
        cert_manager = {"app.kubernetes.io/name": "cert-manager", "app.kubernetes.io/component": "controller"}
        [collector] = [labels for labels in self.pods.values() if labels.get("app.kubernetes.io/component") == "otel-deployment"]
        self.assertTrue(may_connect(self.policies, collector, "http-metrics", cert_manager, namespace="cert-manager"))
        self.assertFalse(may_connect(self.policies, collector, 9443, cert_manager, namespace="cert-manager"))
        for workload, labels in self.pods.items():
            if labels != collector:
                with self.subTest(workload=workload):
                    self.assertFalse(may_connect(self.policies, labels, "http-metrics", cert_manager, namespace="cert-manager"))
        unset = egress_policies(render(*ADDON, *ENABLED, "--set-string", "global.observability.externalCertManagerNamespace="))
        self.assertNotIn("signoz-cluster-collector-cert-manager-egress", unset)

    def test_internet_only_for_listed_pods_and_never_private_ranges(self):
        internet = {name: p for name, p in self.policies.items() if name.startswith("internet-egress-")}
        self.assertTrue(internet)
        for name, policy in internet.items():
            with self.subTest(policy=name):
                [rule] = policy["spec"]["egress"]
                [peer] = rule["to"]
                self.assertEqual(peer["ipBlock"]["cidr"], "0.0.0.0/0")
                self.assertEqual(set(peer["ipBlock"]["except"]), PRIVATE)
                # A listed label set that matches no rendered pod is a stale entry.
                self.assertTrue(any(selects(policy["spec"]["podSelector"], labels) for labels in self.all_pods))
        for workload in ("frontend", "admin", "mariadb", "redis", "element-call"):
            with self.subTest(workload=workload):
                self.assertFalse(may_connect(self.policies, self.pods[workload], 443, ip=("0.0.0.0/0", "8.8.8.8")))

    def test_entries_can_be_dropped_and_rules_added(self):
        rendered = egress_policies(render(*ADDON, *ENABLED,
                                          "--set", "networkPolicies.namespaceEgress.internetPods.keycloak=null",
                                          "--set", "networkPolicies.namespaceEgress.extraEgress[0].ports[0].port=9999"))
        self.assertNotIn("internet-egress-keycloak", rendered)
        self.assertIn({"ports": [{"port": 9999}]}, rendered["namespace-egress"]["spec"]["egress"])

    def test_clickhouse_in_another_namespace_stays_reachable(self):
        rendered = egress_policies(render(*ADDON, *ENABLED, "--set", "networkPolicies.clickhouseIngress.enabled=false",
                                          "--set-string", "signoz.clickhouse.namespace=telemetry"))
        collector = {"app.kubernetes.io/name": "signoz"}
        self.assertTrue(may_connect(rendered, collector, 9000, {"any": "pod"}, namespace="telemetry"))
        self.assertFalse(may_connect(self.policies, collector, 9000, {"any": "pod"}, namespace="telemetry"))


if __name__ == "__main__":
    unittest.main()
