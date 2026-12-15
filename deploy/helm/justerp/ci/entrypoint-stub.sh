#!/bin/sh
# Stub backend entrypoint: mirrors the `erp build` entrypoint contract
# (`ERP_ROLE=api|worker|migrate`) without needing a database.
set -eu
case "${ERP_ROLE:-api}" in
  api) exec python /srv/health-stub.py ;;
  worker) exec sleep infinity ;;
  migrate) echo "stub migrate: erp db migrate, erp modules upgrade $*"; exit 0 ;;
  *) echo "unknown ERP_ROLE: $ERP_ROLE (want api|worker|migrate)" >&2; exit 1 ;;
esac
