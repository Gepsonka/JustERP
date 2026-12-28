"""Tenant lifecycle against the shared local DB: unique slugs, full cleanup.

Every test seeds its own tenant (slug ``cli-<hex>``) and deletes every row
it created plus the identity user afterwards. Nothing here resets the
database or touches containers.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import urllib.request
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import typer
from erp_cli import service_accounts, tenant
from erp_cli.cli import app
from erp_cli.common import repo_root
from erp_cli.tenant import _load_sample_data
from erp_core import naming
from erp_core.identity import set_identity_directory
from erp_core.kernel.account_admin import hash_secret
from erp_core.kernel.audit import unaudit_table
from erp_core.kernel.catalog_hooks import mark_catalog_hooks_stale
from erp_core.testing.identity import DatabaseIdentityDirectory
from typer.testing import CliRunner, Result

pytestmark = pytest.mark.db


def _slug() -> str:
    return f"cli-{uuid.uuid4().hex[:10]}"


def _auth_headers(key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _auth_get(base_url: str, key: str, user_id: str) -> dict[str, object]:
    request = urllib.request.Request(
        f"{base_url}/internal/v1/users/{user_id}", headers=_auth_headers(key)
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.loads(response.read().decode())
    assert isinstance(body, dict)
    return body


def _auth_delete(base_url: str, key: str, user_id: str) -> None:
    request = urllib.request.Request(
        f"{base_url}/internal/v1/users/{user_id}",
        method="DELETE",
        headers=_auth_headers(key),
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            pass
    except OSError:
        pass


@pytest.fixture
def janitor(admin_dsn: str, auth_admin: tuple[str, str]) -> Iterator[list[str]]:
    """Slugs to remove (rows + auth users) after the test."""
    slugs: list[str] = []
    yield slugs
    base_url, key = auth_admin
    asyncio.run(_cleanup(slugs, admin_dsn, base_url, key))


async def _cleanup(slugs: list[str], owner_dsn: str, base_url: str, key: str) -> None:
    conn = await asyncpg.connect(owner_dsn)
    try:
        for slug in slugs:
            row = await conn.fetchrow("select id from core.tenant where slug = $1", slug)
            if row is None:
                continue
            tenant_id = row["id"]
            users = await conn.fetch(
                "select distinct user_id from core.user_role where tenant_id = $1",
                tenant_id,
            )
            auth_ids = [str(record["user_id"]) for record in users]
            accounts = await conn.fetch(
                "delete from core.service_account where tenant_id = $1 returning auth_user_id",
                tenant_id,
            )
            for account in accounts:
                await asyncio.to_thread(_auth_delete, base_url, key, str(account["auth_user_id"]))
            await conn.execute('delete from core."user" where id = any($1::uuid[])', auth_ids)
            await conn.execute("delete from crm.customer where tenant_id = $1", tenant_id)
            await conn.execute("delete from core.naming_counter where tenant_id = $1", tenant_id)
            await conn.execute("delete from core.tenant where id = $1", tenant_id)
            for auth_id in auth_ids:
                await asyncio.to_thread(_auth_delete, base_url, key, auth_id)
    finally:
        await conn.close()


def _create(
    runner: CliRunner,
    cli_env: dict[str, str],
    slug: str,
    email: str,
    *extra: str,
    password_input: str | None = "Test-pw-12345678\n",
) -> Result:
    args = ["tenant", "create", slug, "--admin-email", email, *extra]
    if password_input is not None:
        args.append("--password-stdin")
    result = runner.invoke(app, args, input=password_input, env=cli_env)
    assert result.exit_code == 0, result.output
    return result


async def _tenant_id(owner_dsn: str, slug: str) -> uuid.UUID:
    conn = await asyncpg.connect(owner_dsn)
    try:
        row = await conn.fetchrow("select id from core.tenant where slug = $1", slug)
        assert row is not None
        return uuid.UUID(str(row["id"]))
    finally:
        await conn.close()


def test_create_provisions_login(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
    auth_admin: tuple[str, str],
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    result = _create(runner, cli_env, slug, email)
    assert slug in result.output
    assert "Test-pw-12345678" not in result.output
    base_url, key = auth_admin

    async def check() -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            tenant = await conn.fetchrow("select id from core.tenant where slug = $1", slug)
            assert tenant is not None
            tenant_id = tenant["id"]
            role = await conn.fetchrow(
                "select id from core.role where tenant_id = $1 and name = 'Tenant Admin'",
                tenant_id,
            )
            assert role is not None
            user = await conn.fetchrow(
                'select id, active_tenant_id from core."user"'
                " where id = (select user_id from core.user_role"
                " where tenant_id = $1 and role_id = $2)",
                tenant_id,
                role["id"],
            )
            assert user is not None
            assert str(user["active_tenant_id"]) == str(tenant_id)
            modules = {
                record["module"]
                for record in await conn.fetch(
                    "select module from meta.tenant_module"
                    " where tenant_id = $1 and state = 'enabled'",
                    tenant_id,
                )
            }
            assert {"crm"} <= modules
            auth_user = await asyncio.to_thread(_auth_get, base_url, key, str(user["id"]))
            assert auth_user.get("email") == email
            assert auth_user.get("email_verified") is True
        finally:
            await conn.close()

    asyncio.run(check())


def test_create_prints_generated_password_once(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    args = ["tenant", "create", slug, "--admin-email", email]
    result = runner.invoke(app, args, env=cli_env)
    assert result.exit_code == 0, result.output
    match = re.search(r"shown once, never stored\): (\S+)", result.output or "")
    assert match is not None
    assert (result.output or "").count(match.group(1)) == 1


def test_create_is_idempotent(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email)
    second = runner.invoke(
        app,
        ["tenant", "create", slug, "--admin-email", email, "--password-stdin"],
        input="Another-pw-1\n",
        env=cli_env,
    )
    assert second.exit_code == 0, second.output
    assert "already exists" in (second.output or "")

    async def count() -> int:
        conn = await asyncpg.connect(admin_dsn)
        try:
            return int(
                await conn.fetchval("select count(*) from core.tenant where slug = $1", slug)
            )
        finally:
            await conn.close()

    assert asyncio.run(count()) == 1


def test_create_enables_dependencies_first(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    result = _create(runner, cli_env, slug, email, "--modules", "crm")
    output = result.output or ""
    assert "modules enabled: crm" in output


def test_enable_disable_flow(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email, "--modules", "crm")

    # The kernel needs no enablement.
    kernel = runner.invoke(app, ["tenant", "enable", slug, "core"], env=cli_env)
    assert kernel.exit_code != 0
    assert "kernel" in (kernel.output or "").lower()

    enabled = runner.invoke(app, ["tenant", "enable", slug, "masterdata"], env=cli_env)
    assert enabled.exit_code == 0, enabled.output
    assert "module masterdata enabled" in (enabled.output or "")

    again = runner.invoke(app, ["tenant", "enable", slug, "masterdata"], env=cli_env)
    assert again.exit_code == 0, again.output

    disabled = runner.invoke(app, ["tenant", "disable", slug, "masterdata"], env=cli_env)
    assert disabled.exit_code == 0, disabled.output
    assert "disabled (data kept)" in (disabled.output or "")

    redundant = runner.invoke(app, ["tenant", "disable", slug, "masterdata"], env=cli_env)
    assert redundant.exit_code == 0, redundant.output
    assert "already disabled" in (redundant.output or "")

    shown = runner.invoke(app, ["tenant", "show", slug], env=cli_env)
    assert shown.exit_code == 0, shown.output
    body = shown.output or ""
    assert "crm: enabled" in body
    assert "masterdata: disabled" in body
    assert "Tenant Admin" in body
    assert email in body

    listed = runner.invoke(app, ["tenant", "list"], env=cli_env)
    assert listed.exit_code == 0, listed.output
    assert slug in (listed.output or "")


def test_sample_data_loaded_once(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
    engine_dsn: str,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    result = _create(runner, cli_env, slug, email, "--modules", "crm", "--with-sample-data")
    assert "sample data" in (result.output or "")

    async def counts() -> tuple[int, int]:
        owner = await asyncpg.connect(admin_dsn)
        try:
            tenant_id = await _tenant_id(admin_dsn, slug)
            customers = int(
                await owner.fetchval(
                    "select count(*) from crm.customer where tenant_id = $1", tenant_id
                )
            )
            seeds = int(
                await owner.fetchval(
                    "select count(*) from meta.tenant_sample_seed where tenant_id = $1",
                    tenant_id,
                )
            )
            return customers, seeds
        finally:
            await owner.close()

    customers, seeds = asyncio.run(counts())
    assert customers == 8
    assert seeds == 1

    async def reload() -> tuple[int, list[str]]:
        tenant_id = await _tenant_id(admin_dsn, slug)
        owner = await asyncpg.connect(admin_dsn)
        try:
            user_id = uuid.UUID(
                str(
                    await owner.fetchval(
                        "select user_id from core.user_role where tenant_id = $1 limit 1",
                        tenant_id,
                    )
                )
            )
        finally:
            await owner.close()
        engine = await asyncpg.connect(engine_dsn)
        try:
            return await _load_sample_data(engine, tenant_id, user_id, ["crm"], repo_root())
        finally:
            await engine.close()

    rows, files = asyncio.run(reload())
    assert (rows, files) == (0, [])
    customers_after, _ = asyncio.run(counts())
    assert customers_after == 8


SAMPLE_MODULES = ["crm", "inventory", "purchasing", "sales"]


def _load_and_undo(dsn: str, root: Path, query: str) -> list[dict[str, object]]:
    """The rows of ``query`` after loading ``root``'s demo files into a tenant, all rolled back."""

    async def load() -> list[dict[str, object]]:
        conn = await asyncpg.connect(dsn)
        transaction = conn.transaction()
        await transaction.start()
        try:
            tenant_id = uuid.uuid4()
            await conn.execute(
                "insert into core.tenant (id, name, slug) values ($1, 'Sample', $2)",
                tenant_id,
                _slug(),
            )
            for module in SAMPLE_MODULES:
                await conn.execute(
                    "insert into meta.tenant_module (tenant_id, module, state)"
                    " values ($1, $2, 'enabled')",
                    tenant_id,
                    module,
                )
            await _load_sample_data(conn, tenant_id, uuid.uuid4(), SAMPLE_MODULES, root)
            return [dict(row) for row in await conn.fetch(query, tenant_id)]
        finally:
            await transaction.rollback()
            await conn.close()

    return asyncio.run(load())


