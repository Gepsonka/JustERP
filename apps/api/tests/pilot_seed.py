"""Seed a pilot tenant on a live stack (issue #58).

Pytest covers the same steps hermetically through
:mod:`pilot_fixture` (fake JWTs, ``auth.users`` rows with a dummy
hash); this script is the live-stack twin for the Playwright
``e2e-live`` project: it creates real Supabase Auth users through the
Auth Admin API, the same ``core`` rows, the same module enablement
through the activation service, and the same master data through the
real HTTP API surface (in-process app with the request identity
overridden, like the pytest suite).

Prints nothing secret: stdout carries only the slug, the tenant id,
the enabled modules and the row counts. Passwords arrive via
``PILOT_PASSWORD`` (one password for every pilot user in the live run)
and are never printed, logged or written.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import UUID

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_core.modules.activation import plan_enable
from erp_core.modules.lifecycle import apply_enable_plan
from pilot_fixture import (
    PILOT_MODULES,
    PILOT_ROLES,
    app_for,
    seed_pilot_masters,
)


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"missing required env var {name}")
    return value


def _auth_request(
    base_url: str, key: str, method: str, path: str, payload: dict[str, object] | None = None
) -> dict[str, object]:
    data = json.dumps(payload or {}).encode() if payload is not None else None
    request = urllib.request.Request(
        f"{base_url}/auth/v1/admin{path}",
        data=data,
        method=method,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read().decode()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:300]
        raise SystemExit(f"auth admin API {method} {path}: {exc.code} {detail}") from exc
    except OSError as exc:
        raise SystemExit(f"cannot reach auth admin API at {base_url}: {exc}") from exc
    parsed = json.loads(body) if body else {}
    if not isinstance(parsed, dict):
        raise SystemExit(f"auth admin API {method} {path}: unexpected response")
    return parsed


def _create_auth_user(base_url: str, key: str, email: str, password: str) -> str:
    response = _auth_request(
        base_url,
        key,
        "POST",
        "/users",
        {"email": email, "password": password, "email_confirm": True},
    )
    user_id = response.get("id")
    if not isinstance(user_id, str) or not user_id:
        raise SystemExit(f"auth admin API did not return a user id: {response!r}")
    return user_id


async def _seed(slug: str, password: str, out: Path | None) -> dict[str, object]:
    database_url = _env("DATABASE_URL")
    supabase_url = _env("SUPABASE_URL").rstrip("/")
    service_key = _env("SUPABASE_SERVICE_ROLE_KEY")
    host = (urllib.parse.urlparse(supabase_url).hostname or "").lower()
    if host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit(f"refusing non-local Supabase URL {supabase_url!r}")

    from erp_core.modules.discovery import discover_modules, load_repo_manifests

    root = Path(__file__).resolve().parents[3]
    conn = await asyncpg.connect(database_url)
    try:
        existing = await conn.fetchval("SELECT id FROM core.tenant WHERE slug = $1", slug)
        if existing is not None:
            raise SystemExit(f"tenant {slug!r} already exists (id {existing})")

        tenant_id = UUID(
            str(
                await conn.fetchval(
                    "INSERT INTO core.tenant (name, slug) VALUES ($1, $2) RETURNING id",
                    f"Pilot {slug}",
                    slug,
                )
            )
        )
        users: dict[str, str] = {}
        assignments: dict[str, list[str]] = {
            "Tenant Admin": ["Tenant Admin"],
            "Sales User": ["Sales User", "Stock User"],
            "Sales Manager": ["Sales Manager", "Stock User"],
            "Purchase User": ["Purchase User", "Stock User"],
            "Purchase Manager": ["Purchase Manager", "Stock User"],
            "Stock User": ["Stock User"],
            "Director": ["Director"],
        }
        role_ids: dict[str, str] = {}
        for role in PILOT_ROLES:
            role_ids[role] = str(
                await conn.fetchval(
                    "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2) RETURNING id",
                    tenant_id,
                    role,
                )
            )
        for role in PILOT_ROLES:
            role_slug = role.replace(" ", "-").lower()
            email = f"{slug}-{role_slug}@pilot-e2e.example"
            auth_id = _create_auth_user(supabase_url, service_key, email, password)
            user_id = UUID(auth_id)
            await conn.execute(
                'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
                user_id,
                tenant_id,
            )
            for granted in assignments[role]:
                await conn.execute(
                    "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
                    tenant_id,
                    user_id,
                    UUID(role_ids[granted]),
                )
            users[role] = email

        manifests = load_repo_manifests(root / "modules")
        plan = plan_enable(set(PILOT_MODULES), set(), manifests)
        outcome = await apply_enable_plan(
            conn, tenant_id=tenant_id, plan=plan, modules=dict(discover_modules())
        )

        admin_member = {
            "tenant_id": tenant_id,
            "user_id": UUID(
                str(
                    await conn.fetchval(
                        "SELECT user_id FROM core.user_role ur JOIN core.role r"
                        " ON r.id = ur.role_id WHERE ur.tenant_id = $1 AND r.name = 'Tenant Admin'",
                        tenant_id,
                    )
                )
            ),
        }
        admin_app = app_for(admin_member, ("Tenant Admin",))
        # Unique master-data run per slug so reruns never collide.
        run_id = slug.replace("pilot-live-", "")[:6] or "live"
        masters = await seed_pilot_masters(admin_app, run_id)

        summary: dict[str, object] = {
            "slug": slug,
            "tenant_id": str(tenant_id),
            "modules": sorted(outcome.enabled),
            "users": users,
            "customer_id": masters["customer"]["id"],
            "supplier_id": masters["supplier"]["id"],
            "item_a_id": masters["item_a"]["id"],
            "item_b_id": masters["item_b"]["id"],
            "warehouse_id": masters["warehouse"]["id"],
        }
        if out is not None:
            out.write_text(json.dumps(summary, indent=2) + "\n")
        return summary
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed a pilot tenant on the live stack.")
    parser.add_argument("--slug", required=True, help="Tenant slug (must be unique per run)")
    parser.add_argument("--out", default="", help="Write the non-secret summary JSON here")
    args = parser.parse_args()
    password = os.environ.get("PILOT_PASSWORD", "")
    if not password:
        raise SystemExit("set PILOT_PASSWORD (one password for every pilot user)")
    summary = asyncio.run(_seed(args.slug, password, Path(args.out) if args.out else None))
    # No secrets on stdout: slug, ids, modules and counts only.
    print(f"pilot tenant {summary['slug']!r} created (id {summary['tenant_id']})")
    print(f"modules enabled: {', '.join(summary['modules'])}")  # type: ignore[arg-type]
    print(f"users: {len(summary['users'])}")  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
