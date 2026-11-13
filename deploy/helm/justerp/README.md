# JustERP Helm chart

Deploys a distribution built by `erp build` (ARCHITECTURE.md §21) to
Kubernetes: `api` Deployment + HPA, one `worker` Deployment per queue
pool, `web` Deployment, `migrate` Job as a pre-install/pre-upgrade
hook, Ingress with TLS, probes on `/health`, PodDisruptionBudgets.
Supabase and S3 stay external values; RustFS ships as an optional
subchart. Secrets come from existing Secrets or External Secrets —
never from values.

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
supabase:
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

Pre-create three Secrets (or set `externalSecrets.enabled: true` with
External Secrets Operator installed — the chart then creates
ExternalSecret objects that materialize the same two Secrets from
your `SecretStore`):

```bash
kubectl create secret generic justerp-backend \
  --from-literal=engineUrl='postgresql://erp_engine:…@…/postgres' \
  --from-literal=workerUrl='postgresql://erp_worker:…@…/postgres' \
  --from-literal=anonKey='…' \
  --from-literal=serviceRoleKey='…' \
  --from-literal=s3AccessKey='…' \
  --from-literal=s3SecretKey='…'
kubectl create secret generic supabase-jwt \
  --from-literal=JWT_JWKS_URL='https://xyz.supabase.co/auth/v1/.well-known/jwks.json' \
  --from-literal=JWT_AUD='authenticated' \
  --from-literal=JWT_ISS='https://xyz.supabase.co/auth/v1'
kubectl create secret generic justerp-migrate \
  --from-literal=databaseUrl='postgresql://postgres:…@…/postgres'
```

Names are configurable (`secrets.*`, `supabase.jwtSecretRef`,
`database.*`, `s3.*`).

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
subchart service. Credentials still come from the `justerp-s3` Secret
(see `charts/rustfs/values.yaml`: `authSecret`).

## Dedicated tenant tier (ARCH §5)

One Helm release per dedicated customer, each pointing at that
customer's Supabase project:

```bash
helm install tenant-acme deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f tenants/acme-values.yaml
```

## Publishing (GHCR OCI)

Releases push the packaged chart to GHCR (see `.github/workflows/helm.yml`):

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