def test_sample_links_name_their_record_by_title(installed: list[str], admin_dsn: str) -> None:
    """The demo order and quotation are complete documents, not drafts without a party."""
    rows = _load_and_undo(
        admin_dsn,
        repo_root(),
        "select s.supplier_name as party from purchasing.purchase_order o"
        " join purchasing.supplier s on s.tenant_id = o.tenant_id and s.id = o.supplier"
        " where o.tenant_id = $1 union all"
        " select c.customer_name from sales.quotation q"
        " join crm.customer c on c.tenant_id = q.tenant_id and c.id = q.customer"
        " where q.tenant_id = $1 order by party",
    )
    assert [row["party"] for row in rows] == ["Acme Manufacturing", "Acme Steel Supply"]


def _write_demo(root: Path, suppliers: str) -> None:
    demo = root / "modules" / "purchasing" / "demo"
    demo.mkdir(parents=True)
    (demo / "01_suppliers.yaml").write_text(f"entity: purchasing.Supplier\nrows: {suppliers}\n")
    (demo / "02_orders.yaml").write_text(
        "entity: purchasing.PurchaseOrder\nrows:\n  - { supplier: Twin, order_date: 2026-01-15 }\n"
    )


def test_a_sample_link_ignores_deleted_records(
    tmp_path: Path, installed: list[str], admin_dsn: str
) -> None:
    gone = "{ supplier_name: Twin, deleted_at: 2026-01-01T00:00:00Z }"
    _write_demo(tmp_path, f"[{gone}, {{ supplier_name: Twin, tax_id: live }}]")
    rows = _load_and_undo(
        admin_dsn,
        tmp_path,
        "select s.tax_id from purchasing.purchase_order o join purchasing.supplier s"
        " on s.tenant_id = o.tenant_id and s.id = o.supplier where o.tenant_id = $1",
    )
    assert rows == [{"tax_id": "live"}]


