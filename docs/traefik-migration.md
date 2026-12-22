# Traefik next to ingress-nginx (ORISO-Helm#667)

ingress-nginx is retired upstream. This chart can render Traefik routes for the
same public host while ingress-nginx keeps serving live traffic. NGINX stays the
default; `traefik.enabled=true` only *adds* `traefik.io/v1alpha1` IngressRoutes
and Middlewares. Which controller receives users is decided outside the chart, by
DNS or the load balancer. Nothing in this change switches traffic.

## How it fits together

- **Controller.** Traefik v3.3 or later with its CRDs, installed and owned by
  the cluster (K3s 1.34 ships Traefik 3.x in `kube-system`; or the upstream Traefik
  Helm chart). The chart does not install a controller.
- **Same host, separate address.** The routes match `global.domainName` and the
  call host `acme<domainName>`, exactly like the NGINX Ingresses. Traefik is reached
  through its own address (separate load-balancer IP, NodePort, or a
  `kubectl port-forward`). Testers point the real host name at that address, so
  Keycloak redirects, cookies, CORS origins and Matrix URLs stay valid.
- **TLS.** The routes reuse the existing `<domain>-tls` Secret. They carry no
  cert-manager annotation, so no second Certificate is created. Renewals keep using
  the NGINX HTTP-01 solver until cutover (`cert-manager.http01IngressClass`).
- **Isolation.** Traefik ignores Ingresses of class `nginx`, and ingress-nginx
  ignores IngressRoutes. Every Traefik resource carries `traefik.routeLabels`
  (default `ingress.oriso.org/controller: traefik`); set the Traefik
  `kubernetesCRD` provider's `labelSelector` to it so only the intended instance
  serves them.
- **NetworkPolicies.** With `traefik.enabled=true` the Traefik pods
  (`traefik.controller.namespace` + `podLabels`) become a peer of the
  `keycloak-ingress`, `application-ingress` (namespace default-deny) and
  `matrixrtc-*` policies, next to the existing ingress-nginx peers. Without it,
  sign-in through Traefik times out on Dev (Keycloak policy) and calls fail at
  `/livekit/jwt`.

## NGINX → Traefik mapping

