"""Seed a pilot tenant on a live stack (issue #58).

Pytest covers the same steps hermetically through
:mod:`pilot_fixture` (fake JWTs, ``identity.user`` rows without a
password); this script is the live-stack twin for the Playwright
``e2e-live`` project: it creates real identity users through the auth
sidecar's internal API, the same ``core`` rows, the same module enablement
through the activation service, and the same master data through the
real HTTP API surface (in-process app with the request identity
overridden, like the pytest suite).

Prints nothing secret: stdout carries only the slug, the tenant id,
the enabled modules and the row counts. Passwords arrive via
``PILOT_PASSWORD`` (one password for every pilot user in the live run)
and are never printed, logged or written.

A failure mid-seed rolls back what it created (Auth users just made,
plus any tenant rows); ``--cleanup <slug>`` deletes a whole run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TypedDict
from uuid import UUID

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pilot_fixture import (
    PILOT_ROLE_GRANTS,
    PILOT_ROLES,
    app_for,
    cleanup_pilot_tenant,
    enable_pilot_modules,
    seed_pilot_masters,
)


class PilotSummary(TypedDict):
    slug: str
    tenant_id: str
    modules: list[str]
    users: dict[str, str]
    customer_id: str
    supplier_id: str
    item_a_id: str
    item_a_name: str
    item_b_id: str
    item_b_name: str
    warehouse_id: str


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"missing required env var {name}")
    return value


#: Development databases other work shares: never seeded without the override.
SHARED_DATABASES = frozenset({"justerp", "justerp_dev"})
#: The legacy dev stack's database port, refused until that stack is retired.
LEGACY_DEV_STACK_PORT = 54322


def _check_database_url(database_url: str) -> None:
    """Refuse non-local hosts and the shared development databases.

    A shell that exports the main checkout's ``.env`` would otherwise
    seed into the shared dev database (``justerp`` from ``.env.example``,
    ``justerp_dev`` on the shared instance, or anything on the legacy dev
    stack's port 54322); set
    ``PILOT_ALLOW_SHARED_STACK=1`` to override explicitly.
    """
    if os.environ.get("PILOT_ALLOW_SHARED_STACK") == "1":
        return
    parsed = urllib.parse.urlparse(database_url)
    host = (parsed.hostname or "").lower()
    if host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit(f"refusing non-local DATABASE_URL host {host!r}")
    if parsed.port == LEGACY_DEV_STACK_PORT:
        raise SystemExit(
            f"refusing shared dev stack port {parsed.port} (the legacy dev database;"
            " set PILOT_ALLOW_SHARED_STACK=1 to override)"
        )
    database = parsed.path.lstrip("/")
    if database in SHARED_DATABASES:
        raise SystemExit(
            f"refusing shared dev stack database {database!r}"
            " (set PILOT_ALLOW_SHARED_STACK=1 to override)"
        )


def _auth_request(
    base_url: str, key: str, method: str, path: str, payload: dict[str, object] | None = None
) -> dict[str, object]:
    data = json.dumps(payload or {}).encode() if payload is not None else None
    request = urllib.request.Request(
        f"{base_url}/internal/v1{path}",
        data=data,
        method=method,
        headers={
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
        {"email": email, "password": password, "email_verified": True},
    )
    user_id = response.get("id")
    if not isinstance(user_id, str) or not user_id:
        raise SystemExit(f"auth admin API did not return a user id: {response!r}")
    return user_id


def _delete_auth_user(base_url: str, key: str, user_id: str) -> None:
    try:
        _auth_request(base_url, key, "DELETE", f"/users/{user_id}")
    except SystemExit as exc:
        print(f"warning: could not delete auth user {user_id}: {exc}", file=sys.stderr)


async def _seed(slug: str, password: str, out: Path | None) -> PilotSummary:
    database_url = _env("DATABASE_URL")
    _check_database_url(database_url)
    auth_url = _env("AUTH_INTERNAL_URL").rstrip("/")
    internal_secret = _env("AUTH_INTERNAL_SECRET")
    host = (urllib.parse.urlparse(auth_url).hostname or "").lower()
    if host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit(f"refusing non-local auth sidecar URL {auth_url!r}")

    conn = await asyncpg.connect(database_url)
    created_auth_ids: list[str] = []
    tenant_id: UUID | None = None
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
        for role in PILOT_ROLES:
            await conn.execute(
                "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                tenant_id,
                role,
            )
        admin_user_id: UUID | None = None
        role_rows = await conn.fetch(
            "SELECT id, name FROM core.role WHERE tenant_id = $1 AND name = ANY($2)",
            tenant_id,
            list(PILOT_ROLES),
        )
        role_ids = {str(r["name"]): r["id"] for r in role_rows}
        for role in PILOT_ROLES:
            role_slug = role.replace(" ", "-").lower()
            email = f"{slug}-{role_slug}@pilot-e2e.example"
            auth_id = _create_auth_user(auth_url, internal_secret, email, password)
            created_auth_ids.append(auth_id)
            user_id = UUID(auth_id)
            if role == "Tenant Admin":
                admin_user_id = user_id
            await conn.execute(
                'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)',
                user_id,
                tenant_id,
            )
            for granted in PILOT_ROLE_GRANTS[role]:
                await conn.execute(
                    "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
                    tenant_id,
                    user_id,
                    role_ids[granted],
                )
            users[role] = email
        assert admin_user_id is not None

        enabled = await enable_pilot_modules(conn, tenant_id)

        admin_member = {"tenant_id": tenant_id, "user_id": admin_user_id}
        admin_app = app_for(admin_member, ("Tenant Admin",))
        # Unique master-data run per slug so reruns never collide.
        run_id = slug.replace("pilot-live-", "")[:6] or "live"
        masters = await seed_pilot_masters(admin_app, run_id)

        summary: PilotSummary = {
            "slug": slug,
            "tenant_id": str(tenant_id),
            "modules": sorted(enabled),
            "users": users,
            "customer_id": masters["customer"]["id"],
            "supplier_id": masters["supplier"]["id"],
            "item_a_id": masters["item_a"]["id"],
            "item_a_name": masters["item_a"]["item_name"],
            "item_b_id": masters["item_b"]["id"],
            "item_b_name": masters["item_b"]["item_name"],
            "warehouse_id": masters["warehouse"]["id"],
        }
        if out is not None:
            out.write_text(json.dumps(summary, indent=2) + "\n")
        created_auth_ids.clear()
        tenant_id = None
        return summary
    except BaseException:
        # core.user rows first, then the identity users through the
        # sidecar; the SQL cleanup below re-deletes the same rows as a
        # no-op.
        user_ids: list[UUID] = []
        if tenant_id is not None:
            try:
                user_rows = await conn.fetch(
                    'SELECT id FROM core."user" WHERE active_tenant_id = $1', tenant_id
                )
                user_ids = [r["id"] for r in user_rows]
                for user_id in user_ids:
                    await conn.execute('DELETE FROM core."user" WHERE id = $1', user_id)
            except Exception as exc:
                print(f"warning: rollback failed for {slug!r}: {exc}", file=sys.stderr)
        for auth_id in created_auth_ids:
            _delete_auth_user(auth_url, internal_secret, auth_id)
        if tenant_id is not None:
            try:
                await cleanup_pilot_tenant(conn, tenant_id, user_ids)
            except Exception as exc:
                print(f"warning: rollback failed for {slug!r}: {exc}", file=sys.stderr)
        raise
    finally:
        await conn.close()


async def _cleanup(slug: str) -> None:
    if not slug.startswith("pilot-"):
        raise SystemExit(f"refusing to clean non-pilot slug {slug!r}")
    database_url = _env("DATABASE_URL")
    _check_database_url(database_url)
    conn = await asyncpg.connect(database_url)
    try:
        tenant_id = await conn.fetchval("SELECT id FROM core.tenant WHERE slug = $1", slug)
        if tenant_id is None:
            print(f"tenant {slug!r} not found; nothing to clean")
            return
        user_rows = await conn.fetch(
            'SELECT id FROM core."user" WHERE active_tenant_id = $1', tenant_id
        )
        # cleanup_pilot_tenant already deletes the identity users in
        # SQL, so no sidecar deletes are needed here.
        await cleanup_pilot_tenant(conn, UUID(str(tenant_id)), [r["id"] for r in user_rows])
        print(f"pilot tenant {slug!r} cleaned")
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed a pilot tenant on the live stack.")
    parser.add_argument("--slug", required=True, help="Tenant slug (must be unique per run)")
    parser.add_argument("--out", default="", help="Write the non-secret summary JSON here")
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Delete the tenant and its Auth users instead of seeding",
    )
    args = parser.parse_args()
    if args.cleanup:
        asyncio.run(_cleanup(args.slug))
        return
    password = os.environ.get("PILOT_PASSWORD", "")
    if not password:
        raise SystemExit("set PILOT_PASSWORD (one password for every pilot user)")
    summary = asyncio.run(_seed(args.slug, password, Path(args.out) if args.out else None))
    # No secrets on stdout: slug, ids, modules and counts only.
    print(f"pilot tenant {summary['slug']!r} created (id {summary['tenant_id']})")
    print(f"modules enabled: {', '.join(summary['modules'])}")
    print(f"users: {len(summary['users'])}")


if __name__ == "__main__":
    main()