@pytest.mark.parametrize(
    ("target", "found"),
    [("[]", "no purchasing.Supplier"), ("twice", "more than one purchasing.Supplier")],
)
def test_a_sample_link_needs_exactly_one_record(
    tmp_path: Path,
    installed: list[str],
    admin_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    found: str,
) -> None:
    rows = target
    if target == "twice":
        # Supplier names are unique; two suppliers may share an email.
        rows = "[{ supplier_name: A, email: Twin }, { supplier_name: B, email: Twin }]"
        original = tenant._compiled_demo_entity

        async def titled_by_email(*args: Any) -> Any:
            return (await original(*args)).model_copy(update={"title_field": "email"})

        monkeypatch.setattr(tenant, "_compiled_demo_entity", titled_by_email)
    _write_demo(tmp_path, rows)
    message = rf"02_orders\.yaml: rows\[0\]: supplier: {re.escape(found)} is titled 'Twin'"
    with pytest.raises(typer.BadParameter, match=message):
        _load_and_undo(admin_dsn, tmp_path, "select $1::uuid")


def test_sample_data_uses_naming_series(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
    engine_dsn: str,
) -> None:
    """Sample names come from the naming allocator: 8 rows take CUST-00001..08
    and the next allocated name (as the API would allocate it) is CUST-00009.
    """
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email, "--modules", "crm", "--with-sample-data")

    async def customer_names() -> list[str]:
        owner = await asyncpg.connect(admin_dsn)
        try:
            tenant_id = await _tenant_id(admin_dsn, slug)
            rows = await owner.fetch(
                "select name from crm.customer where tenant_id = $1 order by name",
                tenant_id,
            )
            return [str(record["name"]) for record in rows]
        finally:
            await owner.close()

    async def run_all() -> tuple[list[str], str, list[str]]:
        first = await customer_names()
        owner = await asyncpg.connect(admin_dsn)
        try:
            tenant_id = await _tenant_id(admin_dsn, slug)
            user_id = uuid.UUID(
                str(
                    await owner.fetchval(
                        "select user_id from core.user_role where tenant_id = $1 limit 1",
                        tenant_id,
                    )
                )
            )
        finally:
            await owner.close()
        engine = await asyncpg.connect(engine_dsn)
        try:
            async with engine.transaction():
                await engine.execute("select set_config('app.user_id', $1, true)", str(user_id))
                allocated = await naming.allocate_name(
                    engine,
                    tenant_id=tenant_id,
                    series="CUST-.#####",
                    gap_free=True,
                )
                await engine.execute(
                    "insert into crm.customer"
                    " (tenant_id, name, customer_name, owner_id, created_by)"
                    " values ($1, $2, 'Ninth Customer', $3, $3)",
                    tenant_id,
                    allocated,
                    user_id,
                )
        finally:
            await engine.close()
        last = await customer_names()
        return first, allocated, last

    first_names, ninth, all_names = asyncio.run(run_all())
    assert first_names == [f"CUST-{i:05d}" for i in range(1, 9)]
    assert ninth == "CUST-00009"
    assert len(all_names) == 9


