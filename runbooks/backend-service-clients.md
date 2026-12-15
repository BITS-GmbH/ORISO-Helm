# Backend service clients

Internal service requests now use two independent confidential clients. Human app and Admin sign-in keep their existing password and OTP flow. Complete this migration before enabling brute-force protection (ORISO-UserService#1351; ORISO-Helm#402).

Fresh realm imports contain the clients. Importing a realm never updates an existing realm. **Never run a full Helm install or upgrade with preparation enabled.** Only the three reviewed preparation resources may be applied. An upgrade with preparation enabled fails during rendering. The preparation job is a deliberate operator step; a routine release does not create missing clients or retire old password users silently.

One exception, on purpose: the `keycloak-reconcile-service-identities` hook creates the `smtp-sync` client (ORISO-Helm#420) on every non-preparation install and upgrade when it is missing, and trims it to `realm-management` `manage-realm`. The SMTP Jobs need it to write realm mail settings without the master admin, and unlike the backend clients it replaces no existing identity, so creating it cannot lock anything out. It needs `global.secrets.keycloakSmtpSyncClientSecret`. ConsultingTypeService `feat/420-smtp-sync-ack` must ship before or with this chart; with an older CTS the Admin SMTP status stays pending (`runbooks/password-reset-runtime-config.md`).

**For operators — configuration to prepare before deployment:**
```text
global.keycloak.backendTechnicalClientId: backend-technical
global.keycloak.serviceAdminClientId: backend-admin
global.secrets.keycloakBackendTechnicalClientSecret: independently generated persistent secret
global.secrets.keycloakBackendAdminClientSecret: a different persistent secret
global.secrets.keycloakSmtpSyncClientSecret: a third persistent secret (smtp-sync, Helm#420;
    not needed for the preparation Job)

global.keycloak.serviceTechUserId: actual technical service-account UUID
global.keycloak.serviceAdminSubject: actual admin service-account UUID
Fresh realm export UUIDs only:
technical = 12316d09-a9da-41b9-a13e-ee2c515800b5
admin     = 615a7bf8-3e12-40c7-a949-f88640acea8e
Existing realms have their own UUIDs; never use fresh export IDs there.
```

1. Review the realm export, UserService and ConsultingTypeService companions together. Keep the old password users available until the new backends have been checked.
2. On an existing realm, run the preparation job alone with the new client secrets, before deploying the backend changes. It prints both actual service-account UUIDs. Store those IDs in persistent deployment values. Use placeholders only for this explicit preparation invocation; normal mode validates both actual IDs before changing anything.
3. Run normal reconciliation with the actual IDs. It reconciles the exact roles and token scopes, issues both client tokens, and verifies their account IDs, client IDs, expiry and rights. A failure prevents retirement of the old users.
4. Deploy the Java companions and this chart with the same independent secrets and actual IDs. Exercise invitations, settings, user management and mail. Secret, client ID or subject changes replace the affected backend Pods automatically.
5. Only after that verification, set retirement true for an explicitly reviewed upgrade. This disables the two old password users and revokes their sessions. Keep the master-realm recovery identity separate.

Starting with Keycloak 26.8.2, stock Admin REST calls require the built-in `kc-admin-api` scope. After the upgraded realm is ready, run normal service-identity reconciliation and verify UserService user management and SMTP settings. For an image-only rollout, use the standalone procedure below. Keep the Admin REST audience check enabled.

**For operators — bounded preparation using rendered review files:**
```bash
# Render the candidate with the reviewed deployment values; keep this output private.
# This does not apply the whole chart. Run only the script ConfigMap and Job below.
helm template service-clients . --namespace "$NAMESPACE" \
  -f values.yaml.default -f "$ENVIRONMENT_VALUES" -f "$PERSISTENT_SECRET_VALUES" \
  --set global.keycloak.backendServiceClients.prepareOnly=true \
  --set global.keycloak.backendServiceClients.retireLegacyUsers=false \
  --set-string global.keycloak.serviceTechUserId=00000000-0000-4000-8000-000000000000 \
  --set-string global.keycloak.serviceAdminSubject=00000000-0000-4000-8000-000000000001 \
  --show-only templates/userservice/backend-service-clients-secret.yaml \
  --show-only templates/keycloak-reconcile-service-identities-job.yaml \
  > "$PRIVATE_REVIEW_DIR/backend-clients-prepare.yaml"
# Review these three resources: dedicated client Secret, script ConfigMap, preparation Job.
# Their names must match the prepared private values and existing master-recovery Secret.
# Apply ONLY this reviewed file; it does not alter old backend Secrets or ConfigMaps.
# kubectl does not execute Helm's hook-delete-policy. Replace only a terminal Job.
# Zero active pods can also mean pending creation or backoff, not completion.
PREPARATION_JOB=$(kubectl --namespace "$NAMESPACE" get job keycloak-prepare-backend-clients \
  --ignore-not-found -o jsonpath='{.metadata.name}{"|"}{.status.conditions[?(@.type=="Complete")].status}{"|"}{.status.conditions[?(@.type=="Failed")].status}')
if [ -n "$PREPARATION_JOB" ]; then
  case "$PREPARATION_JOB" in
    *'|True|'*|*'|True') ;; # Complete=True or Failed=True
    *) echo "Preparation has not finished; wait for it before retrying." >&2; exit 1 ;;
  esac
fi
kubectl --namespace "$NAMESPACE" delete job keycloak-prepare-backend-clients \
  --ignore-not-found --wait=true
kubectl --namespace "$NAMESPACE" apply -f "$PRIVATE_REVIEW_DIR/backend-clients-prepare.yaml"
kubectl --namespace "$NAMESPACE" wait --for=condition=complete \
  job/keycloak-prepare-backend-clients --timeout=600s
kubectl --namespace "$NAMESPACE" logs job/keycloak-prepare-backend-clients
# Read both printed UUIDs into persistent values, then restore prepareOnly=false.
# Keep retireLegacyUsers=false until the new backends have passed the checks above.
# Do not log Secret contents, bearer tokens, or private rendered deployment values.
```

### Normal reconciliation after an image-only rollout

Use the reviewed chart revision and the installed environment's values, including the real service-account subjects. Render only the script ConfigMap and normal Job into the private review directory. Review both resources before applying them.

```bash
helm template service-clients . --namespace "$NAMESPACE" \
  -f values.yaml.default -f "$ENVIRONMENT_VALUES" -f "$PERSISTENT_SECRET_VALUES" \
  --set global.keycloak.backendServiceClients.prepareOnly=false \
  --set global.keycloak.backendServiceClients.retireLegacyUsers=false \
  --set global.keycloak.bootstrapUsers.realmAdmin.disableExisting=false \
  --show-only templates/keycloak-reconcile-service-identities-job.yaml \
  > "$PRIVATE_REVIEW_DIR/backend-clients-reconcile.yaml"
```

Run the reviewed resources after the upgraded Keycloak realm is ready. Replace a prior Job only when Kubernetes marks it Complete or Failed.

```bash
(
  set -eu
  job=keycloak-reconcile-service-identities
  existing=$(kubectl --namespace "$NAMESPACE" get job "$job" --ignore-not-found \
    -o jsonpath='{.metadata.name}{"|"}{.status.conditions[?(@.type=="Complete")].status}{"|"}{.status.conditions[?(@.type=="Failed")].status}')
  case "$existing" in
    '') ;;
    *'|True|'*|*'|True') kubectl --namespace "$NAMESPACE" delete job "$job" --wait=true ;;
    *) echo "Reconciliation is still active. Wait for the Job to finish." >&2; exit 1 ;;
  esac
  kubectl --namespace "$NAMESPACE" apply -f "$PRIVATE_REVIEW_DIR/backend-clients-reconcile.yaml"
  kubectl --namespace "$NAMESPACE" wait --for=condition=complete "job/$job" --timeout=600s
)
```

Verify a UserService user lookup and the SMTP settings job's readback and acknowledgement. Check both on the new Keycloak runtime before completing the rollout.

**For developers — permission and release contract:**
```text
Technical: realm role technical; no realm-management roles.
Admin: realm role otp-config-admin; manage-users, view-users, query-users, view-realm, query-clients.
Existing view-users composite also yields query-groups; no realm-admin/impersonation grant.
Clients: confidential, serviceAccountsEnabled, fullScopeAllowed false,
no direct password grant and no browser/implicit flows. Keep the standard roles scope.
Grant the built-in kc-admin-api scope (Keycloak 26.8.2+) by default only to the
configured backend admin and SMTP sync clients; the Job stops if the realm lacks it. The technical client keeps roles only.
Job prepareOnly default false; retireLegacyUsers default false.
Normal mode rejects missing clients, wrong UUIDs, public/human-flow clients,
and invalid final grants before legacy retirement.
No password fallback. Legacy bootstrap never recreates technical.
Token exchange retains existing requested_subject semantics and Optional.empty
on unsupported exchanges; no preview feature or new impersonation permission.
No shared realm is changed by source tests or PR creation.
```

Rollback requires a reviewed operator action: restore the prior application/chart versions and credentials, re-enable the old users deliberately if they were retired, and verify their rights before use. Disabling brute-force protection alone does not restore retired service users.
