# Dev Storybook

The Frontend workflow publishes the current `dev` component documentation as
`ghcr.io/openresilienceinitiative/oriso-storybook:dev` and the Admin workflow
as `ghcr.io/openresilienceinitiative/oriso-admin-storybook:dev`. This chart
serves the frontend and admin Storybook workloads at
`https://dev.oriso.org/storybook-frontend/` and
`https://dev.oriso.org/storybook-admin/` when the Dev overlay is applied.

Storybook contains internal development documentation, so its ingress requires
HTTP Basic Authentication. Before the Helm upgrade, create or rotate the
`storybook-basic-auth` Secret in the release namespace through the normal secret
management process. The Secret must contain an nginx-compatible `auth` htpasswd
entry. Do not commit credentials or generated htpasswd data.

The Basic Auth realm is fixed to `ORISO Storybook`. The legacy
`storybook.ingress.authRealm` value is deprecated and ignored, including custom
labels: nginx treats `off` as disabling Basic Auth, and variable expressions can
resolve to `off`. Existing values files remain accepted; the enabled switch,
Secret reference and routes keep their existing behavior.

Verify the rendered chart before deployment:

```sh
python3 tests/render_storybook_dev_test.py
python3 tests/render_storybook_auth_realm_test.py
helm lint . -f values.yaml.default -f secrets.yaml.default -f values-dev.yaml
```

If Dev still has a hand-managed `storybook-dev-ingress`, coordinate its adoption
into the `caritas` Helm release with the operator before the upgrade. Verify the
Basic Auth Secret exists, reconcile the existing host and TLS settings, and
hand off ownership of this one Ingress. Stop the previous deployment process
from reapplying it. The chart will own the content route and two separate
trailing-slash redirects.

Dev was adopted on 8 Dec 2026 (Helm #536): the Deployments, Services and the
three Ingresses carry the `caritas` release ownership. The containers are named
`storybook-frontend` and `storybook-admin`. Image deploy scripts that run
`kubectl set image` must use those container names.

Install or upgrade the Dev overlay from a checkout of this chart:

```sh
cp values.yaml.default values.yaml
# Configure values.yaml for Dev, including global.domainName, Keycloak realm,
# Keycloak URLs, and Matrix server names.
# Prepare secrets.yaml through the normal secret-management process.

helm upgrade --install caritas . \
  -n caritas \
  --create-namespace \
  --wait-for-jobs \
  --timeout 15m \
  -f values.yaml \
  -f secrets.yaml \
  -f values-dev.yaml
```

After deployment, verify the boundary and the current story:

1. Unauthenticated requests to both trailing-slash routes and their `index.json` files return `401`.
2. Requests to `/storybook-frontend` and `/storybook-admin` redirect to the
   trailing-slash routes.
3. An authenticated browser opens both Storybook indexes.
4. Open the Frontend self-help group Owner and Participant stories and confirm their
   interaction tests pass.
5. Record the deployed Storybook image digest separately from the Helm release.
