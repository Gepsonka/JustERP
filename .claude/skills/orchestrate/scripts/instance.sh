# The shared local services of every ticket, review and the dev setup. Source this file after common.sh; do not run it.
#
# The maintainer's database rule (1 Dec 2026): ONE Postgres instance on this machine, and every use gets its own
# database in it (justerp_issue_<n>, justerp_review_<n>, justerp_dev). A stale database is dropped and recreated;
# the instance itself is never reset. The platform roles (erp_engine, erp_worker, erp_auth) are cluster-wide: the
# migrations create them idempotently and nothing here ever drops them.
#
# - Postgres: container `justerp-pg` (db/Dockerfile: postgres:17 plus pgTAP), 127.0.0.1:55432, volume justerp-pg-data.
# - RustFS (S3): container `justerp-rustfs`, 127.0.0.1:55400 (console 55401), volume justerp-rustfs-data; one bucket
#   per use. Never another project's storage (the MinIO other projects keep on :9000 in particular).
PG_CONTAINER="justerp-pg"
PG_PORT="${ORCH_PG_PORT:-55432}"
PG_IMAGE="justerp-postgres:17"
PG_VOLUME="justerp-pg-data"
# Local-only defaults of the development image (not secrets; the port listens on 127.0.0.1 only).
PG_HOST="127.0.0.1:$PG_PORT"
PG_ADMIN="postgresql://postgres:postgres@$PG_HOST"

S3_CONTAINER="justerp-rustfs"
S3_PORT="${ORCH_S3_PORT:-55400}"
S3_CONSOLE_PORT=$((S3_PORT + 1))
S3_VOLUME="justerp-rustfs-data"
S3_IMAGE="rustfs/rustfs:1.0.4"   # the version docker-compose.yml pins
# The dev credentials of docker-compose.yml (not secrets; the container listens on 127.0.0.1 only).
S3_KEY="justerp"; S3_SECRET="justerp-local-dev-only"

