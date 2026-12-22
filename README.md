# ORISO Helm Chart

Helm chart for deploying the [ORISO](https://github.com/OpenResilienceInitiative) online counseling platform on Kubernetes.

The chart covers the full stack: Keycloak, MariaDB, MongoDB, RabbitMQ, Redis, Matrix/Synapse, LiveKit, and all backend/frontend services.

## Getting started

Configuration is split across two files — both are gitignored and must be created locally before deploying.

### 1. Set up your config

Copy the values template and fill in your domain and realm:

```bash
cp values.yaml.default values.yaml
```

Open `values.yaml` and update:

- `global.domainName` — **required**, your public host (no scheme, no path). Every
  public URL and mail link derives from it; empty or a placeholder fails the install
- `global.keycloak.realm` — your Keycloak realm name (appears in several URL fields)
- `matrix.synapseServerName` / `matrixServerName` — your Matrix server name

### 2. Set up your secrets

Copy the secrets template and fill in all credentials:

```bash
cp secrets.yaml.default secrets.yaml
```

Open `secrets.yaml` and replace every `changeme` with a real value. The install
fails while any value still contains `changeme`, and the error names it; the
database, RabbitMQ, Redis, Matrix and Keycloak admin passwords must also be at
least 12 characters (ORISO-Helm#540). Fields to fill in:

- `global.secrets.*Password` / `*Pass` — database and service passwords. Synapse loads its Redis settings, including `global.secrets.redisdefaultPass`, from the mounted credentials Secret.
- `global.secrets.matrixRegistrationSharedSecret` — Matrix shared secret without surrounding whitespace. Synapse reads it from the mounted `matrix-synapse-credentials`. Keep the existing value for the storage migration and coordinate any later rotation with the existing clients.
- `global.keycloak.technicalUser.password` — Keycloak technical user password
- `global.keycloak.serviceTechUserId` (in `values.yaml.default`, not a secret) — Keycloak user id (`sub`) of the `technical` user, rendered as TenantService `TECHNICAL_SERVICE_SUBJECT`. **Required, a UUID, no default.** On an existing realm look up the live id once (admin console, Users > technical > ID). Only a fresh install that imports `realm.json` may use its fixed id `8294c392-e1e0-405b-ac2f-ba3043cbad3e`. The reconcile hook compares it with the realm before changing anything and fails the release on a mismatch.
- `postgres.postgresPassword` — PostgreSQL password, rendered into `matrix-postgres-secret`, not a ConfigMap. The default engine is `sqlite3` to preserve compatibility with existing deployments. For a fresh Matrix database during a planned reset, explicitly set `matrix.database.engine: postgres` in your own `values.yaml`. Existing PostgreSQL installations must retain that override on every upgrade. Empty PostgreSQL storage initializes with UTF-8 and C locale. Follow the [fresh-install or migration instructions](runbooks/matrix-sqlite-to-postgres.md); selecting PostgreSQL neither migrates Matrix data nor deletes application/Keycloak users.
- `global.matrix.matrixAdminUsername` / `matrixAdminPassword` — Matrix admin credentials (must live under `global:` so subcharts can read them)
- `online-counseling-mongodb.*Password` / `*Pass` — MongoDB passwords
- `online-counseling-mariadb.dbRootPassword` — MariaDB root password
- `matrixrtcAuth.membershipReaderPassword` — password for the non-admin MatrixRTC membership reader user that Helm bootstraps in Synapse
- `livekit.api.key` / `livekit.api.secret` — LiveKit API credentials
- `tenantService.springDatasourcePassword` / `springRabbitmqPassword`
- `agencyService.serviceEncryptionAppkey` — AgencyService encryption key (Matrix service-account passwords). **Required** — the chart refuses to render if it is blank, because an empty key silently breaks agency creation. Rotating it invalidates already-stored credentials.
- `userService.serviceEncryptionAppkey` / `identityTechnicalUser*` — `identityTechnicalUser*` is the UserService's service identity (realm user `technical`, realm role `technical` only). **Required.** The former duplicate pair `userService.keycloakTechnical*` is no longer read.
- `global.keycloak.serviceAdminClientId` / `global.secrets.keycloakBackendAdminClientSecret` — the UserService Keycloak admin account (`backend-admin` by default). Its realm role is `otp-config-admin`. The reconciliation hook grants `manage-users`, `view-users`, `query-users`, `view-realm` and `query-clients` in `realm-management`. See the [backend service-client runbook](runbooks/backend-service-clients.md) for preparation, subject pins and rollout checks.
- `global.secrets.keycloakAdminUsername` / `keycloakAdminPassword` — master-realm bootstrap admin, the only break-glass identity (**required**, no chart default: the installer chooses the name, e.g. `bootstrap-admin`; an empty name always fails, and a fresh install refuses `admin`, `realmadmin`, `keycloak`, `root` in any case and the ORISO-realm user name; upgrades keep an existing name). Read by Keycloak only on first start. Use, notice and rotation: `runbooks/keycloak-break-glass.md` (ORISO-Helm#422).

### 3. Install / Upgrade

For the coordinated Matrix-only/Matryoshka cutover, never edit image tags into
`values.yaml`. Frontend, Element Call, UserService, AgencyService, Synapse and
both MatrixRTC authorization images accept only complete
`repository@sha256:<digest>` references.

After the cross-repository release manifest contains reviewed registry
digests, attached security evidence, rotated secrets and the status
`ready-for-predev`, generate and verify the exact Helm overlay:

```bash
./scripts/cutover-release-preflight.py \
  /path/to/ORISO-Matryoshka-Release-Manifest.yaml \
  --output-values /path/to/new-cutover-digests.yaml
```

The command fails closed on `STOP_SHIP` placeholders, zero/wrong digests,
missing PR or security evidence, forbidden legacy render artifacts, or any
rendered image that differs from the manifest. It refuses to overwrite an
existing output file.

Use the verified overlay after the environment values and before secrets:

```bash
helm upgrade --install caritas ./ --namespace caritas --create-namespace \
  --wait-for-jobs --timeout 15m \
  -f values.yaml -f values-dev.yaml \
  -f /path/to/new-cutover-digests.yaml -f secrets.yaml
```

```bash
helm upgrade --install caritas ./ --namespace caritas --create-namespace --wait-for-jobs --timeout 15m \
  -f values.yaml -f values-<env>.yaml -f secrets.yaml
```

`values.yaml` (or the environment overlay `values-<env>.yaml`) must set
`global.domainName`; without it the install fails on purpose.

The first `caritas` is the Helm release name, the second is the Kubernetes namespace. Both can be changed to suit your environment.

### Matrix server discovery rollout

First upgrade with `matrix.routeServerDiscoveryViaSynapse` set to `false`.
After the Synapse pod is Ready, check that `matrix-synapse:8802` serves
`/.well-known/matrix/server` with the public hostname and port 443.
Then enable the setting to move the exact public route to that listener.
The route switch does not restart Synapse. Check the public JSON response and
CORS header after the switch. Client discovery and the existing Matrix API
routes keep their current routing.

Before controller snippets are disabled, setting the option to `false` restores
the legacy Ingress response.

### MatrixRTC / LiveKit runtime Secrets

LiveKit and MatrixRTC auth read their sensitive runtime material from
Kubernetes Secrets rendered by Helm from the ignored environment
`secrets.yaml`. Set these values before installing:

- `matrixrtcAuth.membershipReaderPassword` — password for
  `matrixrtcAuth.membershipReaderUserId`; Helm registers/logs in this Matrix
  user and patches the generated access token into `matrixrtc-auth-secrets`
- `livekit.api.key` / `livekit.api.secret` — shared LiveKit API credentials
- `matrixrtcAuth.redisUrl` — optional external Redis URL; leave blank to use
  the in-chart Redis service and `global.secrets.redisdefaultPass`
- `matrixrtcAuth.membershipToken` — optional manual Matrix access token
  override; leave blank to use the automatic bootstrap job
- `matrixrtcAuth.callPolicyToken` — dedicated high-entropy secret shared only
  by the MatrixRTC policy gateway and UserService; this authenticates the
  cluster-internal fresh tenant-policy lookup

During `helm upgrade --install`, the chart creates `matrixrtc-auth-secrets` and
`livekit-config`, then a `matrixrtc-bootstrap-token` Job waits for Synapse,
creates or reuses the membership reader user, logs in, and patches the real
Matrix access token into `matrixrtc-auth-secrets`. MatrixRTC auth waits for
that token before starting, so LiveKit, MatrixRTC auth, and Element Call can
start without a second bootstrap step.

The gateway resolves every new call/reconnect against UserService before a
LiveKit grant is issued. A tenant permission change therefore affects already
open browser tabs on their next call, reconnect, or rejoin. Policy lookup is
fail-closed; UserService unavailability never falls back to a permissive grant.

### Environment overlays (dev vs prod)

`values.yaml.default` is a **prod-safe baseline** (`springProfilesActive: prod`,
no dummy-data seeding, OTP off). Layer an environment overlay on top instead of
maintaining separate copies:

```bash
# development: seeds dummy data, dev Spring profile, fast test-user login
helm upgrade --install caritas ./ -n caritas --create-namespace \
  -f values.yaml -f values-dev.yaml -f secrets.yaml

# production (what the hoster runs via ArgoCD)
helm upgrade --install caritas ./ -n caritas --create-namespace \
  -f values.yaml -f values-prod.yaml -f secrets.yaml
```

Overlays only change *test friction* and per-environment wiring. **Encryption is
never toggled** — there is no dev "encryption off" mode by design (see
`docs/infrastructure-report-2026-07.md` §7). The one exception is the appointment
field encryption of ADR-042 (`userService.appointmentEncryption.enabled`): a one-way
rollout gate that stays off only until the environment's master key Secret and its
backup exist, and is never switched off afterwards
([runbook](runbooks/appointment-encryption-master-key.md)).

### Agency search and tenant topics

Agency search can load topics for several tenants in one request. The chart
leaves this client off by default. Topic filtering stays on. Use
`agencyService.scopedTopicsEnabled: true` only after all ConsultingTypeService
replicas serve `GET /topic/batch/tenants` and AgencyService supports the scoped
client. Until then, keep the flag unset or `false`. Use a YAML boolean for this
flag. A quoted value fails the render.

| Global multitenancy | Single domain | ConsultingTypeService catalogue | AgencyService scoped URL |
|---|---|---|---|
| Off | Either | Shared | Absent |
| On | On (default) | Shared | Absent |
| On | Off | Per tenant | Only with explicit opt-in |

**Check existing overrides before enabling the client.** The table uses YAML
booleans. A legacy quoted `global.multitenancyWithSingleDomainEnabled: "false"`
keeps the existing shared catalogue on upgrade. Helm treated this non-empty
string as true when selecting the ConsultingTypeService mode. The opt-in rejects
that ambiguous combination.

To use per-tenant catalogues, verify tenant data and the tenant selection of
**all** ConsultingTypeService clients first. Migrate the domain flag to the
unquoted boolean `false` separately. Confirm the effective mode and catalogue
results for two tenants before enabling the new AgencyService client. Keep
the original value when a shared catalogue is intended.

With the client enabled for per-tenant catalogues, `agencyService.scopedTopicsUrl`
sets `CONSULTING_TYPE_SERVICE_SCOPED_API_URL` on AgencyService. The default in
`values.yaml.default` is `http://consultingtypeservice:8080`. Use a trusted Service
in the release namespace. The URL accepts HTTP or HTTPS, a short Service name and
an optional port from 1 to 65535. A dotted hostname would select a tenant subdomain
before the tenant header. The chart rejects such names, credentials and paths on
this client. The existing `CONSULTING_TYPE_SERVICE_API_URL` and both UserService
agency URLs stay unchanged.

Verify a platform administrator's search against two distinct tenant catalogues,
then verify that a tenant administrator still sees only authorized agencies.
To revert the client, turn the opt-in off and let AgencyService roll out
before rolling back ConsultingTypeService. Keep the tenant settings unchanged.
Run `python3 tests/render_agency_scoped_topics_test.py` for the offline wiring
checks with Helm and PyYAML.

### Container resources

Every container, including init containers and Jobs, gets CPU and memory
requests and a memory limit from the chart. Your values file needs no entry.
One exception: the optional SigNoz PostgreSQL (`signoz.postgresql.enabled`, off
in every overlay) has no default; set `signoz.postgresql.resources` if you
enable it.

| Workloads | Defaults live in |
|---|---|
| Templated in this chart | `oriso.resourceDefaults` in `templates/_helpers.tpl` (each entry names its override key) |
| Keycloak, MariaDB, MongoDB, RabbitMQ, Redis | `charts/<name>/values.yaml` |
| SigNoz, ClickHouse, ZooKeeper, collector, migrator | `charts/signoz/values.yaml` (lines marked `ORISO (Helm #701)`) |
| Jobs and init containers | `oriso.resourceDefaults` in `templates/_helpers.tpl` by kind of work, override with `jobResources.<class>` |
| SigNoz provisioning Job and browser-vitals CronJob | `pythonScript` class default, but override with `signoz.orisoObservability.resources` (not `jobResources`) |
| MongoDB create-users Job and its init container | `charts/mongodb/values.yaml`, override with `online-counseling-mongodb.jobResources` |

To override, set the workload's key in `values.yaml` or an overlay. Overrides
deep-merge: setting only `limits.memory` keeps the default requests, and
`resources: {}` keeps all defaults. For example:

```yaml
userService:
  resources:
    limits:
      memory: 3Gi          # requests stay at the chart default
jobResources:
  pythonScript:
    limits:
      cpu: "1"
```

**Sizing.** Measured on Dev, 25 Nov - 3 Dec 2026. The requests are the p99
of CPU and memory. The memory limit is at least 1.25x the 7-day peak.

**No CPU limit by default, on purpose**, for the Java services, Keycloak, MariaDB,
MongoDB, matrix-postgres, ClickHouse, ZooKeeper, Synapse and LiveKit. (One overlay
exception: `values-dev.yaml` keeps MariaDB Guaranteed at 500m/1Gi requests and
limits, see #691.) They burst
to 1-2.6 cores at startup or under load. CPU is compressible, so a CFS cap only
slows startup and request latency; it never prevents an OOM kill. Synapse was
throttled at a 500m limit on 21 Nov 2026 and MatrixRTC calls failed behind it.
Their CPU request is the share they are guaranteed when a node is busy. The
Java images use `-XX:MaxRAMPercentage=75`, so the memory limit also sets the
heap, unless `userService.jvm.toolOptions` passes an explicit `-Xmx`, which
wins. Dev caps the UserService heap that way (`-Xmx640m`), so raising its
memory limit there does not enlarge the heap.

**Restart impact.** A change to a default changes the pod templates, so every
affected pod restarts once at the next `helm upgrade`. That includes ClickHouse,
through the operator. Nothing rolls out on its own. Check node headroom first:
the defaults request about 12 GiB of memory for the long-running pods.

### Move ingress header and rate-status snippets to controller settings

Before switching routes, prepare the serving ingress-nginx controller with
`limit-req-status-code: "429"` and add `Permissions-Policy` to its existing
`global-allowed-response-headers` list. The status setting applies to the whole
controller. Preserve its other keys, including the Dev HTTP/2 mitigation and
access-log settings, and verify the reload on every ready controller replica.
For the standalone Dev controller, persist the keys in its own configuration.

Then set `nginxController.useStandardRoutePolicies: true` for the application
release. For bundled ingress-nginx, Helm retains both controller settings after
activation. The application chart still supplies the same header values, rate
thresholds and paths. Confirm the main and Element Call headers on ordinary and
redirect responses, and use the approved rate-limit check to confirm `429`.

The remaining snippets are migrated under
[Helm #536](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/536).
Until that work makes snippet disabling possible, setting the new option to
`false` restores the legacy per-route annotations.

### Traefik next to ingress-nginx

`traefik.enabled: true` adds Traefik IngressRoutes and Middlewares for the same
host while ingress-nginx keeps serving live traffic, and admits the Traefik pods
in the Keycloak, application and MatrixRTC NetworkPolicies. Off by default. See
[docs/traefik-migration.md](docs/traefik-migration.md) for prerequisites, side by
side testing, cutover, rollback and limitations.

### SigNoz by environment

With `values-dev.yaml`, `signoz.enabled=true` deploys SigNoz, enables
application OTLP export by default, and serves the UI at
`https://<global.domainName>/signoz/`. For an external collector, set
`global.observability.otlpEnabled=true` and provide its HTTP host and port in
`global.observability.otlpCollectorHost`.

Layer `values-pre-dev.yaml` over `values-dev.yaml` for Pre-Dev. This keeps both
chart-managed SigNoz UI ingresses off and the UI Service on `ClusterIP`. The
separate browser metrics route stays available. Use the existing Pre-Dev
Kubernetes context to open a loopback connection to SigNoz.

```bash
kubectl --context "$PRE_DEV_KUBE_CONTEXT" -n caritas port-forward \
  --address=127.0.0.1 service/caritas-signoz 18080:8080
```

Open `http://127.0.0.1:18080/signoz/` and sign in with your existing SigNoz
account. Later values and `--set` options take precedence, so check the final
release inputs for any UI exposure overrides.

After an authorized rollout, verify the applied Helm revision, the private
Service and every ingress or gateway route to it. Check `/signoz/`, its
JavaScript asset and the dashboard API from both the public host and loopback.
The public app can return its own HTML for `/signoz/`, so check the service
identity as well as HTTP status. Verify the RUM path independently.
[Pre-Dev operations hardening](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/304)

Layer `values-prod.yaml` over the base values for production. With that overlay,
`signoz.enabled=true` prepares the internal UI and data stores. The bundled
collector has zero replicas and the overlay disables its autoscaler, public
ingresses, gateway, and Java, infrastructure and browser exporters. The UI and
collector Services use `ClusterIP`. The production overlay uses a named
Argo CD Sync hook for the ClickHouse migration. Use the
[Argo CD migration procedure](runbooks/signoz-managed-observability.md#signoz-migrations-with-argo-cd)
before enabling SigNoz or changing its migration image.

After the activation requirements are verified, local Java export needs
`global.observability.otlpEnabled=true`, a positive
`signoz.otelCollector.replicaCount` and the private OTLP mode
(`signoz.otelCollector.privateOtlp.enabled=true`) with a reviewed filter and
transform policy whose producer labels include the Java services. The chart
refuses a running production collector in the standard mode, because its
traces, metrics and logs pipelines do not redact anything, and it refuses the
SigNoz OTLP gateway in production
([Helm#497](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/497)).
The private mode does not accept the infrastructure collector or browser
metrics, so those producers stay off in production. An explicitly configured
independent `global.observability.otlpCollectorHost` can receive Java export
with the bundled collector still dormant; the chart cannot check that
collector, so it must apply an equivalent reviewed redaction policy before
production export points at it.

Production activation requires a verified privacy pipeline on the current
collector, retention, backup and restore, and authenticated UI access. The
historical pseudonymization pipeline targeted an earlier collector.
[Historical collector PR](https://github.com/OpenResilienceInitiative/ORISO-Helm/pull/65) · [Production acceptance](https://github.com/OpenResilienceInitiative/ORISO-E2E/issues/99)

### Add-ons (optional)

Add-ons are optional services with their own backend and UI (ADR-034). The
[AddonService](https://github.com/OpenResilienceInitiative/ORISO-AddonService) discovers them,
lets a SuperAdmin enable each one per Träger and serves them under
`/service/addons`. It is off by default (`addonService.enabled: false`); with
it off, nothing below is rendered.

To enable it, set in `values.yaml`:

- `addonService.enabled: true`
- `addonService.image.repository` / `addonService.image.tag`: required, no
  default (a tag of the form `sha256:<digest>` pins by digest);
  `addonService.imagePullSecrets` for a private registry
- `addonService.discovery.namespace`: where add-ons run (default `addons`). The
  chart grants the AddonService `get`/`list` on Services there only, and
  cluster-wide `create` on `tokenreviews`, to check an add-on's service
  account token. The
  namespace must exist before the install, or set
  `addonService.discovery.createNamespace: true`
- `addonService.discovery.staticAddons`: add-on base URLs used in addition to
  Kubernetes discovery (`discovery.kubernetes: false` turns discovery and its
  RBAC off)

and in `secrets.yaml`:

- `global.secrets.addonServiceDbPassword` (and optionally
  `addonServiceDbUsername`, default `addonservice`). The Job
  `addonservice-db-init-*` creates the `addonservice` database and user as
  MariaDB root on install and upgrade; Liquibase in the service creates the
  tables. Use a password without quotes. After changing it, delete the
  completed Job so the next upgrade runs it again.
- `addonService.tokenPrivateKeyPem`: the RS256 key that signs the tokens
  add-ons receive. It must stay the same across restarts and replicas:

  ```bash
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out addonservice-token.pem
  ```

Add-ons are not part of this chart; each brings its own chart or manifests
and installs into the add-on namespace. An add-on:

- exposes a Service labelled `oriso.io/addon: "true"` (port from the
  annotation `oriso.io/addon-port`, otherwise the first port)
- serves its manifest at `/.well-known/oriso-addon.json`
- should accept traffic only from the AddonService, for example:

  ```yaml
  apiVersion: networking.k8s.io/v1
  kind: NetworkPolicy
  metadata:
    name: only-addonservice
    namespace: addons
  spec:
    podSelector: {}
    policyTypes: [Ingress]
    ingress:
      - from:
          - namespaceSelector:
              matchLabels:
                kubernetes.io/metadata.name: caritas
            podSelector:
              matchLabels:
                app: addonservice
  ```

Add-on backends reach the AddonService at
`http://addonservice.<release namespace>.svc:8090`.

An add-on that also works without a user, for example to send reminders, gets a
token of its own from the AddonService. It needs a service account named like the
add-on and a projected token for the audience `oriso-addonservice`:

```yaml
spec:
  serviceAccountName: my-addon
  automountServiceAccountToken: false
  volumes:
    - name: addonservice-token
      projected:
        sources:
          - serviceAccountToken:
              path: token
              audience: oriso-addonservice
              expirationSeconds: 3600
```
