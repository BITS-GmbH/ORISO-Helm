# Dev Traefik NetworkPolicies

Dev serves every public route through a cluster-owned Traefik (upstream chart
`traefik/traefik` 43.1.0, release `traefik` in namespace `traefik`, values in
`/root/traefik-values.yaml` on the Dev host). It is not part of the `caritas`
release, so the chart's NetworkPolicies do not cover it. This runbook is the
policy record for that namespace
([Helm #756](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/756)).
The owner of the Traefik installation applies it.

## What Traefik needs

| Direction | Peer | Port | Why |
| --- | --- | --- | --- |
| in | anyone | 8000 `web`, 8443 `websecure` | Load balancer (`externalTrafficPolicy: Local` keeps client addresses) and in-cluster calls to the public URL |
| in | SigNoz cluster collector in `caritas` | 9100 `metrics` | Traefik scrape (Helm #742) |
| in | own node (kubelet) | 8080 `traefik` | `/ping` probes. kube-router always admits traffic from the pod's own node, so no rule is needed |
| out | `kube-system` `k8s-app=kube-dns` | 53 UDP/TCP | DNS |
| out | every pod in `caritas` | any | Backends. The providers watch only `caritas` |
| out | Kubernetes API (after DNAT) | 6443 | Kubernetes CRD and Ingress providers |
| out | node subnet `10.0.0.0/24` | 7880 | LiveKit (`/livekit/sfu`). It runs on the host network, so its endpoint is a node address, not a pod in `caritas` |

Nothing else. The dashboard (`traefik` entry point, 8080) stays unreachable from
other pods. With egress closed, Traefik's version check (`checkNewVersion`, on by
default) can't reach the internet, so the values below turn it off.

Read the API server address before applying:

```sh
kubectl get endpointslice -n default -l kubernetes.io/service-name=kubernetes \
  -o jsonpath='{.items[*].endpoints[*].addresses}'
```

On Dev (16 Dec 2026) it is `10.0.0.2`. If the control plane gets more servers,
list each one, or use the node subnet.

## Secret access

The chart's default ClusterRole lets Traefik read Secrets in every namespace.
`rbac.namespaced: true` replaces it with Roles in `traefik` and the provider
namespaces (`caritas`) only, the same scope as the ingress-nginx controller had
([Helm #536](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/536)).
It also sets `disableClusterScopeResources` on both providers, so Traefik no
longer reads IngressClasses or Nodes. That is fine on Dev: every route Traefik
serves is an `IngressRoute` in `caritas`, and the Ingress provider's
`publishedService` is off. Per the upstream chart, IngressClass objects,
NodePortLB and the Gateway provider can't be used in this mode.

Applied on Dev on 16 Dec 2026 (release revision 4):

```yaml
rbac:
  namespaced: true
```

Check: `kubectl auth can-i list secrets -n kube-system
--as=system:serviceaccount:traefik:traefik` → `no`; `-n caritas` → `yes`;
`kubectl get clusterrole traefik-traefik` → NotFound. Roll back with
`rbac.namespaced: false` and the same `helm upgrade`.

## Values to add to `/root/traefik-values.yaml`

```yaml
global:
  checkNewVersion: false

extraObjects:
  - apiVersion: networking.k8s.io/v1
    kind: NetworkPolicy
    metadata:
      name: traefik-default-deny
      namespace: traefik
    spec:
      podSelector: {}
      policyTypes: [Ingress, Egress]
  - apiVersion: networking.k8s.io/v1
    kind: NetworkPolicy
    metadata:
      name: traefik
      namespace: traefik
    spec:
      podSelector:
        matchLabels:
          app.kubernetes.io/name: traefik
          app.kubernetes.io/instance: traefik-traefik
      policyTypes: [Ingress, Egress]
      ingress:
        - ports:
            - {protocol: TCP, port: 8000}
            - {protocol: TCP, port: 8443}
        - from:
            - namespaceSelector:
                matchLabels:
                  kubernetes.io/metadata.name: caritas
              podSelector:
                matchLabels:
                  app.kubernetes.io/name: k8s-infra
                  app.kubernetes.io/component: otel-deployment
          ports:
            - {protocol: TCP, port: 9100}
      egress:
        - to:
            - namespaceSelector:
                matchLabels:
                  kubernetes.io/metadata.name: kube-system
              podSelector:
                matchLabels:
                  k8s-app: kube-dns
          ports:
            - {protocol: UDP, port: 53}
            - {protocol: TCP, port: 53}
        - to:
            - namespaceSelector:
                matchLabels:
                  kubernetes.io/metadata.name: caritas
        - to:
            - ipBlock:
                cidr: 10.0.0.2/32
          ports:
            - {protocol: TCP, port: 6443}
        # LiveKit runs on the host network: its endpoint is a node address.
        - to:
            - ipBlock:
                cidr: 10.0.0.0/24
          ports:
            - {protocol: TCP, port: 7880}
```

If the `caritas` release later moves its SigNoz collector or Traefik routes to
another namespace, add that namespace here first. The same goes for any other
backend on the host network: find them with
`kubectl -n caritas get endpointslices | grep 10.0.0.`.

Applied on Dev on 18 Dec 2026 (release revision 7). Revision 5, without the
LiveKit rule, broke calls (`/livekit/sfu` could not reach LiveKit) and was
rolled back.

## Apply

Back up the values file and the current release, then upgrade with the same
chart version:

```sh
cp /root/traefik-values.yaml /root/traefik-values.yaml.bak-756-$(date -u +%Y%m%dT%H%M%SZ)
helm -n traefik get values traefik -o yaml > /root/traefik-release-values.bak-756-$(date -u +%Y%m%dT%H%M%SZ).yaml
helm upgrade traefik traefik --repo https://traefik.github.io/charts --version 43.1.0 -n traefik -f /root/traefik-values.yaml
kubectl -n traefik rollout status deployment/traefik
```

The `global` change restarts the pods (rolling, 2 replicas). The policies alone
do not.

## Verify

1. Both Traefik pods are Ready (the probes pass).
2. Public routes: `https://dev.oriso.org/` 200; login; chat; a 1:1 call
   (`/livekit/jwt`, `/livekit/sfu`); admin; `/signoz`.
3. Calls from inside `caritas` to the public URL still work (Keycloak token
   checks, MatrixRTC userinfo): sign-in and the call test above cover them.
4. SigNoz still receives Traefik metrics (`traefik_*` series in the last
   5 minutes).
5. From a throwaway pod in `default`: the pod IP on 8443 answers; on 9100 and
   8080 it times out.
6. From a Traefik pod (`kubectl -n traefik debug` with a shell image, or
   `wget` if present): `https://1.1.1.1` times out. A throwaway pod with the
   Traefik labels works too, but wait about 20 seconds after it starts: the
   policy is applied to a new pod only after a short delay. LiveKit
   (`http://10.0.0.4:7880`) must answer.
7. Watch the per-pod REJECT counter on the Traefik nodes during the checks
   (NFLOG "DROP" lines are not drops; see Helm #538).

## Roll back

```sh
kubectl -n traefik delete networkpolicy traefik-default-deny traefik
```

Then remove `extraObjects` from the values file (or restore the backup) and run
the same `helm upgrade`, so the next upgrade does not recreate them.
