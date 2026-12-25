"""``erp db revision`` and ``erp db check`` on real databases (issue #365, ADR 0013).

Every test works on a copy of the repository's ``db``, ``schemas`` and
``modules`` metadata, and both commands build their own scratch database next
to the one ``DATABASE_URL`` names, so the shared database is only asked to
create and drop them.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from pathlib import Path

import asyncpg
import pytest
from erp_cli.cli import app
from erp_cli.common import repo_root
from erp_cli.schema import HAND_WRITTEN_MODULES
from typer.testing import CliRunner, Result

pytestmark = pytest.mark.db

#: ``shop`` depends on ``books`` and uses ``extras``, which no build has.
BOOKS = {
    "module.yaml": "name: books\ntitle: Books\nversion: 1.0.0\n",
    "metadata/entities/account.yaml": """\
entity: Account
module: books
table: books.account
label: Account
fields:
  - { name: code, type: data, required: true, unique: true }
""",
}
ORDER = """\
entity: Order
module: shop
table: shop.order_doc
label: Order
fields:
  - { name: customer, type: data, required: true }
  - name: status
    type: select
    options: { choices: [Open, Closed] }
    default: Open
  - { name: total, type: currency, column: { default: 0 } }
  - { name: account, type: link, target: books.Account }
  - { name: extra, type: link, target: extras.Thing }
  - { name: lines, type: table, target: shop.OrderLine }
checks:
  - name: ck_order_doc_total
    expression: total >= 0
indexes:
  - name: ix_order_doc_open
    columns: [customer]
    where: status = 'Open'
"""
SHOP = {
    "module.yaml": """\
name: shop
title: Shop
version: 1.0.0
depends: [books >=1.0]
uses: [{ feature: extras.things, fallback: skip }]
""",
    "metadata/entities/order.yaml": ORDER,
    "metadata/entities/order_line.yaml": """\
entity: OrderLine
module: shop
table: shop.order_line
label: Order line
is_child: true
fields:
  - { name: item, type: data, required: true }
