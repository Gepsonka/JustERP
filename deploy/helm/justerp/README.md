# JustERP Helm chart

Deploys a distribution built by `erp build` (ARCHITECTURE.md §21) to
Kubernetes: `api` Deployment + HPA, one `worker` Deployment per queue
pool, the `auth` sidecar Deployment (BetterAuth: sign-in, sessions,
recovery mail, the JWKS the api verifies tokens against), `web`
Deployment, `migrate` Job as a pre-install/pre-upgrade hook, Ingress with
TLS, probes on `/health`, PodDisruptionBudgets. PostgreSQL 17 and S3 stay
external values (any Postgres 17 host works: self-managed, RDS, Cloud SQL,
Neon, ...; only the `pgcrypto` extension is needed); RustFS ships as an
optional subchart. Secrets come from existing Secrets or External
Secrets — never from values.

## Install

Build the distribution first, then install with its values plus an
environment file:

```bash
erp build --out ./build            # writes build/helm-values.yaml
helm install justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

`my-env-values.yaml` holds everything `erp build` cannot know:

```yaml
publicUrl: https://erp.example.com # tokens are issued for <publicUrl>/auth
auth:
  smtp:
    host: smtp.example.com # verification and recovery mail
    fromAddress: erp@example.com
ingress:
  hosts:
    - host: erp.example.com
      paths:
        - { path: /api, pathType: Prefix }
        - { path: /auth, pathType: Prefix }
        - { path: /, pathType: Prefix }
  tls:
    - secretName: erp-tls
      hosts: [erp.example.com]
```

The ingress sends `/api` to the api, `/auth` to the sidecar's public
listener and everything else to the web app. The sidecar's internal
listener (the engine-only admin API, port 8002) is a cluster-internal
Service port only: never route it. The api reaches it as
`AUTH_INTERNAL_URL` and verifies tokens through the in-cluster JWKS
(`JWT_JWKS_URL`); `JWT_ISS` is `<publicUrl>/auth` on both.

## Database

The api, the workers and the `migrate` hook all connect with one URL,
`database.url` (`DATABASE_URL`): the application role, which owns the
database. The hook applies the platform migrations (`erp db migrate`) and
then the module migrations (`erp modules upgrade --all`) with it. The
BetterAuth sidecar has its own role, `erp_auth`, with grants on the
`identity` schema only (`database.authUrl`).

**Create both login roles and the database before the first install**, as
a superuser or a role with `CREATEROLE` and `CREATEDB`. The platform
migrations create `erp_auth` only when it is missing, and then with the
local-development password `postgres`; a role that already exists keeps
your password, so there is never a window with a known password (and the
application role needs no `CREATEROLE`):

```sql
-- As an administrator, before `helm install`:
CREATE ROLE justerp  LOGIN PASSWORD '<strong secret>';
CREATE ROLE erp_auth LOGIN PASSWORD '<strong secret>';
CREATE DATABASE justerp OWNER justerp;
```

The migrations create the schemas and the `pgcrypto` extension (a trusted
extension, so the database owner may create it) and grant `erp_auth` what
the sidecar needs. Then put the two URLs in the Secrets below. `erp db
migrate` holds a session-level advisory lock on `database.url`, so connect
directly or, behind PgBouncer, in session mode; the engine already disables
prepared-statement caching.

## Secrets

Secrets never live in values. Every secret env var references an
existing Secret via `secretKeyRef`:

| Consumer                                     | Value                                             | Default Secret / key                             |
| -------------------------------------------- | ------------------------------------------------- | ------------------------------------------------ |
| api/worker/migrate `DATABASE_URL`            | `database.url.existingSecret`                     | `justerp-backend` / `databaseUrl`                |
| api/worker `S3_ACCESS_KEY` / `S3_SECRET_KEY` | `s3.accessKey` / `s3.secretKey` `.existingSecret` | `justerp-backend` / `s3AccessKey`, `s3SecretKey` |
| auth `AUTH_DATABASE_URL`                     | `database.authUrl.existingSecret`                 | `justerp-auth` / `databaseUrl`                   |
| auth `AUTH_SECRET`, `AUTH_INTERNAL_SECRET`   | `auth.secretRef` (all keys, as env vars)          | `justerp-auth`                                   |
| api `AUTH_INTERNAL_SECRET`                   | `auth.secretRef`                                  | `justerp-auth` / `AUTH_INTERNAL_SECRET`          |

Pre-create the Secrets (or set `externalSecrets.enabled: true` with
External Secrets Operator installed — the chart then creates
ExternalSecret objects that materialize `secrets.backend` and
`auth.secretRef` from your `SecretStore`, matching
the defaults above, so no extra config is needed):

```bash
kubectl create secret generic justerp-backend \
  --from-literal=databaseUrl='postgresql://justerp:…@…/justerp' \
  --from-literal=s3AccessKey='…' \
  --from-literal=s3SecretKey='…'