def test_enable_runs_hooks_with_module_services(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
) -> None:
    """Issue #348: Sales seeds its print formats through ``printing.formats`` from the CLI too."""
    for module in ("printing", "sales"):
        install = runner.invoke(app, ["modules", "install", module], env=cli_env)
        assert install.exit_code == 0, install.output
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email, "--modules", "crm")
    printing = runner.invoke(app, ["tenant", "enable", slug, "printing"], env=cli_env)
    assert printing.exit_code == 0, printing.output
    sales = runner.invoke(app, ["tenant", "enable", slug, "sales"], env=cli_env)
    assert sales.exit_code == 0, sales.output

    async def _sales_formats() -> set[str]:
        tenant_id = await _tenant_id(admin_dsn, slug)
        conn = await asyncpg.connect(admin_dsn)
        try:
            rows = await conn.fetch(
                "select entity_key from printing.print_format"
                " where tenant_id = $1 and entity_key like 'sales.%'",
                tenant_id,
            )
            return {str(row["entity_key"]) for row in rows}
        finally:
            await conn.close()

    assert asyncio.run(_sales_formats()) == {
        "sales.Quotation",
        "sales.SalesOrder",
        "sales.DeliveryNote",
    }


def test_create_audits_the_seeded_chart(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
) -> None:
    """``erp tenant create --modules accounting``: every seeded account is audited (#357)."""
    # As if this process never loaded the catalogue: only the CLI's enable
    # path (catalog hooks before on_install) can audit the seed.
    unaudit_table("accounting.account")
    mark_catalog_hooks_stale()
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email, "--modules", "accounting")

    async def counts() -> tuple[int, int]:
        tenant_id = await _tenant_id(admin_dsn, slug)
        conn = await asyncpg.connect(admin_dsn)
        try:
            accounts = await conn.fetchval(
                "select count(*) from accounting.account where tenant_id = $1", tenant_id
            )
            audited = await conn.fetchval(
                "select count(*) from audit.change_log where tenant_id = $1"
                " and entity = 'accounting.account' and action = 'insert'",
                tenant_id,
            )
            return int(accounts), int(audited)
        finally:
            await conn.close()

    accounts, audited = asyncio.run(counts())
    assert accounts > 0
    assert audited == accounts