""",
}


class Repo:
    """A scratch checkout and the two commands run against it."""

    def __init__(self, root: Path, dsn: str) -> None:
        self.root = root
        self._options = ["--repo-root", str(root), "--database-url", dsn]

    def write(self, module: str, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / "modules" / module / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def run(self, *args: str) -> Result:
        return CliRunner().invoke(app, ["db", *args, *self._options])

    def revise(self, module: str, message: str) -> str:
        """Generate a revision that must cover every change; returns its SQL."""
        before = set(self.migrations(module))
        result = self.run("revision", module, "-m", message)
        assert result.exit_code == 0, result.output
        [created] = set(self.migrations(module)) - before
        return created.read_text()

    def migrations(self, module: str) -> list[Path]:
        return sorted((self.root / "modules" / module / "migrations").glob("*.sql"))

    def edit_order(self, old: str, new: str) -> None:
        path = self.root / "modules" / "shop" / "metadata" / "entities" / "order.yaml"
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new))


@pytest.fixture
def repo(tmp_path: Path, admin_dsn: str) -> Repo:
    """A checkout with ``books`` and ``shop`` and their initial migrations."""
    for name in ("db", "schemas"):
        shutil.copytree(repo_root() / name, tmp_path / name)
    checkout = Repo(tmp_path, admin_dsn)
    checkout.write("books", BOOKS)
    checkout.write("shop", SHOP)
    for module in ("books", "shop"):
        result = checkout.run("revision", module)
        assert result.exit_code == 0, result.output
    return checkout


def _scratch_databases(dsn: str) -> list[str]:
    async def fetch() -> list[str]:
        connection = await asyncpg.connect(dsn)
        try:
            rows = await connection.fetch(
                "SELECT datname FROM pg_database"
                " WHERE starts_with(datname, current_database() || '_schema_')"
            )
            return [str(row["datname"]) for row in rows]
        finally:
            await connection.close()

    return asyncio.run(fetch())


def test_every_converted_module_matches_its_metadata(admin_dsn: str) -> None:
    """The acceptance test on the repository itself, which CI also runs as a command."""
    result = CliRunner().invoke(app, ["db", "check", "--database-url", admin_dsn])
    assert result.exit_code == 0, result.output
    shipped = {path.parent.name for path in (repo_root() / "modules").glob("*/module.yaml")}
    converted = shipped - HAND_WRITTEN_MODULES
    assert {"crm", "invoicing"} <= converted
    assert f"migrations match the metadata: {', '.join(sorted(converted))}" in result.output
    # The list may only shrink: every name on it is a real module.
    assert shipped >= HAND_WRITTEN_MODULES


def test_initial_migrations_match_and_leave_no_database_behind(repo: Repo, admin_dsn: str) -> None:
    result = repo.run("check")
    assert result.exit_code == 0, result.output
    assert "migrations match the metadata: books, shop" in result.output
    again = repo.run("revision", "shop", "-m", "nothing")
    assert again.exit_code == 0
    assert "already match" in again.output
    assert [path.name for path in repo.migrations("shop")] == ["0001_init.sql"]
    assert _scratch_databases(admin_dsn) == []


def test_generation_is_reproducible(repo: Repo) -> None:
    [first] = repo.migrations("shop")
    text = first.read_text()
    first.unlink()
    assert repo.run("revision", "shop").exit_code == 0
    assert first.read_text() == text


def test_foreign_keys_follow_the_dependency(repo: Repo) -> None:
    [path] = repo.migrations("shop")
    sql = path.read_text()
    assert (
        "ADD CONSTRAINT fk_order_doc_account FOREIGN KEY(tenant_id, account)"
        " REFERENCES books.account (tenant_id, id) ON DELETE RESTRICT"
    ) in sql
    assert "fk_order_doc_extra" not in sql
    repo.write("shop", {"module.yaml": "name: shop\ntitle: Shop\nversion: 1.0.0\n"})
    for command in (["check"], ["revision", "shop", "-m", "x"]):
        result = repo.run(*command)
        assert result.exit_code == 1
        assert "neither depends on 'books' nor uses" in result.output


def _replace(old: str, new: str) -> Callable[[Repo], None]:
    return lambda repo: repo.edit_order(old, new)


#: Every kind of metadata change, and the statement that brings the database along.
CHANGES = {
    "added field": (
        _replace("fields:\n", "fields:\n  - { name: note, type: text }\n"),
        "ALTER TABLE shop.order_doc ADD COLUMN note TEXT;",
    ),
    "option list": (
        _replace("[Open, Closed]", "[Open, Closed, Lost]"),
        "CHECK (status IN ('Open', 'Closed', 'Lost'))",
    ),
    "default": (
        _replace("default: Open", "default: Closed"),
        "ALTER COLUMN status SET DEFAULT 'Closed'",
    ),
    "required": (
        _replace("type: data, required: true }", "type: data }"),
        "ALTER COLUMN customer DROP NOT NULL",
    ),
    "unique flag": (
        _replace("type: data, required: true }", "type: data, required: true, unique: true }"),
        "CREATE UNIQUE INDEX uq_order_doc_tenant_id_customer",
    ),
    "type": (
        _replace("name: total, type: currency", "name: total, type: int"),
        "ALTER COLUMN total TYPE BIGINT",
    ),
    "check": (
        _replace("total >= 0", "total > -1"),
        "ADD CONSTRAINT ck_order_doc_total CHECK (total > -1)",
    ),
    "index predicate": (
        _replace("where: status = 'Open'", "where: status = 'Closed'"),
        "WHERE status = 'Closed'",
    ),
    "on delete": (
        _replace("target: books.Account }", "target: books.Account, on_delete: set_null }"),
        "ON DELETE SET NULL (account)",
    ),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_metadata_change_fails_the_check_until_it_is_migrated(repo: Repo, change: str) -> None:
    edit, statement = CHANGES[change]
    edit(repo)
    result = repo.run("check")
    assert result.exit_code == 1
    assert "module shop: migrations ('-') and metadata ('+') disagree" in result.output

    assert statement in repo.revise("shop", "change")
    assert repo.run("check").exit_code == 0


def test_a_migration_without_metadata_fails_the_check(repo: Repo) -> None:
    repo.write(
        "shop",
        {
            "migrations/0002_extra.sql": (
                "CREATE FUNCTION shop.one() RETURNS int LANGUAGE sql AS 'SELECT 1';"
                " ALTER TABLE shop.order_doc ADD COLUMN surprise text;"
            )
        },
    )
    result = repo.run("check")
    assert result.exit_code == 1
    assert "- column order_doc.surprise: text" in result.output
    assert "- object one(): function" in result.output


def test_a_rename_is_flagged_and_finished_by_hand(repo: Repo) -> None:
    repo.edit_order("name: customer", "name: buyer")
    repo.edit_order("columns: [customer]", "columns: [buyer]")
    sql = repo.revise("shop", "rename_customer")
    assert "-- * drops column order_doc.customer and its data; if the field was renamed" in sql
    assert "adds order_doc.buyer as NOT NULL without a default" in sql
    # The reviewer replaces the generated steps.
    repo.write(
        "shop",
        {
            "migrations/0002_rename_customer.sql": (
                "ALTER TABLE shop.order_doc RENAME COLUMN customer TO buyer;"
            )
        },
    )
    assert repo.run("check").exit_code == 0


def test_removed_and_added_entities(repo: Repo) -> None:
    (repo.root / "modules/shop/metadata/entities/order_line.yaml").unlink()
    repo.edit_order("  - { name: lines, type: table, target: shop.OrderLine }\n", "")
    sql = repo.revise("shop", "drop_lines")
    assert "DROP TABLE shop.order_line;" in sql
    assert "-- * drops table order_line and its data." in sql
    assert repo.run("check").exit_code == 0


def test_an_empty_revision_holds_a_data_migration(repo: Repo) -> None:
    result = repo.run("revision", "shop", "-m", "fill_totals", "--empty")
    assert result.exit_code == 0, result.output
    path = repo.migrations("shop")[-1]
    assert path.name == "0002_fill_totals.sql"
    with path.open("a") as file:
        file.write("\nUPDATE shop.order_doc SET total = 0 WHERE total < 0;\n")
    assert repo.run("check").exit_code == 0


def test_patch_fields_are_reported_as_a_hand_written_step(repo: Repo) -> None:
    repo.write(
        "shop",
        {
            "metadata/patches/account.yaml": (
                "target: books.Account\nadd_fields:\n  - { name: tier, type: data }\n"
            )
        },
    )
    result = repo.run("check")
    assert result.exit_code == 0
    assert "adds tier to books.Account" in result.output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["revision", "nope"], "unknown module"),
        (["revision", "shop"], "pass -m"),
        (["revision", "shop", "-m", "Not a slug"], "pass -m"),
        (["check", "nope"], "unknown module"),
    ],
)
def test_bad_arguments(repo: Repo, args: list[str], message: str) -> None:
    result = repo.run(*args)
    assert result.exit_code == 2
    assert message in result.output


def test_hand_written_modules_are_not_generated(admin_dsn: str) -> None:
    result = CliRunner().invoke(
        app, ["db", "revision", "sales", "-m", "x", "--database-url", admin_dsn]
    )
    assert result.exit_code == 2
    assert "hand-written" in result.output
