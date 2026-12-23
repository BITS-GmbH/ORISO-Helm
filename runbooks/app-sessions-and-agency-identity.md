# App sessions and agency Matrix accounts

These settings are independent. Both start off in every environment. Merging
the chart does not provision infrastructure, alter existing rows or start a
migration. Run one change at a time with synthetic accounts on Dev. Check the
values actually used by the release and record the serving and fallback image
digests before each step. An image-only rollout will not install these settings.

## App sign-in

Use an App image that implements the session routes and its matching entrypoint
(ORISO-Frontend#1071). Require TLS, one canonical host and the matching public
Keycloak realm under that host. Keep redirects, response caching, request body
logging and cookie logging off for session traffic. Confirm that the frontend
can reach the issuer and the signed-in user's live chat account status through
the public origin. Verify the supported login paths and tenant integrations
before enabling this for a whole host. Leave installations using legacy
counselling tools on the existing mode until their separate handoff is ready.

1. Provide a dedicated, authenticated TLS Redis endpoint with trusted certificates
   and a named ACL user restricted to this application's session keys. The App
   needs read, conditional change and expiry on those keys via GET, EVAL, SET
   and DEL. Keep this data ephemeral and isolated from other environments.
   Use the existing secret manager to supply a namespaced Secret with key
   `url`. Use a new Secret name for a change of credentials. Keep the old
   reference available to the fallback ReplicaSet. Never put the URL in chart
   values, the browser config, logs or review evidence.
2. Install compatible images with the feature off. Set
   `frontend.appSession.existingSecret` to the Secret name and
   `frontend.appSession.mode` to `drain`. Check the rollout on every replica.
   Only the admission mode is public. Readiness of the HTML shell alone does
   not prove the store or identity provider works.
3. On an isolated Dev release switch to `active`. Allow all pods to converge
   before admitting users. Mixed pods may refuse new sign-ins during this step.
   Confirm password, OTP, registration, magic link and invitation flows. Check
   reload across replicas, a second tab, sign-out, account change and a brief
   store outage. Reopen a guest chat before and after the idle limit. Verify
   that a permanent account cannot reuse a guest return. Record status and
   counts only.
4. To roll back, first use `drain` everywhere. New sign-ins use the previous
   App path. Existing protected sessions can still renew and sign out. Leave
   storage, credentials, the realm and compatible images available for at least
   eight hours after the last active replica leaves. Then use `"off"`. Keep
   the compatible off-mode handler available for returning idle browsers.
   An emergency removal of the store requires a fresh sign-in.

## Agency Matrix provisioning

Use the compatible UserService reader first, then the AgencyService version
that understands the completion marker (ORISO-AgencyService#375). Check that
the additive schema change has run and that **every** running and rollback
image understands the marker. Verify the service identity and permission to
perform the required, bounded operations with synthetic data. Retain the
existing encryption key and historical encrypted records.

1. With `agencyService.matrixIdentityOnly` off, read a provisioned test
   account and repeat provisioning. Confirm a stable identity.
2. Enable the boolean on a compatible Dev image. Provision a fresh synthetic
   agency, read it again through each version and repeat provisioning. Confirm
   one identity, completion and no new retained password. Verify enquiry,
   membership, message and team discussion flows. Stop if a partial record
   requires reconciliation.
3. Set the flag back to false or omit it. Confirm the marker-aware fallback can
   read both shapes without resetting the accounts. This resumes compatible
   writes for new accounts. Retention and deletion of historical credentials
   require a separate operations decision and aggregate verification.