@pytest.fixture
def fake_sidecar() -> Iterator[tuple[str, dict[str, str]]]:
    """A sidecar with users of its own: its URL and ``{id: email}``."""
    users: dict[str, str] = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            size = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(size))
            if self.path == "/internal/v1/users":
                user_id = str(uuid.uuid4())
                users[user_id] = body["email"]
                self._answer({"id": user_id})
            else:
                assert self.path == "/internal/v1/users/lookup"
                known = [
                    {"id": i, "email": users[i], "email_verified": True}
                    for i in body["ids"]
                    if i in users
                ]
                self._answer({"users": known})

        def do_DELETE(self) -> None:
            users.pop(self.path.rsplit("/", 1)[1], None)
            self._answer({})

        def _answer(self, payload: dict[str, object]) -> None:
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            """No request lines in the test output."""

    with ThreadingHTTPServer(("127.0.0.1", 0), _Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", users
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def no_test_directory() -> Iterator[None]:
    """Without the pytest plugin's directory, as in production: it reads the database
    directly and would hide which sidecar the kernel write hook asks.
    """
    set_identity_directory(None)
    try:
        yield
    finally:
        set_identity_directory(DatabaseIdentityDirectory())


# Port 1 on loopback: nothing listens, like the wrong sidecar.
@pytest.mark.parametrize("environment_url", [None, "http://127.0.0.1:1"])
@pytest.mark.usefixtures("installed", "no_test_directory")
def test_create_asks_the_sidecar_the_option_names(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    admin_dsn: str,
    fake_sidecar: tuple[str, dict[str, str]],
    environment_url: str | None,
) -> None:
    url, users = fake_sidecar
    slug = _slug()
    janitor.append(slug)
    env = {**cli_env, "AUTH_INTERNAL_URL": environment_url, "AUTH_INTERNAL_SECRET": "fake"}
    result = runner.invoke(
        app,
        [
            *("tenant", "create", slug, "--admin-email", f"{slug}@example.com"),
            *("--password-stdin", "--modules", "crm", "--auth-internal-url", url),
        ],
        input="Test-pw-12345678\n",
        env=env,
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert list(users.values()) == [f"{slug}@example.com"]
    asyncio.run(_tenant_id(admin_dsn, slug))


@pytest.mark.usefixtures("installed", "no_test_directory")
def test_show_asks_the_sidecar_the_option_names(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    fake_sidecar: tuple[str, dict[str, str]],
) -> None:
    """Like ``create`` (issue #397): the environment names one that does not answer."""
    url, _ = fake_sidecar
    slug = _slug()
    janitor.append(slug)
    env = {**cli_env, "AUTH_INTERNAL_URL": "http://127.0.0.1:1", "AUTH_INTERNAL_SECRET": "fake"}
    created = runner.invoke(
        app,
        [
            *("tenant", "create", slug, "--admin-email", f"{slug}@example.com"),
            *("--password-stdin", "--auth-internal-url", url),
        ],
        input="Test-pw-12345678\n",
        env=env,
    )
    assert created.exit_code == 0, (created.output, created.exception)
    shown = runner.invoke(app, ["tenant", "show", slug, "--auth-internal-url", url], env=env)
    assert shown.exit_code == 0, (shown.output, shown.exception)
    assert f"{slug}@example.com" in shown.output


# --- Suspending and reopening (issue #397) ------------------------------------


@pytest.fixture
def bare_tenant(admin_dsn: str) -> Iterator[str]:
    """A tenant with nobody in it: suspending needs no sign-in service."""
    slug = _slug()

    async def run(statement: str) -> None:
        conn = await asyncpg.connect(admin_dsn)
        try:
            await conn.execute(statement, slug)
        finally:
            await conn.close()

    asyncio.run(run("insert into core.tenant (name, slug) values ($1, $1)"))
    try:
        yield slug
    finally:
        asyncio.run(
            run(
                "delete from audit.change_log where tenant_id ="
                " (select id from core.tenant where slug = $1)"
            )
        )
        asyncio.run(run("delete from core.tenant where slug = $1"))


async def _status_and_log(dsn: str, slug: str) -> tuple[str, list[tuple[str, dict[str, object]]]]:
    conn = await asyncpg.connect(dsn)
    try:
        status = await conn.fetchval("select status from core.tenant where slug = $1", slug)
        rows = await conn.fetch(
            "select action, diff from audit.change_log where entity = 'core.tenant'"
            " and document_id = (select id from core.tenant where slug = $1)"
            " and action in ('suspend', 'resume') order by created_at, id",
            slug,
        )
    finally:
        await conn.close()
    return status, [(row["action"], json.loads(row["diff"])) for row in rows]


def test_suspend_and_resume_with_a_reason(
    runner: CliRunner, cli_env: dict[str, str], bare_tenant: str, admin_dsn: str
) -> None:
    def invoke(command: str, *args: str) -> Result:
        return runner.invoke(app, ["tenant", command, bare_tenant, *args], env=cli_env)

    assert invoke("suspend").exit_code != 0
    assert invoke("suspend", "--reason", "  ").exit_code != 0
    assert asyncio.run(_status_and_log(admin_dsn, bare_tenant)) == ("active", [])

    done = invoke("suspend", "--reason", "unpaid since May")
    assert done.exit_code == 0, done.output
    assert "now suspended" in done.output
    again = invoke("suspend", "--reason", "twice")
    assert again.exit_code == 0
    assert "already suspended" in again.output
    assert "suspended" in runner.invoke(app, ["tenant", "list"], env=cli_env).output
    assert invoke("resume", "--reason", "paid").exit_code == 0

    assert asyncio.run(_status_and_log(admin_dsn, bare_tenant)) == (
        "active",
        [
            (
                "suspend",
                {"status": {"old": "active", "new": "suspended"}, "reason": "unpaid since May"},
            ),
            ("resume", {"status": {"old": "suspended", "new": "active"}, "reason": "paid"}),
        ],
    )


def test_an_unknown_tenant_is_not_suspended(runner: CliRunner, cli_env: dict[str, str]) -> None:
    result = runner.invoke(
        app, ["tenant", "suspend", _slug(), "--reason", "typing error"], env=cli_env
    )
    assert result.exit_code != 0
    assert "unknown tenant" in result.output


# --- Service accounts (issue #412) -------------------------------------------


def _service_account(
    runner: CliRunner, cli_env: dict[str, str], command: str, *args: str
) -> Result:
    return runner.invoke(app, ["service-account", command, *args], env=cli_env)


async def _secrets(owner_dsn: str, slug: str) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(owner_dsn)
    try:
        rows: list[asyncpg.Record] = await conn.fetch(
            "select a.id, a.name, a.scopes, a.granted_by, s.secret_hash, s.expires_at"
            " from core.service_account a join core.tenant t on t.id = a.tenant_id"
            " join core.service_account_secret s on s.account_id = a.id"
            " where t.slug = $1 order by s.created_at",
            slug,
        )
        return rows
    finally:
        await conn.close()


def _printed(output: str, label: str) -> str:
    match = re.search(rf"^{label}.*: (\S+)$", output, re.MULTILINE)
    assert match is not None, output
    return match.group(1)


def test_service_account_gets_scopes_and_secrets_shown_once(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email)
    who = ("--granted-by", email)
    scope = ("--scope", "crm.Customer=create,write")

    first = _service_account(runner, cli_env, "create", slug, "Web shop", *who, *scope)
    assert first.exit_code == 0, first.output
    # A name is one account however it is typed.
    second = _service_account(runner, cli_env, "issue-secret", slug, "web SHOP", *who)
    assert second.exit_code == 0, second.output

    before, after = asyncio.run(_secrets(admin_dsn, slug))
    assert _printed(first.output, "client_id") == str(before["id"])
    assert before["secret_hash"] == hash_secret(_printed(first.output, "client_secret"))
    assert after["secret_hash"] == hash_secret(_printed(second.output, "client_secret"))
    assert json.loads(before["scopes"]) == [
        {"entity": "crm.Customer", "actions": ["read", "create", "write"], "field_levels": []}
    ]
    # The earlier secret ends after the overlap, the new one stays.
    assert before["expires_at"] is not None
    assert after["expires_at"] is None


async def _deactivate_everybody(owner_dsn: str, slug: str) -> None:
    conn = await asyncpg.connect(owner_dsn)
    try:
        await conn.execute(
            "update core.tenant_member m set is_active = false, deactivated_at = now()"
            " from core.tenant t where t.id = m.tenant_id and t.slug = $1",
            slug,
        )
    finally:
        await conn.close()


def test_nobody_who_left_answers_for_a_service_account(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
    clean: Any,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email)
    asyncio.run(_deactivate_everybody(admin_dsn, slug))

    result = _service_account(runner, cli_env, "create", slug, "Web shop", "--granted-by", email)
    assert result.exit_code != 0
    assert "not an active member" in clean(result.output)
    assert asyncio.run(_secrets(admin_dsn, slug)) == []


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (("--granted-by", "nobody@example.com"), "not an active member"),
        (("--scope", "crm.Customer"), "write it as"),
        (("--scope", "crm.Customer=fly"), "unknown action"),
        (("--scope", "crm.Nothing=read"), "not a record type an account can use"),
        (("--scope", "crm.Customer=submit"), "can't be submitted"),
        (("--scope", "webhooks.WebhookSubscription=read"), "not a record type an account can use"),
    ],
)
def test_service_account_refusals_leave_nothing(
    runner: CliRunner,
    cli_env: dict[str, str],
    janitor: list[str],
    installed: list[str],
    needs_auth: None,
    admin_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    clean: Any,
    args: tuple[str, ...],
    reason: str,
) -> None:
    slug, email = _slug(), f"{_slug()}@example.com"
    janitor.append(slug)
    _create(runner, cli_env, slug, email)
    made: list[str] = []
    dropped: list[str] = []
    create_user, delete_user = tenant._create_auth_user, tenant._delete_auth_user

    def creating(*call: Any) -> str:
        made.append(create_user(*call))
        return made[-1]

    def deleting(base_url: str, key: str, user_id: str) -> None:
        delete_user(base_url, key, user_id)
        dropped.append(user_id)

    monkeypatch.setattr(service_accounts, "_create_auth_user", creating)
    monkeypatch.setattr(service_accounts, "_delete_auth_user", deleting)

    result = _service_account(
        runner, cli_env, "create", slug, "Web shop", "--granted-by", email, *args
    )
    assert result.exit_code != 0
    assert reason in clean(result.output)
    assert asyncio.run(_secrets(admin_dsn, slug)) == []
    assert dropped == made
