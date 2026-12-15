#!/usr/bin/env bash
# Remove JustERP's own unused leftovers to save disk space and load:
# - in the shared instance (instance.sh): the databases `justerp_issue_<N>` and `justerp_review_<N>` and the RustFS
#   buckets `justerp-issue-<N>` of tickets that no longer have an active state directory (merged and cleaned up,
#   archived, or dropped). A ticket that is running, in review, failed or held keeps them. The instance, the RustFS
#   container and the dev database `justerp_dev` are never removed;
# - the legacy per-ticket Supabase stacks of the harness before issue #328 (`justerp-b<N>`: the Supabase CLI's
#   containers, the private RustFS `justerp-b<N>-rustfs`, their volumes and network), whatever their ticket's state:
#   nothing uses them any more;
# - with --include-main also the legacy Supabase dev stack of the main checkout (project `justerp`, for example
#   the container supabase_db_justerp) and its volumes. Its data is lost: dump anything you still need first.
# NEVER touches anything that is not named like a JustERP resource: other projects' containers (for example
# chapek-platform, or the MinIO on :9000) are out of reach.
#
# The Docker daemon is slow when many containers run, so this makes one listing call per resource type and removes in
# batches (a few calls in total instead of one per container).
# Usage: prune-docker.sh [--dry-run] [--include-main] [--df]
#   --df   also print `docker system df` before and after (slow on a busy machine)
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/instance.sh"
dry=""; main=""; df=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry=1 ;;
    --include-main) main=1 ;;
    --df) df=1 ;;
    *) echo "usage: prune-docker.sh [--dry-run] [--include-main] [--df]" >&2; exit 2 ;;
  esac
done
run() { if [[ -n "$dry" ]]; then echo "would: $*"; else "$@" > /dev/null 2>&1 && echo "done:  $*" || echo "failed: $*"; fi; }
active() { [[ -d "$ROOT/.orchestrator/issue-$1" ]]; }
[[ -z "$df" ]] || { echo "== docker disk usage before"; docker system df; }

# Ticket databases and buckets in the shared services.
dropped=0
if container_running "$PG_CONTAINER"; then
  for database in $(pg_admin -c "select datname from pg_database where datname ~ '^justerp_(issue|review)_[0-9]+$'"); do
    issue="${database##*_}"
    if active "$issue"; then echo "keep   $database (ticket #$issue is active)"; continue; fi
    echo "orphan $database (no active ticket #$issue)"
    run drop_database "$database"; dropped=$((dropped + 1))
  done
fi
if container_running "$S3_CONTAINER"; then
  for bucket in $( cd "$ROOT" && S3_ENDPOINT_URL="http://127.0.0.1:$S3_PORT" S3_ACCESS_KEY="$S3_KEY" S3_SECRET_KEY="$S3_SECRET" \
      uv run --all-packages --all-groups python - <<'PY' 2>/dev/null || true
import os
import boto3
endpoint = os.environ["S3_ENDPOINT_URL"]
assert endpoint.startswith("http://127.0.0.1:") and not endpoint.endswith(":9000"), endpoint
client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=os.environ["S3_ACCESS_KEY"],
                      aws_secret_access_key=os.environ["S3_SECRET_KEY"], region_name="us-east-1")
for bucket in client.list_buckets().get("Buckets", []):
    print(bucket["Name"])
PY
  ); do
    [[ "$bucket" =~ ^justerp-issue-([0-9]+)$ ]] || continue
    issue="${BASH_REMATCH[1]}"
    active "$issue" && continue
    echo "orphan bucket $bucket (no active ticket #$issue)"
    run s3_bucket remove "$bucket" "$ROOT"
  done
fi

# Legacy Supabase stacks (before #328). One call each: every container (id, name, project label), volume, network.
containers="$(docker ps -a --format '{{.ID}}|{{.Names}}|{{.Label "com.supabase.cli.project"}}')"
volumes="$(docker volume ls --format '{{.Name}}')"
networks="$(docker network ls --format '{{.Name}}')"
legacy='justerp-b[0-9]+'
[[ -z "$main" ]] || legacy='justerp(-b[0-9]+)?'
rm_containers=(); rm_volumes=(); rm_networks=()
while IFS='|' read -r id name label; do
  [[ "$label" =~ ^${legacy}$ || "$name" =~ ^justerp-b[0-9]+-rustfs$ ]] && { echo "legacy $name"; rm_containers+=("$id"); }
done <<<"$containers"
while IFS= read -r v; do
  [[ "$v" =~ ^supabase_[a-z_]+_${legacy}$ || "$v" =~ ^justerp-b[0-9]+-rustfs-data$ ]] && rm_volumes+=("$v")
done <<<"$volumes"
while IFS= read -r n; do
  [[ "$n" =~ ^supabase_network_${legacy}$ ]] && rm_networks+=("$n")
done <<<"$networks"

# Batched removal: containers first (volumes and networks are in use until then).
[[ ${#rm_containers[@]} -eq 0 ]] || run docker rm -f "${rm_containers[@]}"
[[ ${#rm_volumes[@]} -eq 0 ]] || run docker volume rm "${rm_volumes[@]}"
[[ ${#rm_networks[@]} -eq 0 ]] || run docker network rm "${rm_networks[@]}"

echo "orphaned ticket databases: $dropped, legacy containers removed: ${#rm_containers[@]}, volumes: ${#rm_volumes[@]}, networks: ${#rm_networks[@]}"
[[ -z "$df" ]] || { echo "== docker disk usage after"; docker system df; }
