# JustERP Helm chart

Deploys a distribution built by `erp build` (ARCHITECTURE.md §21) to
Kubernetes: `api` Deployment + HPA, one `worker` Deployment per queue
pool, `web` Deployment, `migrate` Job as a pre-install/pre-upgrade
hook, Ingress with TLS, probes on `/health`, PodDisruptionBudgets.
Supabase and S3 stay external values; RustFS ships as an optional
subchart. Secrets come from existing Secrets or External Secrets —
never from values.

> **Not yet migrated to the auth sidecar (#328).** JustERP now issues
> identity and tokens from the BetterAuth sidecar (`apps/auth`). This
> chart still carries its pre-sidecar Supabase values (`supabase.*`, the
> `anonKey` / `serviceRoleKey` secret keys, the `supabase-jwt` secret):
> it has no `auth` workload, and the `auth:` values `erp build` generates
> are not used by it. The Supabase examples below describe that legacy
> wiring only; until #328 lands, run the sidecar yourself and point the
> JWT settings at it.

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
supabase: # legacy pre-sidecar value, removed by #328
  url: https://xyzcompany.supabase.co
ingress:
  hosts:
    - host: erp.example.com
      paths:
        - { path: /api, pathType: Prefix }
        - { path: /, pathType: Prefix }
  tls:
    - secretName: erp-tls
      hosts: [erp.example.com]
```

## Secrets

Secrets never live in values. Every secret env var references an
existing Secret via `secretKeyRef`:

| Consumer                                              | Value                                             | Default Secret / key                             |
| ----------------------------------------------------- | ------------------------------------------------- | ------------------------------------------------ |
| api `ENGINE_DATABASE_URL`                             | `database.engineUrl.existingSecret`               | `justerp-backend` / `engineUrl`                  |
| worker `WORKER_DATABASE_URL`                          | `database.workerUrl.existingSecret`               | `justerp-backend` / `workerUrl`                  |
| worker `ENGINE_DATABASE_URL`                          | `database.engineUrl.existingSecret`               | `justerp-backend` / `engineUrl`                  |
| api `SUPABASE_*` keys (legacy until #328, never read) | `secrets.backend`                                 | `justerp-backend` / `anonKey`, `serviceRoleKey`  |
| api/worker `S3_ACCESS_KEY` / `S3_SECRET_KEY`          | `s3.accessKey` / `s3.secretKey` `.existingSecret` | `justerp-backend` / `s3AccessKey`, `s3SecretKey` |
| migrate `DATABASE_URL`                                | `database.migrateUrl.existingSecret`              | `justerp-migrate` / `databaseUrl`                |
| api JWT keys (`JWT_JWKS_URL`, `JWT_AUD`, `JWT_ISS`)   | `supabase.jwtSecretRef`                           | `supabase-jwt`                                   |

Pre-create the Secrets (or set `externalSecrets.enabled: true` with
External Secrets Operator installed — the chart then creates
ExternalSecret objects that materialize `secrets.backend` /
`secrets.migrate` from your `SecretStore`, matching the defaults
above, so no extra config is needed). `anonKey` and `serviceRoleKey` are
legacy keys the chart still references until #328; the engine no longer
reads them, so any placeholder works:

```bash
kubectl create secret generic justerp-backend \
  --from-literal=engineUrl='postgresql://erp_engine:…@…/postgres' \
  --from-literal=workerUrl='postgresql://erp_worker:…@…/postgres' \
  --from-literal=anonKey='unused' \
  --from-literal=serviceRoleKey='unused' \
  --from-literal=s3AccessKey='…' \
  --from-literal=s3SecretKey='…'
# Legacy secret name (pre-#328); the values point at the auth sidecar.
kubectl create secret generic supabase-jwt \
  --from-literal=JWT_JWKS_URL='http://<auth-sidecar>:8001/auth/jwks' \
  --from-literal=JWT_AUD='authenticated' \
  --from-literal=JWT_ISS='https://erp.example.com/auth'
kubectl create secret generic justerp-migrate \
  --from-literal=databaseUrl='postgresql://postgres:…@…/postgres'
```

To use your own Secrets, point the `database.*.existingSecret` /
`s3.*.existingSecret` entries (and `supabase.jwtSecretRef`) at them —
the Deployments and the migrate Job pick up whatever names you set.
Keep them pointed at `secrets.*` while `externalSecrets.enabled: true`.

## Upgrade

```bash
helm upgrade justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

The `migrate` Job re-runs first (pre-upgrade hook, weight -5); Helm
waits for it to complete before the new `api`/`worker` pods roll out,
so migrations land before new pods take traffic. Drops and renames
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
customer's Supabase project:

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
