#!/usr/bin/env bash
# Remove JustERP's own unused Docker leftovers, with their volumes and networks, to save disk space and load:
# the per-ticket stacks (`justerp-b<N>`: Supabase containers, the private RustFS `justerp-b<N>-rustfs`, their
# volumes and network) whose ticket no longer has an active state directory (merged and cleaned up, archived,
# or dropped), and any exited JustERP container. A ticket that is running, in review, failed or held keeps its
# stack. NEVER touches anything that is not named like a JustERP ticket stack: other projects' containers
# (for example chapek-platform) and the main dev stack `justerp` are out of reach unless --include-main.
#
# The Docker daemon is slow when many stacks run, so this makes one listing call per resource type and removes in
# batches (a few calls in total instead of one per container).
# Usage: prune-docker.sh [--dry-run] [--include-main] [--df]
#   --df   also print `docker system df` before and after (slow on a busy machine)
set -euo pipefail
ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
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
[[ -z "$df" ]] || { echo "== docker disk usage before"; docker system df; }

# One call each: every container (id, name, state, supabase project label), every volume, every network.
containers="$(docker ps -a --format '{{.ID}}|{{.Names}}|{{.State}}|{{.Label "com.supabase.cli.project"}}')"
volumes="$(docker volume ls --format '{{.Name}}')"
networks="$(docker network ls --format '{{.Name}}')"

# Ticket stacks: from the label and from leftover volume names (a stack whose containers are gone).
projects="$( { awk -F'|' '$4 ~ /^justerp-b[0-9]+$/ {print $4}' <<<"$containers"
               sed -nE 's/^supabase_[a-z_]+_(justerp-b[0-9]+)$/\1/p; s/^(justerp-b[0-9]+)-rustfs-data$/\1/p' <<<"$volumes"
               sed -nE 's/^supabase_network_(justerp-b[0-9]+)$/\1/p' <<<"$networks"; } | sort -u)"

rm_containers=(); rm_volumes=(); rm_networks=(); orphans=0
for project in $projects; do
  issue="${project#justerp-b}"
  if [[ -d "$ROOT/.orchestrator/issue-$issue" ]]; then
    echo "keep   $project (ticket #$issue is active: $(cat "$ROOT/.orchestrator/issue-$issue/status" 2>/dev/null || echo unknown))"
    continue
  fi
  echo "orphan $project (no active ticket #$issue)"
  orphans=$((orphans + 1))
  while IFS='|' read -r id name _state label; do
    [[ "$label" == "$project" || "$name" == "$project-rustfs" ]] && rm_containers+=("$id")
  done <<<"$containers"
  while IFS= read -r v; do
    [[ "$v" =~ ^supabase_[a-z_]+_${project}$ || "$v" == "$project-rustfs-data" ]] && rm_volumes+=("$v")
  done <<<"$volumes"
  grep -qx "supabase_network_$project" <<<"$networks" && rm_networks+=("supabase_network_$project")
done

# Exited JustERP containers of active tickets (never other projects').
while IFS='|' read -r id name state _label; do
  if [[ "$state" =~ ^(exited|dead|created)$ && "$name" =~ ^(supabase_[a-z_]+_justerp-b[0-9]+|justerp-b[0-9]+-rustfs)$ ]]; then
    already=""; for c in "${rm_containers[@]:-}"; do [[ "$c" == "$id" ]] && already=1; done
    [[ -n "$already" ]] || { echo "exited $name"; rm_containers+=("$id"); }
  fi
done <<<"$containers"

# The main dev stack only on request.
if [[ -n "$main" ]]; then
  echo "== main dev stack (explicitly requested)"
  while IFS='|' read -r id _name _state label; do [[ "$label" == "justerp" ]] && rm_containers+=("$id"); done <<<"$containers"
  while IFS= read -r v; do [[ "$v" =~ ^supabase_[a-z_]+_justerp$ ]] && rm_volumes+=("$v"); done <<<"$volumes"
  grep -qx "supabase_network_justerp" <<<"$networks" && rm_networks+=("supabase_network_justerp")
fi

# Batched removal: containers first (volumes and networks are in use until then).
[[ ${#rm_containers[@]} -eq 0 ]] || run docker rm -f "${rm_containers[@]}"
[[ ${#rm_volumes[@]} -eq 0 ]] || run docker volume rm "${rm_volumes[@]}"
[[ ${#rm_networks[@]} -eq 0 ]] || run docker network rm "${rm_networks[@]}"

echo "orphaned ticket stacks: $orphans, containers removed: ${#rm_containers[@]}, volumes: ${#rm_volumes[@]}, networks: ${#rm_networks[@]}"
[[ -z "$df" ]] || { echo "== docker disk usage after"; docker system df; }