kubectl create secret generic justerp-auth \
  --from-literal=databaseUrl='postgresql://erp_auth:…@…/justerp' \
  --from-literal=AUTH_SECRET="$(openssl rand -hex 32)" \
  --from-literal=AUTH_INTERNAL_SECRET="$(openssl rand -hex 32)"
```

SMTP credentials, when the relay needs them, go into the same `justerp-auth`
Secret as `JUSTERP_SMTP_USERNAME` / `JUSTERP_SMTP_PASSWORD`.

To use your own Secrets, point the `database.*.existingSecret` /
`s3.*.existingSecret` entries (and `auth.secretRef`) at them — the
Deployments and the migrate Job pick up whatever names you set. Keep them
pointed at `secrets.*` / `auth.secretRef` while
`externalSecrets.enabled: true`.

## Worker shutdown

`workerShutdownGraceSeconds` (default 5) is how long a stopping worker lets
the job in hand finish; it sets `WORKER_SHUTDOWN_GRACE_SECONDS`, and the
worker pods' `terminationGracePeriodSeconds` is 30, or that value plus 10
when that is more.

## Upgrade

```bash
helm upgrade justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

The `migrate` Job re-runs first (pre-upgrade hook, weight -5); Helm
waits for it to complete before the new `api`/`worker` pods roll out,
so migrations land before new pods take traffic (the platform's first,
then the modules'). Drops and renames
must still follow the expand/contract rule (ARCH 9.6).

## Object storage

Point `s3` at any S3 endpoint, or enable the in-cluster RustFS:

```yaml
rustfs:
  enabled: true
```

With no `s3.endpointUrl`, the chart wires `S3_ENDPOINT_URL` to the
subchart service. The subchart itself reads its root credentials from
its `authSecret` (default `justerp-s3`, keys `access-key`/`secret-key`);
point `s3.accessKey` / `s3.secretKey` `.existingSecret` at that same
Secret so the app logs in with matching credentials.

## Dedicated tenant tier (ARCH §5)

One Helm release per dedicated customer, each pointing at that
customer's own database:

```bash
helm install tenant-acme deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f tenants/acme-values.yaml
```

## Publishing (GHCR OCI)

Release flow: push a chart tag and `.github/workflows/helm-publish.yml`
packages the chart at the tag version and pushes it to GHCR (OCI).
Either prefix works (`helm-v` or `charts-justerp-v`); the prefix is
stripped for the chart version:

```bash
git tag helm-v0.2.0 && git push origin helm-v0.2.0
# -> oci://ghcr.io/<owner>/charts/justerp:0.2.0
```

The publish workflow is separate from `.github/workflows/helm.yml` on
purpose: a `push` block that combines `paths` with `tags` never fires
on tag pushes (a tag push carries no file diff for the paths filter
to match), so the tag trigger lives alone in `helm-publish.yml` with
no `paths` filter. To publish by hand:

```bash
helm package deploy/helm/justerp
helm push justerp-0.1.0.tgz oci://ghcr.io/<owner>/charts
helm install justerp oci://ghcr.io/<owner>/charts/justerp --version 0.1.0 \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

## Testing

```bash
helm lint deploy/helm/justerp
helm template justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f deploy/helm/justerp/ci/kind-values.yaml
```

`ci/` holds kind acceptance fixtures: stub images that serve
`/health` plus the wait/assert script used by CI
(`.github/workflows/helm.yml`).
