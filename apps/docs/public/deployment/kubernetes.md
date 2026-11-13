---
title: Kubernetes
sidebar_position: 5
---

Deploy a distribution built by `erp build` to Kubernetes with the
`deploy/helm/justerp` chart: `api` Deployment + HPA, one `worker`
Deployment per queue pool, `web` Deployment, a `migrate` Job that runs
before new pods take traffic, Ingress with TLS, probes on `/health`,
and PodDisruptionBudgets.

## Install

```bash
erp build --out ./build
helm install justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

`build/helm-values.yaml` is generated: images, modules, and module
defaults. `my-env-values.yaml` is yours: Supabase URL, S3, host, TLS.
See the [chart README](https://github.com/Gepsonka/JustERP/tree/master/deploy/helm/justerp#readme)
for the full values reference.

## Secrets

Secrets are never in values. Pre-create them (key names are
configurable; or set `externalSecrets.enabled: true` with External
Secrets Operator installed):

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

Supabase stays external (Cloud or self-hosted). For object storage,
point `s3` at any S3 endpoint or enable the bundled RustFS subchart
(`rustfs.enabled: true`).

## Upgrade

```bash
helm upgrade justerp deploy/helm/justerp \
  -f build/helm-values.yaml \
  -f my-env-values.yaml
```

The `migrate` Job re-runs first as a pre-upgrade hook; Helm waits for
it before the new pods roll out. Schema changes must still follow the
expand/contract rule. One release per customer gives a
[dedicated tenant tier](../administration/modules.md)-style deployment
pointing at that customer's Supabase project.
