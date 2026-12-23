# Dev ingress-nginx controller configuration

ORISO Dev serves every public route through a cluster-owned ingress-nginx
controller (`registry.k8s.io/ingress-nginx/controller:v1.15.1`) in the
`ingress-nginx` namespace. It is not part of the `caritas` Helm release
(`nginxController.enabled: false`), so this runbook is its configuration
record. Reapply all of it when the controller is reinstalled or reconciled.
[Dev ingress HTTP/2 mitigation](dev-ingress-http2.md) explains the HTTP/2 and
access-log keys. [Helm #536](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/536)
covers the hardening below, which was applied on 8 Dec 2026.

## ConfigMap `ingress-nginx/ingress-nginx-controller`

```yaml
data:
  use-http2: "false"
  log-format-upstream: '[$time_local] "$request_method $uri $server_protocol" $status $body_bytes_sent $request_time [$proxy_upstream_name] $upstream_status $req_id'
  # Standard route policies (nginxController.useStandardRoutePolicies).
  global-allowed-response-headers: "Permissions-Policy"
  limit-req-status-code: "429"
  # Same value as the chart's oriso.nginx.synapsePublicPaths (#696): only
  # /_synapse/client is public, checked on the original request URI.
  server-snippet: 'if ($request_uri ~* "^/+_synapse/(?!client(/|\?|$))") { return 404; }'
  # Snippet shutdown (docs/ingress-snippet-shutdown.md).
  allow-snippet-annotations: "false"
  annotations-risk-level: "High"
```

The controller watches only `caritas` (see below), so it does not watch this
ConfigMap. It reads the ConfigMap once at startup. After any change, restart
the controller and verify that each pod loaded it:

```sh
kubectl -n ingress-nginx rollout restart deployment/ingress-nginx-controller
kubectl -n ingress-nginx rollout status deployment/ingress-nginx-controller
```

## Dev HTTPS policy and readback

The settings in [dev-ingress-tls.yaml](dev-ingress-tls.yaml) are a candidate for
the **external Dev controller**. Installing this app chart does not apply them.
The file documents TLS 1.2 and 1.3, the permitted TLS 1.2 suites, disabled session
tickets and a one-year HSTS minimum. TLS 1.3 suites remain under the TLS library's
own policy. Keep a stricter current policy. Avoid reducing an existing HSTS age
or enabling an older protocol to match the example.

Before an operator change, confirm the cluster, TLS termination point, supported
clients and certificate types. Save the current controller settings in the
operator's private rollback record. Reconcile only the selected keys with the
approved configuration. Preserve the access log, HTTP/2 setting, routing rules
and namespace restrictions above. Do not copy the candidate over the ConfigMap.

The following read-only check expects an explicitly selected Dev context. Only
the five policy fields reach the script. It does not read key material.

```sh
kubectl --context "$APPROVED_DEV_CONTEXT" -n ingress-nginx get configmap ingress-nginx-controller -o json \
  | jq '.data | with_entries(select(.key as $k | ["ssl-protocols","ssl-ciphers","ssl-session-tickets","hsts","hsts-max-age"] | index($k)))' \
  | python3 scripts/check_dev_ingress_tls.py
```

A missing explicit value is a request for evidence. Defaults and a different
upstream TLS terminator may give the same result. After the approved rollout,
verify that each serving replica loaded the policy and record its image and
configuration revision. Check the ordinary login, second factor, WebSocket
connection, upload and encrypted call flows with the supported browsers. Keep
the previous working configuration available. Store release evidence privately.
This offline check cannot certify the running connection.

## Namespace scope

The controller serves only Ingresses in `caritas` and reads Secrets there and in
its own namespace. The `caritas` Role has the rules of the chart's scoped Role
(`templates/nginx/scoped-rbac.yaml`). The leader lease stays in
`ingress-nginx`, where the existing `ingress-nginx` Role already grants it.

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: ingress-nginx-external
  namespace: caritas
rules:
  - apiGroups: [""]
    resources: ["configmaps", "endpoints", "pods", "secrets", "services"]
    verbs: ["get", "list", "watch"]
  - apiGroups: ["discovery.k8s.io"]
    resources: ["endpointslices"]
    verbs: ["get", "list", "watch"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["ingresses"]
    verbs: ["get", "list", "watch"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["ingresses/status"]
    verbs: ["update"]
  - apiGroups: [""]
    resources: ["events"]
    verbs: ["create", "patch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ingress-nginx-external
  namespace: caritas
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: ingress-nginx-external}
subjects:
  - {kind: ServiceAccount, name: ingress-nginx, namespace: ingress-nginx}
```

The `ingress-nginx` ClusterRole keeps only what the chart's scoped ClusterRole
grants. The controller exits at startup without `get` on the watched namespace.

```yaml
rules:
  - apiGroups: ["networking.k8s.io"]
    resources: ["ingressclasses"]
    verbs: ["get", "list", "watch"]
  - apiGroups: [""]
    resources: ["namespaces"]
    resourceNames: ["caritas"]
    verbs: ["get"]
```

## Deployment `ingress-nginx/ingress-nginx-controller`

The controller container gets one extra argument:

```yaml
- --watch-namespace=caritas
```

The publish Service uses `externalTrafficPolicy: Local`, so the load balancer
sends traffic only to nodes with a ready local controller pod. A node that
loses its last pod still receives traffic until the load balancer health check
removes it. Two replicas, one per node, and a rollout that adds new pods before
removing old ones keep every node served:

```yaml
spec:
  replicas: 2
  minReadySeconds: 60
  strategy:
    type: RollingUpdate
    rollingUpdate: {maxSurge: 2, maxUnavailable: 0}
  template:
    spec:
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: kubernetes.io/hostname
          whenUnsatisfiable: DoNotSchedule
          # Unschedulable or unreachable nodes do not block a replacement pod.
          nodeTaintsPolicy: Honor
          labelSelector:
            matchLabels:
              app.kubernetes.io/name: ingress-nginx
              app.kubernetes.io/component: controller
              app.kubernetes.io/instance: ingress-nginx
          # Spread each rollout's new pods, independent of the old ones.
          matchLabelKeys: [pod-template-hash]
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: ingress-nginx-controller
  namespace: ingress-nginx
spec:
  maxUnavailable: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: ingress-nginx
      app.kubernetes.io/component: controller
      app.kubernetes.io/instance: ingress-nginx
```

Rate limits (`limit-rps`, `limit-rpm`) apply per controller pod, so each
route accepts about twice its configured rate across both replicas.

## Order for a fresh setup

1. Apply the `caritas` Role and RoleBinding, and add the `namespaces/caritas`
   `get` rule to the ClusterRole. The previous cluster-wide rules can stay for
   now.
2. Roll the Deployment with `--watch-namespace=caritas`. Wait until both new
   pods are ready and the old pods are gone.
3. Reduce the ClusterRole to the two rules above.
4. Apply the ConfigMap keys and restart the controller.

## Verify

```sh
sa=system:serviceaccount:ingress-nginx:ingress-nginx
kubectl auth can-i list secrets -n caritas --as="$sa"      # yes
kubectl auth can-i list secrets -n kube-system --as="$sa"  # no
kubectl auth can-i list secrets -A --as="$sa"              # no
kubectl -n ingress-nginx logs deployment/ingress-nginx-controller | grep -ci forbidden  # 0
```

For each worker, the load balancer NodePort answers HTTPS and the health
check port reports one local endpoint. On the public host, confirm HSTS,
Permissions-Policy, HTTP 429 on a rate-limited route, a 404 for
`/_synapse/admin/v1/server_version`, a 401 for the signed-out Storybook routes,
and the normal App, Admin, Keycloak, Matrix and SigNoz routes. A test Ingress
with a `*-snippet` annotation must be denied by the admission webhook
(`kubectl create --dry-run=server`).

Ingresses outside `caritas` are ignored. `--watch-namespace` takes a single
namespace. A namespace selector makes the controller list resources across the
cluster again, which needs the cluster-wide Secret access this setup removes.
