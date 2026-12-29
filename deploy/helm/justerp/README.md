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
Service port only: never route it. The api and the workers reach it as
`AUTH_INTERNAL_URL` (user lookup, sessions, revocation) and the api
verifies tokens through the in-cluster JWKS (`JWT_JWKS_URL`); `JWT_ISS` is
`<publicUrl>/auth` on both. The other way round, the sidecar fetches each
token's claims from the api's internal listener (`ENGINE_INTERNAL_URL`,
`http://<release>-api-internal:8003`, path
`/internal/v1/token-claims/{user_id}`): a ClusterIP Service port of its own
(`service.api.internalPort`), never routed by the ingress. The public api
port does not serve `/internal/*` at all. Both directions authenticate with
the shared `AUTH_INTERNAL_SECRET`.

The internal listener runs inside each api process, so every api pod runs
one worker process (the chart's default); scale with replicas or the HPA,
never with `--workers` or `WEB_CONCURRENCY`.

## Database

JustERP uses two databases on the same PostgreSQL instance (ADR 0012):

- the **main database** (`justerp`): tenancy, metadata, business data. The
  api, the workers and the `migrate` hook connect with one URL,
  `database.url` (`DATABASE_URL`): the application role, which owns it.
- the **identity database** (`justerp_identity`): the sign-in service's
  users, sessions, credentials and signing keys. Only the BetterAuth
  sidecar connects to it at run time, as its own login `erp_auth`
  (`database.authUrl`), with grants on its identity tables only. The
  engine never reads it: it asks the sidecar's internal API.

The hook applies the platform migrations (`erp db migrate`), which then
migrate the identity database (`db/identity/migrations`), and then the
module migrations (`erp modules upgrade --all`). The identity database's
URL is `DATABASE_URL` with `_identity` appended to the database name (same
role and host); set `database.identityUrl.existingSecret` to point the
hook at another name (`IDENTITY_DATABASE_URL`, still owned by the
application role).

**Create both login roles and both databases before the first install**,
as a superuser or a role with `CREATEROLE` and `CREATEDB`. The identity
migration creates `erp_auth` only when it is missing, and then with the
local-development password `postgres`; a role that already exists keeps
your password, so there is never a window with a known password (and the
application role needs neither `CREATEROLE` nor, with the identity
database pre-created, `CREATEDB`; the hook then connects to the identity
database directly and needs no access to the `postgres` maintenance
database):

```sql
-- As an administrator, before `helm install`:
CREATE ROLE justerp  LOGIN PASSWORD '<strong secret>';
CREATE ROLE erp_auth LOGIN PASSWORD '<strong secret>';
CREATE DATABASE justerp          OWNER justerp;
CREATE DATABASE justerp_identity OWNER justerp;
-- erp_auth may connect to the identity database only. The identity
-- migration revokes PUBLIC's CONNECT there and grants it to erp_auth;
-- do the same on the main database so erp_auth cannot even log in to it:
REVOKE CONNECT ON DATABASE justerp FROM PUBLIC;
```

(The application role keeps CONNECT on both as their owner.) The
migrations create the schemas and the `pgcrypto` extension (a trusted
extension, so the database owner may create it) and grant `erp_auth` what
the sidecar needs, in the identity database only: the one role and grant
the project keeps. Then put the two URLs in the Secrets below. `erp db
migrate` holds a session-level advisory lock on `database.url`, so connect
directly or, behind PgBouncer, in session mode; the engine already disables
prepared-statement caching.

## Settings of modules

`extraEnv` adds environment variables to the api, worker and migrate pods, as
entries of a container's `env`. Use it for the settings of modules, such as
`JUSTERP_WEBHOOK_ALLOW_HOSTS`. A Secret named in `valueFrom` must exist before
the install, because the `migrate` Job runs first. Don't repeat a name the chart
sets itself: the cluster then takes the last one or refuses the change.

```yaml
extraEnv:
  - name: JUSTERP_WEBHOOK_ALLOW_HOSTS
    value: receiver.internal,10.20.0.0/16
```

## Secrets

Secrets never live in values. Every secret env var references an
existing Secret via `secretKeyRef`:

| Consumer                                           | Value                                             | Default Secret / key                             |
| -------------------------------------------------- | ------------------------------------------------- | ------------------------------------------------ |
| api/worker/migrate `DATABASE_URL`                  | `database.url.existingSecret`                     | `justerp-backend` / `databaseUrl`                |
| api/worker `S3_ACCESS_KEY` / `S3_SECRET_KEY`       | `s3.accessKey` / `s3.secretKey` `.existingSecret` | `justerp-backend` / `s3AccessKey`, `s3SecretKey` |
| api/worker `JUSTERP_WEBHOOK_SECRET_KEY` (optional) | `webhooks.secretKey.existingSecret`               | `justerp-backend` / `webhookSecretKey`           |
| migrate `IDENTITY_DATABASE_URL` (optional)         | `database.identityUrl.existingSecret`             | unset: derived from `DATABASE_URL`               |
| auth `AUTH_DATABASE_URL` (identity database)       | `database.authUrl.existingSecret`                 | `justerp-auth` / `databaseUrl`                   |
| auth `AUTH_SECRET`, `AUTH_INTERNAL_SECRET`         | `auth.secretRef` (all keys, as env vars)          | `justerp-auth`                                   |
| api/worker `AUTH_INTERNAL_SECRET`                  | `auth.secretRef`                                  | `justerp-auth` / `AUTH_INTERNAL_SECRET`          |

Pre-create the Secrets (or set `externalSecrets.enabled: true` with
External Secrets Operator installed — the chart then creates
ExternalSecret objects that materialize `secrets.backend` and
`auth.secretRef` from your `SecretStore`, matching
the defaults above, so no extra config is needed):

```bash
kubectl create secret generic justerp-backend \
  --from-literal=databaseUrl='postgresql://justerp:…@…/justerp' \
  --from-literal=s3AccessKey='…' \
  --from-literal=s3SecretKey='…' \
  --from-literal=webhookSecretKey="$(openssl rand -base64 32 | tr '+/' '-_')"
kubectl create secret generic justerp-auth \
  --from-literal=databaseUrl='postgresql://erp_auth:…@…/justerp_identity' \
  --from-literal=AUTH_SECRET="$(openssl rand -hex 32)" \
  --from-literal=AUTH_INTERNAL_SECRET="$(openssl rand -hex 32)"
```

`webhookSecretKey` encrypts the signing secrets of outgoing webhooks. The pods
start without it, but webhooks can then not be created or sent. Keep it with your
backups: with another key every webhook needs a new secret. With
`externalSecrets.enabled: true` your store must hold it as well; without webhooks
set `externalSecrets.backend.webhookSecretKey: null`.

SMTP credentials, when the relay needs them, go into the same `justerp-auth`
Secret as `JUSTERP_SMTP_USERNAME` / `JUSTERP_SMTP_PASSWORD`. The workers use
the same relay for notifications.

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

## Worker health

Each worker pod answers `/health` and `/ready` on port 8004. While the database
is away the pods wait, not ready, and go on by themselves; so no liveness
probe asks `/ready`. A pod that a job blocks for five minutes ends itself, and
Kubernetes restarts its container. One that hangs so that it can't even do that
is restarted by the liveness probe on `/health` after ten minutes.

## Logs

`logLevel` (default `INFO`) sets `LOG_LEVEL`, the level of the api and worker
pods' log on stderr.

## Heavy work and memory

The pods of the `long` pool make the PDFs, each one up to `childProcesses`
(default 2) at a time with at most `printingPdfMemoryMb` (default 2048) each.
Set the pool's `resources` for that, or lower the two on small nodes. More
replicas print for more tenants at once.

## Upgrade

```bash
helm upgrade justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

The `migrate` Job re-runs first (pre-upgrade hook, weight -5); Helm
waits for it to complete before the new `api`/`worker` pods roll out,
so migrations land before new pods take traffic (the platform's first,
then the identity database's, then the modules'). Drops and renames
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

Browsers fetch files from the storage directly. Set `s3.publicUrl` when they
reach it under another address than the pods do, which is always so with the
subchart: it needs a route of your own, and `rustfs.corsAllowedOrigins` with
the app's address for uploads.

## Dedicated tenant tier (ARCH §5)

One Helm release per dedicated customer, each pointing at that
customer's own database (and its own `<db>_identity` next to it):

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
