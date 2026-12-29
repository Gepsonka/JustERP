---
title: Self-hosting
sidebar_position: 3
---

This page deploys JustERP from a distribution manifest. Read
[Choosing a distribution](choosing-modules.md) first for what a distribution
contains.

## Prerequisites

Docker with Compose v2, [uv](https://docs.astral.sh/uv/) with Python 3.12+
(`uv python install 3.12`), and Node.js with pnpm 10. The database is plain
PostgreSQL 17: the generated compose file bundles one, or point it at any
Postgres 17 host (self-managed, RDS, Cloud SQL, Neon, ...); JustERP needs
no extension but `pgcrypto`.

To try JustERP without building a distribution, the repository's own
`docker-compose.yml` is the quick start (every module, development images):
`cp .env.example .env`, `docker compose up -d --wait`, then
`docker compose run --rm migrate erp modules install --all` and
`docker compose run --rm migrate erp tenant create demo --admin-email admin@example.com --with-sample-data --allow-remote`;
sign in on http://127.0.0.1:5173. CI runs exactly this as its self-hosting
smoke test.

## The distribution manifest

One YAML file declares the deployment (`justerp.deploy.yaml` in the
repository root by default):

```yaml
apiVersion: justerp/v1
kind: Distribution
name: acme
version: 0.1.0
platform: ">=0.1,<0.2"
modules:
  - name: crm
    source: builtin
image:
  registry: ghcr.io/acme
  name: justerp
```

Every module except the kernel is optional; anything not selected is absent from
the shipped images (see [Choosing a distribution](choosing-modules.md)).
Besides `builtin`, a source can be a local `path`, a `git` URL plus `ref`,
or a `package` from an index. The kernel (`core`) is never listed: it is implicit.

## Building

```bash
erp build
```

Resolution order (ARCH 9.13): the named distribution (`extends:` in the
manifest or `--distribution`), then the deploy file's `modules:`, then
`--modules`, then `--without`; dependencies and auto-install bridges are
added last. The kernel is never listed.

```bash
erp build --distribution minimal                    # kernel only
erp build --distribution standard --modules crm     # standard plus CRM
erp build --distribution standard --modules crm --without webhooks
erp build --modules crm            # core + crm (core is implicit)
erp build --without crm            # everything listed except crm
erp build --out ./build            # generated files go here (default: <manifest-dir>/build)
erp build --frozen                 # fail instead of fetching when the manifest or lock is stale
erp build --push                   # build and push multi-arch images with docker buildx
erp build --strict                 # fail when a named distribution lists a missing module
```

`--modules` and `--without` accept comma-separated names and are repeatable;
`--distribution` names a file in `distributions/`. Other options: `--manifest`
(default `justerp.deploy.yaml`), `--lock`
(default `<manifest-dir>/justerp.lock`), `--repo-root`, `--cache-dir`
(default `~/.cache/erp/build`).

With an up-to-date `justerp.lock` the build runs fully offline and is
reproducible; without `--frozen` it fetches what drifted and writes
the lock. The build generates, under the out directory:

- `Dockerfile.backend` — one multi-stage image for the API, the worker,
  and the migrate job.
- `Dockerfile.web` — the React app with the selected module list baked
  in. It needs no `VITE_*` build args: the SPA calls same-origin `/api`
  and `/auth`, and the bundled nginx proxies `/api/` to the compose `api`
  service and `/auth/` to the `auth` sidecar's public listener, so the
  session cookie stays first-party.
- An `auth` image (`<registry>/<name>-auth:<version>`, from
  `apps/auth/Dockerfile`): the BetterAuth sidecar that owns sign-in,
  sessions and tokens.
- A compose file running the distribution on its own `postgres:17`
  (`db`, data in the `pgdata` volume): `migrate` applies the platform
  migrations (`erp db migrate`) and the module migrations before `api`,
  `worker` and `auth` start; `web` and `rustfs` complete it. It refuses to
  start until `AUTH_SECRET`, `AUTH_INTERNAL_SECRET`, `S3_ACCESS_KEY` and
  `S3_SECRET_KEY` are set (long random values). With the
  `webhooks` module, set `JUSTERP_WEBHOOK_SECRET_KEY` as well (see
  [Configuration](#configuration)). The
  sidecar's ports are not published: `web` reaches the public listener
  (8001) and `api` and `worker` the internal one (8002) on the compose
  network; the sidecar reaches the API's internal listener at
  `http://api:8003` for token claims (never published; only 8000 is). `migrate` also creates and migrates the identity database
  (`justerp_identity`) next to the main one. For an external Postgres set
  `DATABASE_URL` (the application role) and `AUTH_DATABASE_URL` (`erp_auth`
  on the identity database) and drop the `db` service.
- Helm values for the `deploy/helm/justerp` chart (distribution name and
  version, backend/web image repositories and tags, the locked module
  list, modules enabled for new tenants, remote modules, and the auth
  sidecar image). The chart runs the sidecar as its own Deployment; see
  [Kubernetes](kubernetes.md).

## Module Python and system dependencies

Third-party Python libraries live in each module's own `pyproject.toml`:
`erp build` installs each selected module's full locked closure —
transitive dependencies included, pinned with hashes from the platform
lock (no drift) — into the backend image, and none of an unselected
module's. A kernel-only (`minimal`) image therefore carries no `jinja2`
or WeasyPrint beyond the kernel's own needs; adding `printing` adds its
whole closure (`jinja2` plus `markupsafe`, `segno`, `python-barcode` and
the WeasyPrint chain), recorded in `justerp.lock` and covered by the
license check.

System libraries work the same way at build time. A module declares them
in `module.yaml`:

```yaml
system_dependencies:
  debian: [libpango-1.0-0, libpangoft2-1.0-0]
```

The generated `Dockerfile.backend` installs these apt packages for the
selected modules only (`apt-get install` appears only when a selected
module needs it). The printing module needs Pango to typeset PDFs: a
built image with printing renders, while a bare-metal checkout without
Pango (or without the `weasyprint` package) degrades `printing.render`
to unavailable with a clear reason instead of failing — set
`PRINTING_PDF_BACKEND=test-double` for development, or install Pango and
rebuild. Runtime installs cannot add system libraries (see
[Operating through the platform API](platform-api.md)): they validate and
refuse with the missing package names when they are absent.

## Configuration

All services are configured with environment variables; deployments
override every secret from their secrets manager and never commit them.
The names match the settings classes exactly:

| Variable                                                                                                                                                                             | Used by                         | Meaning                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DATABASE_URL`                                                                                                                                                                       | `migrate`, `api`, `worker`, CLI | Postgres URL of the one application role, which owns the database and runs the migrations.                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `IDENTITY_DATABASE_URL`                                                                                                                                                              | `migrate`, CLI                  | Optional: the identity database `erp db migrate` creates and migrates (default: `DATABASE_URL`'s database name plus `_identity`, same role). No service connects to it but the sidecar. `erp db migrate` connects to it first and uses the `postgres` maintenance database only to create it; it refuses a URL that lands on the main database.                                                                                                                                                                               |
| `AUTH_DATABASE_URL`                                                                                                                                                                  | `auth`                          | Identity database URL with the `erp_auth` role (for example `postgresql://erp_auth:…@db:5432/justerp_identity`; grants on its identity tables only; set your own password).                                                                                                                                                                                                                                                                                                                                                   |
| `ENGINE_INTERNAL_URL`                                                                                                                                                                | `auth`                          | Base URL of the API's internal listener the sidecar fetches token claims from (`/internal/v1/token-claims/{user_id}`, bearer `AUTH_INTERNAL_SECRET`); `http://api:8003` in compose. Required once the secret is set.                                                                                                                                                                                                                                                                                                          |
| `AUTH_PUBLIC_URL`, `AUTH_WEB_URL`, `AUTH_TRUSTED_ORIGINS`                                                                                                                            | `auth`                          | Web origin the browser reaches `/auth/` on, where email links land, and extra allowed origins.                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `AUTH_SECRET`                                                                                                                                                                        | `auth`                          | BetterAuth signing and encryption secret; required, server-side only.                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `AUTH_INTERNAL_SECRET`                                                                                                                                                               | `auth`, `api`, `worker`, CLI    | Bearer secret for both internal APIs: the sidecar's `/internal/v1` (user administration and sign-in data) and the API's token-claims endpoint; both refuse every call while it is unset.                                                                                                                                                                                                                                                                                                                                      |
| `AUTH_INTERNAL_URL`                                                                                                                                                                  | `api`, `worker`, CLI            | Where the engine reaches the sidecar's internal admin API (default `http://127.0.0.1:8002`).                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `AUTH_SIGNUP_ENABLED`, `AUTH_REQUIRE_EMAIL_VERIFICATION`                                                                                                                             | `auth`                          | Public sign-up (default off) and email verification (default on). Invitations are refused while sign-up is on without verification.                                                                                                                                                                                                                                                                                                                                                                                           |
| `AUTH_SIGN_IN_RATE_LIMIT`                                                                                                                                                            | `auth`                          | Sign-in attempts per client address per minute (default 10), shared by all replicas.                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `AUTH_SERVICE_TOKEN_RATE_LIMIT`                                                                                                                                                      | `auth`                          | Tokens per [service account](../administration/service-accounts.md), and refused token requests per client address, per minute (default 30), shared by all replicas.                                                                                                                                                                                                                                                                                                                                                          |
| `AUTH_HOST`, `AUTH_PORT`                                                                                                                                                             | `auth`                          | Public listener (default `127.0.0.1:8001`): only `/health` and `/auth/*`; the reverse proxy forwards `/auth/` here.                                                                                                                                                                                                                                                                                                                                                                                                           |
| `AUTH_INTERNAL_HOST`, `AUTH_INTERNAL_PORT`                                                                                                                                           | `auth`                          | Internal listener (default `127.0.0.1:8002`): only `/health` and `/internal/v1/*`. Keep it private; never publish or proxy it.                                                                                                                                                                                                                                                                                                                                                                                                |
| `ENGINE_INTERNAL_HOST`, `ENGINE_INTERNAL_PORT`                                                                                                                                       | `api`                           | The API's internal listener for the token-claims endpoint (host default `127.0.0.1`; `0.0.0.0` and `8003` in compose). Bound at startup: a taken port stops the API. Unset port: no listener, so the sidecar cannot mint tokens. Keep it private; never publish or proxy it. One worker process per API (scale with replicas).                                                                                                                                                                                                |
| `AUTH_TRUSTED_PROXIES`                                                                                                                                                               | `auth`                          | Addresses or IPv4 CIDRs (comma-separated, empty by default) whose `X-Forwarded-For` is believed; list your reverse proxy, or every sign-in counts against the proxy's address.                                                                                                                                                                                                                                                                                                                                                |
| `JWT_JWKS_URL`                                                                                                                                                                       | `api`                           | JWKS endpoint the API verifies tokens against (the sidecar's `/auth/jwks`).                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `JWT_ISS`                                                                                                                                                                            | `api`, `auth`                   | Token issuer; the same value on both (for example `http://127.0.0.1:5173/auth`).                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `JWT_AUD`                                                                                                                                                                            | `api`                           | Expected audience (`authenticated` by default).                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `VITE_API_URL`, `VITE_AUTH_URL`                                                                                                                                                      | `web` (dev only)                | Vite dev proxy targets for `/api/` and `/auth/` (defaults `http://127.0.0.1:8000` and `http://127.0.0.1:8001`); not needed for built images.                                                                                                                                                                                                                                                                                                                                                                                  |
| `WORKER_BATCH_SIZE`, `WORKER_POLL_INTERVAL_SECONDS`, `WORKER_POOL_MAX_SIZE`, `WORKER_QUEUES`                                                                                         | `worker`                        | Outbox dispatcher and queue tuning. A worker runs one job of a queue at a time, up to `CHILD_PROCESSES` of the queue `long` and three webhook deliveries. To run more, run more workers. `WORKER_QUEUES` is a JSON list; without it a worker takes all four queues: `default`, `long`, `events` and `webhooks`. If you share them out between workers, put each queue in one of the lists: the work of a queue in none of them never runs. A worker logs `no worker takes the work of these queues` a minute after it starts. |
| `CUSTOM_ENTITY_MAX_COUNT`, `CUSTOM_ENTITY_MAX_CHARACTERS`, `CUSTOM_ENTITY_MAX_CHOICES`                                                                                               | `api`                           | How many entities a company can make in the app (default 200), how long one definition can be (default 200000 characters) and how many choices a field can have (default 500).                                                                                                                                                                                                                                                                                                                                                |
| `JUSTERP_WEBHOOK_SECRET_KEY`                                                                                                                                                         | `api`, `worker`, CLI            | Encrypts the signing secrets of outgoing [webhooks](../administration/webhooks.md#the-servers-key); the same value everywhere. Make one with `openssl rand -base64 32 \| tr '+/' '-_'` and keep it with your backups. Without it only webhooks do not work.                                                                                                                                                                                                                                                                   |
| `LOG_LEVEL`                                                                                                                                                                          | `api`, `worker`                 | Log level on stderr (default `INFO`). See [Logs](#logs).                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `WORKER_SHUTDOWN_GRACE_SECONDS`                                                                                                                                                      | `worker`                        | How long a stopping worker lets the job in hand finish before cancelling it (default 5). See [Stopping the worker](#stopping-the-worker).                                                                                                                                                                                                                                                                                                                                                                                     |
| `WORKER_STOP_GRACE_PERIOD`                                                                                                                                                           | compose                         | How long Compose waits before it kills a stopping worker (default `30s`). Keep it at least 5 seconds above `WORKER_SHUTDOWN_GRACE_SECONDS`.                                                                                                                                                                                                                                                                                                                                                                                   |
| `WORKER_HEALTH_PORT`                                                                                                                                                                 | `worker`                        | Port of the worker's `/health` and `/ready`. Not set: no port. The compose files set 8004. See [When the database is away](#when-the-database-is-away).                                                                                                                                                                                                                                                                                                                                                                       |
| `CHILD_PROCESSES`                                                                                                                                                                    | `api`, `worker`                 | How many processes for heavy work, such as previews and PDFs, one container runs at once (default 2), and so how many prints a worker makes at once. A tenant gets one for each kind of work. With 1, a single print waits for a running batch.                                                                                                                                                                                                                                                                               |
| `PRINTING_PDF_MEMORY_MB`                                                                                                                                                             | `worker`                        | The most memory in MiB one PDF may take (default 2048, at least 256). A worker needs `CHILD_PROCESSES` times that for the largest prints. A print that needs more ends with "needs too much memory".                                                                                                                                                                                                                                                                                                                          |
| `S3_ENDPOINT_URL`, `S3_BUCKET`                                                                                                                                                       | `api`, `worker`                 | S3-compatible file storage and bucket name. The compose files bring RustFS for it. The API creates the bucket at boot.                                                                                                                                                                                                                                                                                                                                                                                                        |
| `S3_PUBLIC_URL`                                                                                                                                                                      | `api`, `worker`                 | Where browsers reach the storage, for example `https://files.example.com`. See [Files](#files). Empty: the same as `S3_ENDPOINT_URL`.                                                                                                                                                                                                                                                                                                                                                                                         |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION`                                                                                                                                        | `api`, `worker`                 | Storage credentials and region. Override every secret from your secrets manager and never commit them.                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `JUSTERP_SMTP_HOST`, `JUSTERP_SMTP_PORT`, `JUSTERP_SMTP_USERNAME`, `JUSTERP_SMTP_PASSWORD`, `JUSTERP_SMTP_USE_STARTTLS`, `JUSTERP_SMTP_FROM_ADDRESS`, `JUSTERP_SMTP_TIMEOUT_SECONDS` | `auth`, `worker`                | The mail relay, for sign-in mail and notifications. Without a host no mail is sent.                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `JUSTERP_WEBHOOK_ALLOW_HOSTS`                                                                                                                                                        | `api`, `worker`                 | Host names, addresses and ranges in your own network that [webhooks](../administration/webhooks.md#receiver-requirements) may be sent to (comma-separated).                                                                                                                                                                                                                                                                                                                                                                   |
| `JUSTERP_MODULE_STORE`                                                                                                                                                               | `api`, `worker`                 | Shared persistent volume for runtime-installed module Python libs (default `/data/module-store` in the image; empty means the per-process temp dir, dev only). API and worker must mount the same volume or the worker never sees what the API installed.                                                                                                                                                                                                                                                                     |

Each `api` process keeps the entities it has read lately, up to a fixed size. With 240
entities of 100,000 characters each it levelled off at about 600 MB, against about 200 MB
without any. Plan that much for every process if your companies make many large entities.

The generated Compose file passes on every setting that JustERP and the modules in the
distribution read, also those that aren't in this table
([`settings` in `module.yaml`](../authoring/definition.md) names a module's). Put them into a
`.env` file next to it, or into the environment of `docker compose`. In
the Helm chart `CHILD_PROCESSES` and `PRINTING_PDF_MEMORY_MB` are `childProcesses` and
`printingPdfMemoryMb`. A value that is not a whole number above zero
counts as not set, with a warning in the log.

Local-dev defaults for all of these live in `.env.example`. Two details
matter when pointing at a real stack:

- `JWT_ISS` must equal the `iss` claim the sidecar mints, so set the same
  value on `auth` and `api` (locally `http://127.0.0.1:5173/auth`);
  `JWT_JWKS_URL` only needs to be reachable from inside the container.
- Invitation, verification and password-recovery mail goes through the
  same `JUSTERP_SMTP_*` relay as notifications; set it on the `auth`
  service too. Without SMTP, invitations are created but not delivered.
- Only the public listener (`AUTH_PORT`) sits behind your reverse proxy,
  and that proxy, and only that proxy, must be listed in
  `AUTH_TRUSTED_PROXIES` so the sign-in
  rate limit sees real client addresses. The internal listener
  (`AUTH_INTERNAL_PORT`) must stay on a private network reachable by the
  API, the worker and the CLI only. The same goes for the API's internal
  listener (`ENGINE_INTERNAL_PORT`, token claims for the sidecar): reachable
  by the sidecar only, never published or proxied. The public API port does
  not serve `/internal/*`. The API runs one worker process per container
  because of that listener; scale with more containers, not `--workers`.
- The API, the worker, the migrations and the CLI share one database role
  (`DATABASE_URL`). Use a dedicated role that owns the database (and the
  identity database) and is not a superuser. `erp_auth` should be able to
  connect to the identity database only. The migrations take care of
  that: the identity migration revokes `PUBLIC`'s `CONNECT` on the identity
  database and grants it to `erp_auth`, and platform migration
  `0005_privileges.sql` revokes `PUBLIC`'s `CONNECT` on the main
  database and grants it to the application role. Which part of the backend may reach which tables is enforced
  in the backend, not by Postgres grants.
- The secrets in `.env.example` are local-dev defaults that everybody can read: the
  passwords of the application role and `erp_auth`, `AUTH_SECRET`,
  `AUTH_INTERNAL_SECRET`, `S3_SECRET_KEY` and `JUSTERP_WEBHOOK_SECRET_KEY`. Set your own
  from your secrets manager, for example
  `ALTER ROLE erp_auth WITH PASSWORD '<secret from vault>';`. With the repository's own
  Compose file, put this password into `AUTH_DATABASE_PASSWORD` as well, encoded for a
  URL if it has special characters. The API, the worker and
  the sign-in service each name those still in use in one warning when they start.

## Files

Attachments, prints and exports are kept in an S3 storage. The generated Compose file
brings one of its own: `rustfs`, with its data in the volume `rustfs-data`. Back this
volume up together with the database. `S3_ACCESS_KEY` and `S3_SECRET_KEY` are its
credentials; there is no default, so choose them before the first start.

Browsers upload and download directly at the storage, with links that are valid for a
short time. They need an address for it that works from outside:

- `S3_PUBLIC_URL` is this address. The default, `http://127.0.0.1:9000`, only works on
  the server itself. For everybody else publish port 9000 through your reverse proxy
  under a name of its own, such as `https://files.example.com`. The proxy must pass the
  `Host` header on unchanged, because the links are signed for it. If the app uses
  HTTPS, the storage needs it too.
- `AUTH_WEB_URL` is the web app's address. The storage accepts uploads from pages of
  this address only.

To use another S3 storage, set `S3_ENDPOINT_URL` and drop the `rustfs` service and the
dependency on it. Allow `PUT` and `GET` from the web app's address in its CORS rules.
`S3_PUBLIC_URL` is only needed when browsers reach it under another address than the
server does.

`WEB_PORT`, `API_PORT` and `RUSTFS_PORT` change the published ports (8080, 8000, 9000).
With another web port, `AUTH_PUBLIC_URL`, `AUTH_WEB_URL` and `JWT_ISS` have to name it
as well.

## When the database is away

The worker waits for the database and goes on by itself, also when it starts
before the database does. It tries again after 1 second, then after longer
pauses of up to 30 seconds, and logs one line when the database is gone and one
when it is back. Restarting the worker isn't needed.

Jobs that ran when the connection broke start again from the beginning, usually
within a minute after the database is back. This doesn't count as a failed
attempt. If the network breaks without a word, a job can also reach its own time
limit first; that attempt counts.

Set `WORKER_HEALTH_PORT` to let the worker answer two addresses. The compose
files and the Helm chart use port 8004 inside the container:

| Address   | Answers 200 when                                               |
| --------- | -------------------------------------------------------------- |
| `/health` | the worker runs                                                |
| `/ready`  | the worker runs and has the database; otherwise it answers 503 |

The worker logs the first answer of `/ready` and every change of it: `/ready answers
503:` comes with the reason. If a container is unhealthy and its worker logged no answer
at all, the health check itself doesn't get to ask. In a Compose file of your own, write
the check as `CMD-SHELL`: Podman 4 splits the arguments of a list at their spaces.

Keep the port private. Alert on `/ready`, but don't restart the worker because
of it.

A faulty job can block the whole worker. After five minutes the worker logs the
job's name and ends itself with an error, so whatever runs it must start it
again. The compose files do that with `restart: on-failure`. In rare cases, such as a
deadlock in a library, the worker can't end itself. Then its container stays `unhealthy`,
and Compose does nothing about it: restart it with `docker compose restart worker`.

## Stopping the worker

On `SIGTERM` (`docker compose stop`, a restart, a new release) the worker
takes no new work, waits up to `WORKER_SHUTDOWN_GRACE_SECONDS` for the job in
hand and exits. A job that needs longer is rolled back and runs again from the
start after about a minute. Jobs the worker had taken from the queue but not
started go back as soon as the job in hand has ended, so another worker or the
next start can pick them up. If a job ignores the cancellation and keeps
running, the worker ends itself by force, and those wait about a minute too.

The compose files give the worker a `stop_grace_period` of 30 seconds. If you
raise `WORKER_SHUTDOWN_GRACE_SECONDS` above 25, raise
`WORKER_STOP_GRACE_PERIOD` with it (at least the grace period plus 5 seconds,
for example `WORKER_SHUTDOWN_GRACE_SECONDS=60` and
`WORKER_STOP_GRACE_PERIOD=65s`), or Docker kills the worker first. With your
own process manager, allow the same margin before it sends `SIGKILL`.

## Logs

The API and the worker log to stderr (`docker compose logs api worker`), one
line each as `LEVEL: logger: message`: the worker when its loops start and
stop, what it dispatched and what its jobs did, the API what it could not do.
Set `LOG_LEVEL` to `DEBUG`, `INFO` (the default), `WARNING`, `ERROR` or
`CRITICAL` for both. The API's web server adds its own lines, one per request
with the path but without the query string.

Values from your data that a database error quotes are replaced by
`[left out]`. Postgres writes them to its own log, so protect that one too.

## First boot

```bash
cd build   # what `erp build` wrote; the repository's own Compose file is for development
docker compose up -d --build --wait   # db, migrate (platform + modules), auth, api, worker, web
# The CLI from the backend image, on the compose network (the sidecar is `auth`):
docker compose run --rm --entrypoint erp \
  -e AUTH_INTERNAL_URL=http://auth:8002 -e AUTH_INTERNAL_SECRET \
  migrate tenant create demo --admin-email admin@example.com --with-sample-data --allow-remote
```

After a new release, `docker compose run --rm migrate` upgrades the database
again (platform first, then modules; never against a shared database).

`erp tenant create` provisions the admin user through the sidecar, so it
needs `AUTH_INTERNAL_URL` and `AUTH_INTERNAL_SECRET` (or
`--auth-internal-url`; add `--allow-remote` for a non-local sidecar).
Right after a start it waits up to a minute for the sidecar and says so.
`--with-sample-data` loads each enabled module's `demo/*.yaml` rows once
per tenant on the same `DATABASE_URL`.

If `erp tenant create` gives up, it deletes the account it may have made. If that fails too, it
names the account. Delete it before you try again, or the address counts as
taken:

```bash
docker compose exec auth node -e 'fetch("http://127.0.0.1:8002/internal/v1/users/" + process.argv[1], {
  method: "DELETE", headers: { authorization: `Bearer ${process.env.AUTH_INTERNAL_SECRET}` },
}).then((answer) => console.log(answer.status))' ACCOUNT_ID   # 204: gone
```

### Lost name lookups

The Compose files set `dns_opt: ["timeout:1", "attempts:5"]` on the JustERP
services, and the Helm chart sets the same as `dnsConfig`. A name lookup whose
packet gets lost is then repeated after 1 second. The usual 5 seconds are as
long as the services wait for each other. Keep the setting if you write your
own files. In an image based on Alpine use `timeout:5`: there it limits the
whole lookup, not one attempt.

Podman as Ubuntu 24.04 ships it loses lookups when a container starts or
stops, `compose run` included, for two reasons:

- Its name server drops queries while it reloads (aardvark-dns before 1.11).
- The address of its network can change when a one-shot container goes
  (netavark before 1.9). The other containers keep asking the old address and
  find no names for about 8 seconds. The sign-in service waits longer than
  that for the engine, but other requests can fail in that time. Run them
  again, or use a newer Podman. Fixed addresses for `db`, `api` and `auth`
  would avoid the lookups. The Compose files don't set them: every address
  has to be changed along with `JUSTERP_COMPOSE_SUBNET`, and a service with a fixed
  address can't run twice.

The bundled nginx looks `api` and `auth` up again every 5 seconds. If you
recreate one of them, it is reached at its new address within that time,
without a restart of `web`. While the name server doesn't answer, nginx goes on
with the last address. It asks the name servers in the container's
`/etc/resolv.conf`. If you replace `nginx.conf`, keep the two `upstream`
blocks: nginx looks a name written into `proxy_pass` up only once, when it
starts. They need nginx 1.27.3 or newer; building the web image tests this.

The web image also runs with a read-only file system or as another user, such
as `nginx` (101). Give it a writable `/run` and `/var/cache/nginx`: nginx keeps
its configuration and its temporary files there.

## When the sign-in service is away

The API checks access tokens with the public keys of the sign-in service
(`auth`). It asks for them every 10 minutes, and at once when a token names a
key it doesn't know.

If `auth` doesn't answer, the API goes on with the keys it has for up to one
hour after it last got them. That is as long as a token lives, so older keys
would only fit tokens that have expired. After that, and for keys it doesn't
know, it answers `503` with `Retry-After`. Nobody is signed out: the web app
says that the service is briefly unavailable, keeps what was typed, and tries
again.

Whoever signs out in that time leaves the app at once, but their session on the
server only ends when `auth` answers. The app repeats the sign-out until then
and says so on the sign-in page. Nobody is signed in with the old session in
the meantime, also not after a reload.

Administrators can deactivate and remove members in that time. The member is out
at once, and their sessions are ended when `auth` is back.

### Withdrawing a signing key

A key that you delete is still accepted by a running API, for up to 10
minutes while `auth` answers and up to one hour while it doesn't. If a key
may have been stolen, withdraw it at once:

1. Delete the keys from the identity database. The sign-in service makes a
   new one for the next token.

   ```bash
   docker compose exec db psql -U postgres -d justerp_identity \
     -c 'DELETE FROM identity.jwks;'
   ```

2. Restart every API process, so that none knows the old key any more:
   `docker compose restart api`, or on Kubernetes
   `kubectl rollout restart deployment/justerp-api`. The old key is refused
   once the last old pod is gone.

People stay signed in, and the web app fetches a new token by itself. The
private keys are stored encrypted with `AUTH_SECRET`. If that may be known
too, change it before step 1 and restart `auth`; everybody then has to sign
in again.

## Upgrading

See [Upgrading](upgrading.md) for module upgrades and metadata checks.

## Switching off the service worker

The web app installs a small service worker so that it can be added to a
phone's home screen. If a release ever ships a broken one, removing
`sw.js` is not enough, because browsers keep the worker they have.
Replace the file in the web image instead and release again:

```bash
cp apps/web/scripts/retired-sw.js dist/sw.js   # dist is the web root
```

The next time somebody opens the app, this worker deletes the stored app
files and unregisters itself. The app works without it. Your web server
must answer 404 for a missing `/sw.js`, not the app's page; the bundled
nginx configuration does.

## Runtime frontend modules

Self-hosted images keep the build-time path: `erp build` bakes every
module's frontend into the web app, and installing a module means
rebuilding. A self-hosting operator may additionally publish a
module's frontend bundle to a running platform without rebuilding —
useful for first-party modules developed out of band:

```bash
pnpm --filter @justerp/module-crm build:bundle   # produces frontend/dist/
erp modules publish-frontend crm                 # validate + publish
```

The Platform API install/upgrade job publishes `frontend/dist`
automatically when the module ships it, and uninstall removes the
files. The API and the CLI must point at the same bundle store: set
`JUSTERP_FRONTEND_BUNDLES_DIR` to a shared volume (or a path both
reach) or published bundles 404 on serve. The serving route needs no
change to the reverse proxy — same-origin `/api` traffic already
proxies to the API, and the page CSP stays `script-src 'self'`.

Trust on a self-hosted install defaults to trusting installed
bundles: signatures are verified when present but not required.
To require them, set `JUSTERP_FRONTEND_SIGNING_REQUIRED=1` with the
active public key in `JUSTERP_FRONTEND_SIGNING_PUBLIC_KEY` (PEM) and
its id in `JUSTERP_FRONTEND_SIGNING_KEY_ID`. Rotation: generate a new
key pair, publish bundles signed with the new key, then put the old
public key in `JUSTERP_FRONTEND_SIGNING_PREVIOUS_PUBLIC_KEY` for one
grace period so bundles signed with either key verify; bundles carry
their `keyId`, and the record keeps the latest one. Remove the
previous key once every bundle is re-signed.
