# Development and test image: plain Postgres 17 plus pgTAP and pg_prove.
#
# Used by docker-compose.yml, CI and the per-ticket harness. Production needs
# no custom image: any Postgres 17 with pgcrypto hosts JustERP; pgTAP is only
# for `erp db test`.
FROM postgres:17-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      postgresql-17-pgtap \
      libtap-parser-sourcehandler-pgtap-perl \
 && rm -rf /var/lib/apt/lists/*