| NGINX behaviour | Traefik equivalent |
| --- | --- |
| Host-wide regex paths, longest path first, `Exact` first | Explicit route priority: `1000 + 100 × len(path)`; Exact `100000 + …` |
| `ssl-redirect` | `web` entry point route → `redirectScheme` (301 GET / 308 other) |
| Controller HSTS (1 year, subdomains, no preload) | `headers` middleware on every HTTPS route |
| `rewrite-target` | `replacePathRegex`; regexes end in `.*$` where nginx dropped the rest of the URI (`/service/tenant/<id>`) |
| `permanent-redirect` (Element Call host, legacy room links, Storybook) | `redirectRegex` to the fixed URL |
| Permissions-Policy snippet / custom headers | `headers.permissionsPolicy` on the same routes |
| `enable-cors` (UserService, `/livekit/jwt`) | `headers.accessControl*`; preflights are answered at the edge (200 instead of 204). UserService allows only the configured platform origin (HTTPS by default), without cross-origin credentials |
| `limit-rps`/`limit-rpm` × burst multiplier, `limit-whitelist`, 429 | `rateLimit` (average, period, burst = rate × multiplier); exempt CIDRs as a higher-priority `ClientIP` route; Traefik answers 429 |
| `proxy-body-size` (default 1m, Matrix 10m, add-ons 16m, scanner, RUM 32k, E2E 256k) | `buffering.maxRequestBodyBytes` → 413, only on non-GET/HEAD routes so downloads, long polls and WebSockets stream unbuffered |
| `auth-url` (account inactivity gate) + `auth-proxy-set-headers` | `forwardAuth` (GET) forwarding only `Authorization`, `Cookie`, `X-Tenant-Id`, `tenantId` |
| `auth-type: basic` (Storybook, health dashboard, SigNoz E2E) | `basicAuth` reading the same htpasswd Secret |
| `denylist-source-range: 0.0.0.0/0,::/0` (direct media) | `ipAllowList` that no client matches → 403 |
| `server-snippet` `/_synapse` guard | Only `/_synapse/client` is routed to Synapse; every other `/_synapse/` path is refused (403 instead of nginx's 404) instead of reaching the SPA. Traefik's `sanitizePath` resolves `..` and `//` before routing |
| `server-snippet` static `/.well-known/matrix/server` | Routed to Synapse's discovery listener (port `discovery`, 8802) |
| SigNoz snippets (method, encoding, rewrite) | Routed through the existing SigNoz route gateway |
| `proxy-read/send-timeout` 3600 (SFU), scanner timeouts | Traefik has no backend timeout by default; WebSockets are proxied natively |
| `enable-access-log: false` on the SFU | `observability.accessLogs: false` on the SFU route |

## Private Keycloak administration

Leave `global.keycloak.privateAdministration` off until operators have a
separate, tested route to Keycloak through a private network or VPN. This
setting does not provision that route. Verify operator sign-in, emergency
access, service accounts, provisioning and account recovery through the
private route first. Check how services resolve the configured Keycloak
hostname. Services that reach the admin API through the public controller
will lose access when the setting is enabled.

When enabled, both public controllers refuse Keycloak administration and
the master realm. The restriction takes precedence over token rate limits
and their exemptions. The app realm, its browser sign-in, sign-out and
the ORISO Admin application keep their existing routes. Keep the public
issuer unchanged. Verify client and service flows before promotion and
record the controller, release and rollback values. If an operator loses
access, restore the previous chart setting through the private control
plane and confirm access again. Review any separately managed gateways.

## Prerequisites on the Traefik installation

Configure the entry points to match the NGINX contracts:

- `entryPoints.websecure.transport.respondingTimeouts.readTimeout`: `0` or at
  least the slowest upload (default 60s cuts off large chat uploads).
- `entryPoints.<ep>.http.aliasHeadersStrategy=delete` (or `reject`) on `web` and
  `websecure`. NGINX ignores header names with underscores; Traefik forwards them
  and Spring/CGI backends may read them as the dash header.
- Keep `forwardedHeaders.insecure=false` and no `trustedIPs` unless a trusted
  proxy sits in front, matching NGINX's `use-forwarded-headers: false`.
- Access logs: either off, or drop `ClientHost`, `ClientAddr` and `RequestPath`
  (Traefik logs the query string, which carries magic-link and LiveKit tokens;
  the Dev NGINX log format logs neither client IP nor query).
- `providers.kubernetesCRD.labelSelector=ingress.oriso.org/controller=traefik`.

K3s example (`/var/lib/rancher/k3s/server/manifests/traefik-config.yaml`), giving
Traefik a NodePort so it does not compete with ingress-nginx for 80/443:

```yaml
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: traefik
  namespace: kube-system
spec:
  valuesContent: |-
    service:
      type: NodePort
    ports:
      web:
        nodePort: 30080
      websecure:
        nodePort: 30443
        transport:
          respondingTimeouts:
            readTimeout: 0
    providers:
      kubernetesCRD:
        labelSelector: ingress.oriso.org/controller=traefik
      kubernetesIngress:
        ingressClass: traefik
    additionalArguments:
      - --entryPoints.web.http.aliasHeadersStrategy=delete
      - --entryPoints.websecure.http.aliasHeadersStrategy=delete
    logs:
      access:
        enabled: false
```

## Deploy on Dev for testing (no traffic switch)

1. Upgrade K3s first (#680) and confirm the Traefik CRDs exist:
   `kubectl get crd ingressroutes.traefik.io middlewares.traefik.io`.
2. Apply the Traefik configuration above and wait for the Traefik pod.
3. Prepare the SigNoz route gateway without changing the NGINX routes. In a
   release on its own, set `signoz.orisoIngress.prepareRouteGateway=true` and wait
   for the gateway replicas (docs/signoz-ingress-route-gateway.md).
4. In the next release, add:

   ```yaml
   traefik:
     enabled: true
     controller:
       namespace: kube-system   # where Traefik runs
       podLabels:
         app.kubernetes.io/name: traefik
   ```

   Diff first (`helm diff upgrade …` or `helm template … | kubectl diff -f -`):
   the change must add only `traefik.io` objects and the Traefik peer in the
   NetworkPolicies, and change no Ingress.
5. Verify the NGINX side is unchanged: the normal smoke tests on the public
   address still pass.

### Test through Traefik

Automated comparison, read-only, no credentials, from a machine that reaches
both addresses:

```sh
scripts/traefik_compare.py --domain dev.oriso.org \
  --traefik <node-ip>:30443 --traefik-http-port 30080 \
  --nginx <current-public-ip>:443 --realm online-beratung
```

It checks routing, redirects, HSTS, Permissions-Policy, CORS preflights, the
WebSocket upgrade on `/livekit/sfu`, the media and `/_synapse` restrictions, and
reports every status or header that differs between the two controllers.

Browser test (login, messaging, calls) with the real host name:

```sh
sudo kubectl -n kube-system port-forward svc/traefik 443:443 80:80
# /etc/hosts on the test machine only:
# 127.0.0.1 dev.oriso.org acmedev.oriso.org
```

Confirm in the browser's certificate view or `curl -v` that the connection goes
to 127.0.0.1, then check:

- **Login:** consultant and advice-seeker sign-in, logout, password reset link,
  2FA if enabled. Keycloak pages load (Keycloak NetworkPolicy admits Traefik).
- **Admin:** `/admin` sign-in and one tenant/agency page.
- **Messaging:** open a session, send and receive messages in both directions,
  upload an attachment near 10 MB (accepted) and above it (413), download
  through the media scanner, and confirm a direct
  `/_matrix/media/v3/download/...` request returns 403.
- **Calls:** start a video call; `/livekit/jwt/sfu/get` returns 200 and the
  signaling WebSocket on `/livekit/sfu/rtc` connects (101). Media still flows
  directly to LiveKit over UDP 7882, so only signaling passes Traefik.
  Join from a second account and test screen sharing (Permissions-Policy).
- **Other:** `/health`, `/storybook-admin` (Basic Auth), `/signoz` and the RUM
  POST (Network tab), a legacy `/sessions/<id>/room/` link.

Remove the `/etc/hosts` entries afterwards.

A NetworkPolicy change does not cut connections Traefik already keeps open to
the backends. After changing `traefik.controller.*`, restart Traefik (or wait for
idle keep-alive connections to close) before judging the result.

## Cutover (separate change, after Dev validation)

Not part of this PR. Coordinate Staging with the platform owners.

1. Point DNS or the load balancer for the host and the call host to Traefik.
2. Set `cert-manager.http01IngressClass: traefik` (or the class of the
   cluster-owned issuer) so renewals are solved by Traefik.
3. Keep ingress-nginx and its Ingresses running for at least one renewal cycle.
4. Remove NGINX only in a later release (`nginxController.enabled=false`, and the
   NGINX Ingress templates once the chart no longer needs them).

## Rollback

- **During testing:** set `traefik.enabled=false` and upgrade. Helm deletes all
  IngressRoutes/Middlewares and the Traefik NetworkPolicy peers; NGINX resources
  are untouched. Remove the `HelmChartConfig` (or scale Traefik to 0) if the
  controller itself should go. Remove any test `/etc/hosts` entries.
- **After a cutover:** point DNS or the load balancer back to ingress-nginx (its
  routes were never removed), and set `cert-manager.http01IngressClass` back to
  `nginx`. Keep `traefik.enabled=true` until the cause is understood, so the
  Traefik path stays testable.

## Limitations

The render fails instead of rendering a partial equivalent for:

- `ipAnonymizer.enabled=true`: the anonymizer replaces `X-Real-IP` and
  `X-Forwarded-For` through an ingress-nginx global auth hook. Traefik needs the
  anonymizer to return those headers itself (`forwardAuth.authResponseHeaders`).
- `matrixrtcLifecycle.enabled=true`: the policy gateway reads `X-Original-URI`
  (the signaling URL with `access_token`). Traefik `forwardAuth` sends
  `X-Forwarded-Uri` instead; the gateway must accept it first (ORISO-Livekit).
- SigNoz without `signoz.orisoIngress.prepareRouteGateway=true`.

Other differences:

- Path matching is case-sensitive under Traefik (nginx's host-wide regex made it
  case-insensitive). Rate-limited and blocked paths stay case-insensitive.
  Backends route case-sensitively, so this only turns odd-case URLs into 404s.
- Prefix matching follows Traefik `PathPrefix` (string prefix), like nginx.
- Redirects answer 301 for GET (nginx Storybook redirect used 308).
- Rejected rate-limit, auth and body-size responses come from Traefik, with
  Traefik's bodies; status codes match.
- Non-POST requests to `/signoz-rum` and `/signoz-e2e` reach the gateway and get
  its 404/405/415, as with `useRouteGateway=true` on NGINX.
- `buffering` holds request bodies up to 1 MiB in memory, larger ones on disk
  (`/tmp` must be writable), and it also buffers the response of those non-GET
  requests (small API answers).
- The Dev-only `signoz.oriso.org` alias redirect and the legacy
  `acme-challenge-ingress` stay on NGINX.
- The Traefik health-dashboard route lives in `healthDashboard.namespace` with
  its own HSTS middleware and no body limit.