# One lock per machine (not per checkout: every worktree's harness shares the instance). Held while the shared
# services are created and while a database is migrated, so two tickets' first `up` cannot both create the
# container or race on the cluster-wide roles the first migration creates. mkdir is atomic; the holder's pid is
# recorded so a lock left by a killed process is broken instead of blocking forever.
INSTANCE_LOCK="${ORCH_INSTANCE_LOCK:-$HOME/.cache/justerp/instance.lock}"
instance_lock() {
  local waited=0 holder
  mkdir -p "$(dirname "$INSTANCE_LOCK")"
  until mkdir "$INSTANCE_LOCK" 2>/dev/null; do
    holder="$(cat "$INSTANCE_LOCK/pid" 2>/dev/null || true)"
    if [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; then
      echo "breaking a stale instance lock of pid $holder" >&2
      rm -rf "$INSTANCE_LOCK"
      continue
    fi
    waited=$((waited + 1))
    [[ "$waited" -lt 600 ]] || { echo "instance lock still held by pid ${holder:-?} after 10 minutes" >&2; return 1; }
    sleep 1
  done
  echo "$$" > "$INSTANCE_LOCK/pid"
}
instance_unlock() { rm -rf "$INSTANCE_LOCK"; }

container_running() { docker ps --format '{{.Names}}' | grep -qx "$1"; }
container_exists() { docker ps -a --format '{{.Names}}' | grep -qx "$1"; }
port_in_use() { lsof -nP -iTCP:"$1" -sTCP:LISTEN > /dev/null 2>&1; }

# Start (or reuse) the shared Postgres. $1: a checkout whose db/Dockerfile builds the image the first time.
ensure_pg_instance() {
  local src="${1:-$ROOT}" i
  if ! container_running "$PG_CONTAINER"; then
    if container_exists "$PG_CONTAINER"; then
      docker start "$PG_CONTAINER" > /dev/null
    else
      if ! docker image inspect "$PG_IMAGE" > /dev/null 2>&1; then
        docker build -q -t "$PG_IMAGE" "$src/db" > /dev/null || { echo "cannot build $PG_IMAGE" >&2; return 1; }
      fi
      port_in_use "$PG_PORT" && { echo "port $PG_PORT is in use" >&2; return 1; }
      # Another ticket may be creating it at the same moment: losing that race is fine.
      docker run -d --name "$PG_CONTAINER" --restart unless-stopped -p "127.0.0.1:$PG_PORT:5432" \
        -e POSTGRES_PASSWORD=postgres -v "$PG_VOLUME:/var/lib/postgresql/data" "$PG_IMAGE" > /dev/null 2>&1 \
        || container_exists "$PG_CONTAINER" || { echo "cannot start $PG_CONTAINER" >&2; return 1; }
    fi
  fi
  # Over TCP: the image's first-start init runs a socket-only server that must not count as ready.
  for i in $(seq 1 60); do
    docker exec "$PG_CONTAINER" pg_isready -q -h 127.0.0.1 -U postgres && return 0
    sleep 1
  done
  echo "$PG_CONTAINER is not ready" >&2
  return 1
}

# Start (or reuse) the shared RustFS.
ensure_s3_instance() {
  container_running "$S3_CONTAINER" && return 0
  if container_exists "$S3_CONTAINER"; then docker start "$S3_CONTAINER" > /dev/null; return; fi
  port_in_use "$S3_PORT" && { echo "port $S3_PORT is in use" >&2; return 1; }
  docker run -d --name "$S3_CONTAINER" --restart unless-stopped \
    -p "127.0.0.1:$S3_PORT:9000" -p "127.0.0.1:$S3_CONSOLE_PORT:9001" \
    -e RUSTFS_ADDRESS=":9000" -e RUSTFS_CONSOLE_ADDRESS=":9001" -e RUSTFS_CONSOLE_ENABLE=true \
    -e RUSTFS_ACCESS_KEY="$S3_KEY" -e RUSTFS_SECRET_KEY="$S3_SECRET" \
    -v "$S3_VOLUME:/data" "$S3_IMAGE" > /dev/null 2>&1 || container_exists "$S3_CONTAINER"
}

# SQL as the instance superuser, on the maintenance database unless -d says otherwise.
pg_admin() { docker exec -i "$PG_CONTAINER" psql -U postgres -v ON_ERROR_STOP=1 -qAt "$@"; }

valid_database_name() { [[ "$1" =~ ^justerp_(issue|review)_[0-9]+$|^justerp_dev$ ]]; }
database_exists() { [[ "$(pg_admin -c "select 1 from pg_database where datname = '$1'")" == 1 ]]; }
drop_database() {
  valid_database_name "$1" || { echo "refusing to drop database $1" >&2; return 1; }
  pg_admin -c "drop database if exists \"$1\" with (force)"
}
create_database() {
  valid_database_name "$1" || { echo "refusing to create database $1" >&2; return 1; }
  pg_admin -c "create database \"$1\""
}

# Create (exists is fine) or remove ($1 = create|remove) bucket $2 on OUR RustFS only.
s3_bucket() {
  local action="$1" bucket="$2" src="${3:-$ROOT}" i
  for i in $(seq 1 30); do
    if ( cd "$src" && S3_ENDPOINT_URL="http://127.0.0.1:$S3_PORT" S3_ACCESS_KEY="$S3_KEY" S3_SECRET_KEY="$S3_SECRET" \
         uv run --all-packages --all-groups python - "$action" "$bucket" <<'PY' ) 2>/dev/null
import os, sys
import boto3
from botocore.exceptions import ClientError
action, bucket = sys.argv[1], sys.argv[2]
endpoint = os.environ["S3_ENDPOINT_URL"]
assert endpoint.startswith("http://127.0.0.1:") and not endpoint.endswith(":9000"), endpoint
client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=os.environ["S3_ACCESS_KEY"],
                      aws_secret_access_key=os.environ["S3_SECRET_KEY"], region_name="us-east-1")
try:
    if action == "create":
        client.create_bucket(Bucket=bucket)
    else:
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            keys = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if keys:
                client.delete_objects(Bucket=bucket, Delete={"Objects": keys})
        client.delete_bucket(Bucket=bucket)
except ClientError as exc:
    if exc.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists", "NoSuchBucket"):
        raise
PY
    then return 0; fi
    [[ "$action" == remove ]] && return 1
    sleep 1
  done
  return 1
}
