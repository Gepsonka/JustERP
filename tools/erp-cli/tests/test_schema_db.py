"""``erp db revision`` and ``erp db check`` on real databases (issue #365, ADR 0013).

Every test works on a copy of the repository's ``db``, ``schemas`` and
``modules`` metadata, and both commands build their own scratch database next
to the one ``DATABASE_URL`` names, so the shared database is only asked to
create and drop them.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import pytest
from erp_cli.cli import app
from erp_cli.common import repo_root
from typer.testing import CliRunner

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
    options: { choices: [Open, Closed, Lost] }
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


type Clean = Callable[[str | None], str]


@dataclass(frozen=True)
class Outcome:
    """What a command did, its output as plain text whatever the terminal."""

    exit_code: int
    output: str


def _invoke(clean: Clean, *args: str) -> Outcome:
    result = CliRunner().invoke(app, ["db", *args])
    return Outcome(result.exit_code, clean(result.output))


class Repo:
    """A scratch checkout and the two commands run against it."""

    def __init__(self, root: Path, dsn: str, clean: Clean) -> None:
        self.root = root
        self._clean = clean
        self._options = ["--repo-root", str(root), "--database-url", dsn]

    def write(self, module: str, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / "modules" / module / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def run(self, *args: str) -> Outcome:
        return _invoke(self._clean, *args, *self._options)

    def revise(self, module: str, message: str) -> str:
        """Generate a revision that must cover every change; returns its SQL."""
        before = set(self.migrations(module))
        result = self.run("revision", module, "-m", message)
        assert result.exit_code == 0, result.output
        [created] = set(self.migrations(module)) - before
        return created.read_text()

    def finish(self, module: str) -> None:
        """Accept the last revision as it is: drop its REVIEW comment, as its reviewer would."""
        path = self.migrations(module)[-1]
        lines = path.read_text().splitlines(keepends=True)
        path.write_text("".join(x for x in lines if not x.startswith(("-- REVIEW", "-- *"))))

    def migrations(self, module: str) -> list[Path]:
        return sorted((self.root / "modules" / module / "migrations").glob("*.sql"))

    def edit_order(self, old: str, new: str) -> None:
        path = self.root / "modules" / "shop" / "metadata" / "entities" / "order.yaml"
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new))


@pytest.fixture(autouse=True)
def scratch_prefix(monkeypatch: pytest.MonkeyPatch) -> str:
    """Name this test's scratch databases apart, so that parallel runs do not count."""
    prefix = secrets.token_hex(4)
    numbers = itertools.count()
    monkeypatch.setattr("erp_cli.drift._scratch_suffix", lambda: f"{prefix}{next(numbers)}")
    return prefix


@pytest.fixture
def repo(tmp_path: Path, admin_dsn: str, template: Path, clean: Clean) -> Repo:
    """A checkout with ``books`` and ``shop`` and their initial migrations."""
    root = tmp_path / "repo"
    shutil.copytree(template, root)
    return Repo(root, admin_dsn, clean)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory, admin_dsn: str, clean: Clean) -> Path:
    """What every test starts from a copy of: generating it takes two scratch databases."""
    root = tmp_path_factory.mktemp("template")
    for name in ("db", "schemas"):
        shutil.copytree(repo_root() / name, root / name)
    checkout = Repo(root, admin_dsn, clean)
    checkout.write("books", BOOKS)
    checkout.write("shop", SHOP)
    for module in ("books", "shop"):
        result = checkout.run("revision", module)
        assert result.exit_code == 0, result.output
    return root


def _scratch_databases(dsn: str, prefix: str) -> list[str]:
    async def fetch() -> list[str]:
        connection = await asyncpg.connect(dsn)
        try:
            rows = await connection.fetch(
                "SELECT datname FROM pg_database"
                " WHERE starts_with(datname, current_database() || '_schema_' || $1)",
                prefix,
            )
            return [str(row["datname"]) for row in rows]
        finally:
            await connection.close()

    return asyncio.run(fetch())


def test_every_module_matches_its_metadata(admin_dsn: str, clean: Clean) -> None:
    """The acceptance test on the repository itself, which CI also runs as a command."""
    result = _invoke(clean, "check", "--database-url", admin_dsn)
    assert result.exit_code == 0, result.output
    shipped = {path.parent.name for path in (repo_root() / "modules").glob("*/module.yaml")}
    assert "accounting" in shipped
    # Listed in dependency order, which need not be alphabetical.
    matching = re.search(r"migrations match the metadata: ([a-z_, ]+)", result.output)
    assert matching is not None
    assert set(matching[1].strip().split(", ")) == shipped | {"core"}


def test_initial_migrations_match_and_leave_no_database_behind(
    repo: Repo, admin_dsn: str, scratch_prefix: str
) -> None:
    result = repo.run("check")
    assert result.exit_code == 0, result.output
    assert "migrations match the metadata: core, books, shop" in result.output
    again = repo.run("revision", "shop", "-m", "nothing")
    assert again.exit_code == 0
    assert "already match" in again.output
    assert [path.name for path in repo.migrations("shop")] == ["0001_init.sql"]
    assert _scratch_databases(admin_dsn, scratch_prefix) == []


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


_KEY_NOTE = "adds the foreign key {} on order_doc: it fails on rows whose link is dangling"
_CHECK_NOTE = "adds or changes the check {} on order_doc: it fails on rows that break it"

#: Every kind of metadata change: the statement that brings the database along,
#: and what its reviewer is told.
CHANGES: dict[str, tuple[Callable[[Repo], None], str, list[str]]] = {
    "added field": (
        _replace(
            "fields:\n",
            "fields:\n  - { name: size, type: select, options: { choices: [S, M] } }\n",
        ),
        "ALTER TABLE shop.order_doc ADD COLUMN size TEXT;",
        [],
    ),
    "wider option list": (
        _replace("[Open, Closed, Lost]", "[Open, Closed, Lost, Void]"),
        "CHECK (status IN ('Open', 'Closed', 'Lost', 'Void'))",
        [],
    ),
    "narrower option list": (
        _replace("[Open, Closed, Lost]", "[Open, Closed]"),
        "CHECK (status IN ('Open', 'Closed'))",
        [_CHECK_NOTE.format("ck_order_doc_status")],
    ),
    "default": (
        _replace("default: Open", "default: Closed"),
        "ALTER COLUMN status SET DEFAULT 'Closed'",
        [],
    ),
    "percent signs": (
        _replace("choices: [Open, Closed, Lost]", "choices: [Open, Closed, Lost, 100%, '\\:d']"),
        "IN ('Open', 'Closed', 'Lost', '100%', '\\:d')",
        [],
    ),
    "percent in a default": (
        _replace("fields:\n", "fields:\n  - { name: promo, type: data, default: '50% :off' }\n"),
        "DEFAULT '50% :off' NOT NULL",
        [],
    ),
    "percent in a check": (
        _replace("total >= 0", "total % 2 = 0 AND customer NOT LIKE 'x%'"),
        "CHECK (total % 2 = 0 AND customer NOT LIKE 'x%')",
        [_CHECK_NOTE.format("ck_order_doc_total")],
    ),
    "no longer required": (
        _replace("type: data, required: true }", "type: data }"),
        "ALTER COLUMN customer DROP NOT NULL",
        [],
    ),
    "required": (
        _replace("target: books.Account }", "target: books.Account, required: true }"),
        "ALTER COLUMN account SET NOT NULL",
        ["makes order_doc.account NOT NULL: fill its empty rows first"],
    ),
    "unique flag": (
        _replace("type: data, required: true }", "type: data, required: true, unique: true }"),
        "CREATE UNIQUE INDEX uq_order_doc_tenant_id_customer",
        ["makes uq_order_doc_tenant_id_customer on order_doc unique: it fails on duplicate rows"],
    ),
    "type": (
        _replace("name: total, type: currency", "name: total, type: int"),
        "ALTER COLUMN total TYPE BIGINT",
        [
            "changes the type of order_doc.total: check the cast (USING) and the table rewrite",
            _CHECK_NOTE.format("ck_order_doc_total"),
        ],
    ),
    "index predicate": (
        _replace("where: status = 'Open'", "where: status = 'Closed'"),
        "WHERE status = 'Closed'",
        [],
    ),
    "on delete": (
        _replace("target: books.Account }", "target: books.Account, on_delete: set_null }"),
        "ON DELETE SET NULL (account)",
        [_KEY_NOTE.format("fk_order_doc_account")],
    ),
    "new link": (
        _replace("fields:\n", "fields:\n  - { name: other, type: link, target: shop.Order }\n"),
        "ADD CONSTRAINT fk_order_doc_other",
        [],
    ),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_metadata_change_fails_the_check_until_it_is_migrated(repo: Repo, change: str) -> None:
    edit, statement, notes = CHANGES[change]
    edit(repo)
    result = repo.run("check")
    assert result.exit_code == 1
    assert "module shop: migrations ('-') and metadata ('+') disagree" in result.output

    sql = repo.revise("shop", "change")
    assert statement in sql
    assert re.findall(r"^-- \* (.*)\.$", sql, re.MULTILINE) == notes
    if notes:
        unreviewed = repo.run("check")
        assert unreviewed.exit_code == 1
        assert "0002_change.sql: do what its REVIEW comment says" in unreviewed.output
        repo.finish("shop")
    assert repo.run("check").exit_code == 0


_FUNCTION = "CREATE FUNCTION {}.one() RETURNS int LANGUAGE sql AS 'SELECT 1'"

_TRIGGER = """
CREATE FUNCTION shop.t() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
CREATE TRIGGER trg AFTER INSERT ON shop.order_doc FOR EACH ROW EXECUTE FUNCTION shop.t()"""

#: What the metadata never produces, and how the check names it.
STRAY = {
    "column": ("ALTER TABLE shop.order_doc ADD COLUMN x text", "- column order_doc.x: text"),
    "function": (_FUNCTION.format("shop"), "- object one(): CREATE OR REPLACE FUNCTION shop.one()"),
    "trigger": (
        _TRIGGER,
        "- object order_doc.trg: CREATE TRIGGER trg AFTER INSERT ON shop.order_doc",
    ),
    "view": ("CREATE VIEW shop.v AS SELECT 1 AS a", "- object v: view SELECT 1 AS a;"),
    "sequence": ("CREATE SEQUENCE shop.s", "- object s: sequence"),
    "enum": ("CREATE TYPE shop.e AS ENUM ('a')", "- object e: enum type"),
    "domain": ("CREATE DOMAIN shop.d AS text", "- object d: domain"),
    "composite type": ("CREATE TYPE shop.c AS (a text)", "- object c: composite type"),
    "row-level security": (
        "ALTER TABLE shop.order_doc ENABLE ROW LEVEL SECURITY",
        "- table order_doc: table ROW LEVEL SECURITY",
    ),
    "policy": (
        "CREATE POLICY p ON shop.order_doc USING (true)",
        "- object order_doc.p: policy PERMISSIVE",
    ),
    "rule": (
        "CREATE RULE r AS ON DELETE TO shop.order_doc DO INSTEAD NOTHING",
        "- object order_doc.r: CREATE RULE r AS",
    ),
    "statistics": (
        "CREATE STATISTICS shop.st ON customer, status FROM shop.order_doc",
        "- object order_doc.st: CREATE STATISTICS shop.st ON customer, status",
    ),
    "table without columns": ("CREATE TABLE shop.nothing ()", "- table nothing: table"),
    "collation": (
        'ALTER TABLE shop.order_doc ALTER COLUMN customer TYPE text COLLATE "C"',
        "- column order_doc.customer: text COLLATE C NOT NULL",
    ),
}


@pytest.mark.parametrize("stray", STRAY)
def test_what_the_metadata_does_not_know_fails_the_check(repo: Repo, stray: str) -> None:
    statement, line = STRAY[stray]
    repo.write("shop", {"migrations/0002_extra.sql": f"{statement};"})
    result = repo.run("check")
    assert result.exit_code == 1
    assert line in result.output


def test_a_revision_does_not_pretend_to_remove_a_view(repo: Repo) -> None:
    repo.write("shop", {"migrations/0002_view.sql": "CREATE VIEW shop.v AS SELECT 1 AS a;"})
    assert "correct these in the migrations, by hand" in repo.run("check").output
    result = repo.run("revision", "shop", "-m", "drop_view")
    assert result.exit_code == 1
    assert "wrote nothing" in result.output
    assert "- object v: view" in result.output
    assert len(repo.migrations("shop")) == 2


def test_a_revision_names_what_it_leaves_different(repo: Repo) -> None:
    repo.write("shop", {"migrations/0002_view.sql": "CREATE VIEW shop.v AS SELECT 1 AS a;"})
    repo.edit_order("default: Open", "default: Closed")
    result = repo.run("revision", "shop", "-m", "change")
    assert result.exit_code == 1
    assert "finish it by hand" in result.output
    assert "- object v: view" in result.output
    assert "SET DEFAULT 'Closed'" in repo.migrations("shop")[-1].read_text()


def test_a_revision_that_does_not_apply_says_so(repo: Repo) -> None:
    # Postgres has no cast from boolean to jsonb.
    repo.edit_order("fields:\n", "fields:\n  - { name: flag, type: check }\n")
    repo.revise("shop", "add_flag")
    repo.edit_order("name: flag, type: check", "name: flag, type: json")
    result = repo.run("revision", "shop", "-m", "retype_flag")
    assert result.exit_code == 1
    assert "it does not apply to an empty database" in result.output


#: What a ``shop`` migration must leave alone, and how the check names it.
OUTSIDE = {
    "another module's column": (
        "ALTER TABLE books.account ADD COLUMN sneaky text",
        "- column books.account.sneaky: text",
    ),
    "another module's index": (
        "DROP INDEX books.uq_account_tenant_id_code",
        "+ index books.account.uq_account_tenant_id_code",
    ),
    "a kernel function": (
        _FUNCTION.format("core"),
        "- object core.one(): CREATE OR REPLACE FUNCTION core.one()",
    ),
    "a public table": ("CREATE TABLE public.t (a int)", "- table public.t: table"),
    "a new schema": ("CREATE SCHEMA extra", "- schema extra"),
    "an extension": ("CREATE EXTENSION hstore SCHEMA public", "- object public.hstore: extension"),
}


@pytest.mark.parametrize("change", OUTSIDE)
def test_a_module_may_not_change_what_belongs_to_others(repo: Repo, change: str) -> None:
    statement, line = OUTSIDE[change]
    repo.write("shop", {"migrations/0002_extra.sql": f"{statement};"})
    result = repo.run("check")
    assert result.exit_code == 1
    heading = "change what belongs to others ('-' migrations, '+' metadata):"
    assert f"module shop: its migrations {heading}" in result.output
    assert line in result.output
    assert "make the migration add what the patch says" in result.output
    assert "module books" not in result.output  # the one at fault is named, not its victim


def test_the_first_drops_free_the_foreign_keys(repo: Repo) -> None:
    """Dropping a link and its target table: the key goes before the index and the table."""
    repo.write(
        "shop",
        {
            "metadata/entities/kind.yaml": (
                "entity: Kind\nmodule: shop\ntable: shop.kind\nlabel: K\nfields: []\n"
            )
        },
    )
    link = "  - { name: kind, type: link, target: shop.Kind }\n"
    repo.edit_order("fields:\n", f"fields:\n{link}")
    repo.revise("shop", "add_kind")
    repo.edit_order(link, "")
    (repo.root / "modules/shop/metadata/entities/kind.yaml").unlink()
    sql = repo.revise("shop", "drop_kind")
    order = [
        sql.index(statement)
        for statement in (
            "DROP CONSTRAINT fk_order_doc_kind",
            "DROP INDEX shop.ix_order_doc_kind_fk",
            "DROP TABLE shop.kind",
        )
    ]
    assert order == sorted(order)


def test_a_broken_migration_is_named(repo: Repo) -> None:
    repo.write("shop", {"migrations/0002_broken.sql": "ALTER TABEL shop.order_doc;"})
    for command in (["check"], ["revision", "shop", "-m", "x"]):
        result = repo.run(*command)
        assert result.exit_code == 1
        assert "modules/shop/migrations/0002_broken.sql does not apply: syntax" in result.output


def test_a_failing_run_leaves_no_database_behind(
    repo: Repo, admin_dsn: str, scratch_prefix: str
) -> None:
    repo.write("shop", {"migrations/0002_broken.sql": "ALTER TABEL shop.order_doc;"})
    assert repo.run("check").exit_code == 1
    assert _scratch_databases(admin_dsn, scratch_prefix) == []


def test_sigterm_drops_the_scratch_database(repo: Repo, admin_dsn: str) -> None:
    """The scratch database is up while a migration sleeps; then the process is told to stop."""
    # The subprocess names its own database, so it is found by the query it runs.
    marker = f"sigterm {secrets.token_hex(8)}"
    repo.write("shop", {"migrations/0002_slow.sql": f"SELECT pg_sleep(60) /* {marker} */;"})
    process = subprocess.Popen(
        [sys.executable, "-m", "erp_cli.cli", "db", "check", "--repo-root", str(repo.root)],
        env={**os.environ, "DATABASE_URL": admin_dsn},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    database = None
    try:
        database = _wait_for_query(admin_dsn, marker)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 143
        assert not _exists(admin_dsn, database)
    finally:
        process.kill()
        process.communicate()
        if database is not None:
            _drop(admin_dsn, database)


def _wait_for_query(dsn: str, marker: str) -> str:
    """The database in which a query holding ``marker`` runs."""

    async def poll() -> str:
        connection = await asyncpg.connect(dsn)
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                found = await connection.fetchval(
                    "SELECT datname FROM pg_stat_activity"
                    " WHERE query LIKE '%' || $1 || '%' AND datname <> current_database()",
                    marker,
                )
                if found is not None:
                    return str(found)
                await asyncio.sleep(0.05)
            raise AssertionError("the migration never started")
        finally:
            await connection.close()

    return asyncio.run(poll())


def _drop(dsn: str, database: str) -> None:
    async def drop() -> None:
        connection = await asyncpg.connect(dsn)
        try:
            await connection.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        finally:
            await connection.close()

    asyncio.run(drop())


def _exists(dsn: str, database: str) -> bool:
    async def fetch() -> bool:
        connection = await asyncpg.connect(dsn)
        try:
            return bool(
                await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", database)
            )
        finally:
            await connection.close()

    return asyncio.run(fetch())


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
    repo.finish("shop")
    assert repo.run("check").exit_code == 0


def test_an_empty_revision_holds_a_data_migration(repo: Repo) -> None:
    result = repo.run("revision", "shop", "-m", "fill_totals", "--empty")
    assert result.exit_code == 0, result.output
    path = repo.migrations("shop")[-1]
    assert path.name == "0002_fill_totals.sql"
    assert path.read_text().startswith("-- HAND-WRITTEN: ")
    assert "Generated" not in path.read_text()
    with path.open("a") as file:
        file.write("\nUPDATE shop.order_doc SET total = 0 WHERE total < 0;\n")
    assert repo.run("check").exit_code == 0


LEDGER = """\
entity: Movement
module: shop
table: shop.movement
label: Movement
ledger: { dimensions: [account, bin], amounts: [qty] }
fields:
  - { name: account, type: link, target: books.Account, required: true }
  - { name: bin, type: data, required: true }
  - { name: qty, type: quantity, required: true }
"""
JOB = """\
table: shop.job
description: A job only the shop's own code reads
columns:
  - { name: order_id, type: link, target: shop.Order, required: true, on_delete: cascade }
  - { name: state, type: select, options: { choices: [open, done] }, default: open }
  - { name: file, type: binary }
"""


def test_ledgers_and_tables_without_an_entity(repo: Repo) -> None:
    files = {"metadata/entities/movement.yaml": LEDGER, "metadata/tables/job.yaml": JOB}
    repo.write("shop", files)
    missing = repo.run("check")
    assert missing.exit_code == 1
    assert "+ table movement_balance: table" in missing.output
    assert "+ column job.file: bytea" in missing.output
    sql = repo.revise("shop", "add_movements")
    assert "CREATE UNIQUE INDEX uq_movement_balance_dims" in sql
    assert repo.run("check").exit_code == 0

    # The cache follows the ledger: its new dimension reaches both tables.
    repo.write(
        "shop",
        {
            "metadata/entities/movement.yaml": LEDGER.replace("[account, bin]", "[account]"),
            "metadata/tables/job.yaml": JOB.replace("[open, done]", "[open, done, failed]"),
        },
    )
    sql = repo.revise("shop", "drop_bins")
    assert "ALTER TABLE shop.movement_balance DROP COLUMN bin;" in sql
    assert "ALTER TABLE shop.movement DROP" not in sql
    assert "'failed'" in sql


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (JOB.replace("type: binary", "type: blob"), "columns/2 (file): unknown type 'blob'"),
        (JOB.replace("shop.job", "books.job"), "the table must be 'shop.<name>', got 'books.job'"),
        (JOB + "purpose: jobs\n", "purpose: unknown option"),
        ("table: [", "invalid YAML"),
    ],
)
def test_a_bad_table_is_named(repo: Repo, table: str, message: str) -> None:
    repo.write("shop", {"metadata/tables/job.yaml": table})
    result = repo.run("check")
    assert result.exit_code == 1
    assert "shop/metadata/tables/job.yaml: " in result.output
    assert message in result.output


def test_a_table_is_declared_in_one_file(repo: Repo) -> None:
    repo.write("shop", {"metadata/tables/a.yaml": JOB, "metadata/tables/b.yaml": JOB})
    assert "'shop.job' is declared twice" in repo.run("check").output


def test_a_module_without_tables_needs_no_migration(repo: Repo) -> None:
    repo.write("plain", {"module.yaml": "name: plain\ntitle: Plain\nversion: 1.0.0\n"})
    result = repo.run("revision", "plain")
    assert result.exit_code == 0, result.output
    assert not repo.migrations("plain")
    assert repo.run("check").exit_code == 0


def test_a_dependency_is_revised_first(repo: Repo) -> None:
    thing = BOOKS["metadata/entities/account.yaml"].replace("Account", "Thing")
    repo.write(
        "books", {"metadata/entities/thing.yaml": thing.replace("books.account", "books.thing")}
    )
    repo.edit_order("target: books.Account", "target: books.Thing")
    result = repo.run("check")
    assert result.exit_code == 1
    assert "shop.Order" in result.output
    assert "Run `erp db revision books` first" in result.output


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (
            "DO $$ BEGIN RAISE EXCEPTION 'disk is full' USING ERRCODE = '53100'; END $$",
            "disk is full",
        ),
        ("SELECT pg_terminate_backend(pg_backend_pid())", "terminating connection"),
    ],
)
def test_a_server_problem_is_not_blamed_on_the_metadata(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, statement: str, message: str
) -> None:
    monkeypatch.setattr("erp_cli.drift.schema_ddl", lambda _: [statement])
    result = repo.run("check", "books")
    assert result.exit_code == 1
    assert "error: cannot build the scratch database: " in result.output
    assert message in result.output
    assert "module books" not in result.output


PATCH = "target: books.Account\nadd_fields:\n  - { name: tier, type: data, storage: column }\n"

#: One of each rule a patch column can have.
RICH_PATCH = """\
target: books.Account
add_fields:
  - name: tier
    type: select
    options: { choices: [Bronze, Gold] }
    required: true
    default: Bronze
  - { name: points, type: decimal }
  - { name: badge, type: data, unique: true }
  - { name: first_order, type: link, target: shop.Order, on_delete: set_null }
  - { name: extra, type: link, target: extras.Thing }
  - { name: rows, type: table, target: shop.OrderLine }
"""


def _printed_statements(output: str) -> list[str]:
    """The SQL that the command says to put in a migration."""
    return re.findall(r"(?:ALTER TABLE|CREATE (?:UNIQUE )?INDEX) [^;]*;", output)


def test_a_missing_patch_column_comes_with_its_statements(repo: Repo) -> None:
    repo.write("shop", {"metadata/patches/account.yaml": RICH_PATCH})
    for command in (["check"], ["revision", "shop", "-m", "patch"]):
        missing = repo.run(*command)
        assert missing.exit_code == 1
        assert "its patch declares books.account.tier, but no migration adds it" in missing.output
        assert "`erp db revision shop -m <what> --empty`" in missing.output
        assert "already match" not in missing.output
        assert "change what belongs to others" not in missing.output
    statements = _printed_statements(repo.run("check").output)
    assert len(statements) == 10
    assert any("REFERENCES shop.order_doc (tenant_id, id)" in line for line in statements)
    assert not any("extras" in line for line in statements)  # only used: no foreign key

    repo.write("shop", {"migrations/0002_patch.sql": "\n".join(statements)})
    result = repo.run("check")
    assert result.exit_code == 0, result.output


#: A patch column that is not what the patch says, and how the check names it.
WRONG_PATCH = {
    "another type": (
        "ADD COLUMN points NUMERIC",
        "ADD COLUMN points NUMERIC(10, 2)",
        "- column books.account.points: numeric(10,2)",
    ),
    "NOT NULL": (
        "DEFAULT 'Bronze' NOT NULL",
        "DEFAULT 'Bronze'",
        "+ column books.account.tier: text NOT NULL",
    ),
    "the default": ("'Bronze' NOT", "'Gold' NOT", "+ column books.account.tier: text NOT NULL"),
    "a choice": (
        "tier IN ('Bronze', 'Gold')",
        "tier IN ('Bronze')",
        "+ constraint books.account.ck_account_tier",
    ),
    "the finite check": (
        "points > '-Infinity'",
        "points > 0",
        "- constraint books.account.ck_account_points_finite",
    ),
    "on delete": (
        "ON DELETE SET NULL (first_order)",
        "ON DELETE CASCADE",
        "- constraint books.account.fk_account_first_order",
    ),
    "the unique index": (
        "CREATE UNIQUE INDEX uq_account_tenant_id_badge",
        "CREATE INDEX uq_account_tenant_id_badge",
        "+ index books.account.uq_account_tenant_id_badge",
    ),
}


@pytest.mark.parametrize("mistake", WRONG_PATCH)
def test_a_patch_column_must_be_what_the_patch_says(repo: Repo, mistake: str) -> None:
    right, wrong, line = WRONG_PATCH[mistake]
    repo.write("shop", {"metadata/patches/account.yaml": RICH_PATCH})
    sql = "\n".join(_printed_statements(repo.run("check").output))
    assert right in sql
    repo.write("shop", {"migrations/0002_patch.sql": sql.replace(right, wrong)})
    result = repo.run("check")
    assert result.exit_code == 1
    heading = "change what belongs to others ('-' migrations, '+' metadata):"
    assert f"module shop: its migrations {heading}" in result.output
    assert line in result.output
    assert "make the migration add what the patch says" in result.output
    assert "module books" not in result.output


@pytest.mark.parametrize(
    ("statement", "accepted"),
    [
        ("CREATE INDEX i ON books.account (tenant_id, tier)", True),
        ("CREATE INDEX tier ON books.account (tenant_id, tier)", True),
        ("CREATE INDEX i ON books.account (tenant_id, lower(tier), id) WHERE tier <> 'x'", True),
        # A rule on the owner's rows needs the metadata's word, whatever it is about.
        ("CREATE UNIQUE INDEX i ON books.account (tenant_id, tier)", False),
        ("CREATE UNIQUE INDEX i ON books.account (tenant_id) WHERE tier IS NULL", False),
        ("ALTER TABLE books.account ADD CONSTRAINT i CHECK (tier <> '')", False),
        # An index over the owner's columns is the owner's, even if the text names the patch's.
        ("CREATE INDEX i ON books.account (tenant_id, code)", False),
        ("CREATE INDEX i ON books.account (tenant_id, tier, code)", False),
        ("CREATE INDEX i ON books.account (tenant_id, tier) WHERE code <> ''", False),
        ("CREATE INDEX i ON books.account (tenant_id) WHERE code = 'tier'", False),
        ("CREATE INDEX tier ON books.account (tenant_id)", False),
        ("CREATE INDEX i ON books.account ((1))", False),
    ],
)
def test_only_a_plain_index_on_patch_columns_may_be_added(
    repo: Repo, statement: str, accepted: bool
) -> None:
    repo.write("shop", {"metadata/patches/account.yaml": PATCH})
    add = "ALTER TABLE books.account ADD COLUMN tier text;"
    repo.write("shop", {"migrations/0002_tier.sql": f"{add} {statement};"})
    result = repo.run("check")
    assert (result.exit_code == 0) is accepted, result.output
    if not accepted:
        assert "module shop: its migrations change what belongs to others" in result.output


def test_an_index_reads_the_patch_columns_of_its_own_table(repo: Repo) -> None:
    """``tier`` is the patch's in one table and the owner's in the other."""
    thing = BOOKS["metadata/entities/account.yaml"].replace("Account", "Thing")
    thing = thing.replace("books.account", "books.thing").replace("name: code", "name: tier")
    repo.write("books", {"metadata/entities/thing.yaml": thing})
    repo.revise("books", "add_thing")
    points = PATCH.replace("Account", "Thing").replace("tier", "points")
    repo.write("shop", {"metadata/patches/a.yaml": PATCH, "metadata/patches/t.yaml": points})
    add = (
        "ALTER TABLE books.account ADD COLUMN tier text;"
        "ALTER TABLE books.thing ADD COLUMN points text;"
    )
    index = "CREATE INDEX i ON books.thing (tenant_id, points{});"
    repo.write("shop", {"migrations/0002_patch.sql": add + index.format("")})
    accepted = repo.run("check")
    assert accepted.exit_code == 0, accepted.output
    repo.write("shop", {"migrations/0002_patch.sql": add + index.format(", tier")})
    result = repo.run("check")
    assert result.exit_code == 1
    assert "- index books.thing.i" in result.output


def test_two_modules_cannot_patch_in_the_same_column(repo: Repo) -> None:
    manifest = "name: {}\ntitle: X\nversion: 1.0.0\ndepends: [books >=1.0]\n"
    for name in ("la", "lb"):
        files = {"module.yaml": manifest.format(name), "metadata/patches/x.yaml": PATCH}
        repo.write(name, files)
    result = repo.run("check")
    assert result.exit_code == 1
    assert "modules 'la' and 'lb' both add the column books.account.tier" in result.output


def test_a_patch_is_no_licence_to_change_the_owners_index(repo: Repo) -> None:
    repo.write("shop", {"metadata/patches/account.yaml": PATCH})
    replace = (
        "ALTER TABLE books.account ADD COLUMN tier text;"
        " DROP INDEX books.uq_account_tenant_id_code;"
        " CREATE UNIQUE INDEX uq_account_tenant_id_code ON books.account (tenant_id, tier);"
    )
    repo.write("shop", {"migrations/0002_tier.sql": replace})
    output = repo.run("check").output
    assert "- index books.account.uq_account_tenant_id_code" in output
    assert "+ index books.account.uq_account_tenant_id_code" in output


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        (PATCH.replace("Account", "Nope"), "unknown target entity 'books.Nope'"),
        (PATCH.replace("name: tier, ", ""), "add_fields/0/name: is missing"),
        (PATCH.replace("type: data, ", ""), "add_fields/0 (tier): 'type' is missing"),
        (PATCH.replace("tier", "code"), "books.Account already has a field or column 'code'"),
        (
            PATCH.replace("books.Account", "shop.Order"),
            "'shop.Order' is the module's own entity; add the field there",
        ),
        (
            PATCH.replace("storage", "required: true, storage"),
            "books.Account.tier: a column added to another module's table must be nullable or",
        ),
        (
            PATCH.replace("type: data", "type: link, target: nowhere.Thing"),
            "books.Account.tier: links to 'nowhere.Thing', but module 'shop' neither depends on",
        ),
        (
            PATCH + "  - { name: tier, type: int }\n",
            "add_fields/1 (tier)/name: 'tier' is there twice",
        ),
        (PATCH.replace("Account", "log"), "unknown target entity 'books.log'"),
        (PATCH.replace("tier", "secret"), "books.Account already has a field or column 'secret'"),
        (
            PATCH.replace("tier", "modified_at"),
            "books.Account.modified_at: the column already exists (standard column or duplicate)",
        ),
        ("target: [", "invalid YAML"),
        ("- target", "expected a mapping at the top level"),
    ],
)
def test_a_bad_patch_is_named(repo: Repo, patch: str, message: str) -> None:
    account = BOOKS["metadata/entities/account.yaml"]
    secret = "internal_columns:\n  - { name: secret, type: data }\n"
    log = "table: books.log\ndescription: A log\ncolumns:\n  - { name: line, type: data }\n"
    repo.write(
        "books",
        {"metadata/entities/account.yaml": account + secret, "metadata/tables/log.yaml": log},
    )
    repo.write("shop", {"metadata/patches/x.yaml": patch})
    for command in (["check"], ["revision", "shop", "-m", "x"]):
        result = repo.run(*command)
        assert result.exit_code == 1
        assert f"modules/shop/metadata/patches/x.yaml: {message}" in result.output


def test_two_patches_with_the_same_field_are_named(repo: Repo) -> None:
    repo.write("books", BOOKS)
    repo.write("shop", {"metadata/patches/x.yaml": PATCH, "metadata/patches/y.yaml": PATCH})
    result = repo.run("check")
    assert result.exit_code == 1
    assert "metadata/patches/y.yaml: books.account.tier is added twice" in result.output


ENTRY = """\
entity: Entry
module: books
table: books.entry
label: Entry
fields:
  - { name: lines, type: table, target: books.EntryLine }
"""
ENTRY_LINE = """\
entity: EntryLine
module: books
table: books.entry_line
label: Entry line
is_child: true
fields:
  - { name: note, type: data }
"""
SOURCE = "target: books.Entry\nadd_fields:\n  - { name: source, type: link, target: shop.Order }\n"
SOURCE_LINE = """\
target: books.EntryLine
add_fields:
  - name: source_line
    type: data
    column: { type: uuid }
    line_of: { document: source, entity: shop.OrderLine }
"""


@pytest.mark.parametrize(
    ("patches", "problem"),
    [
        ({"entry": SOURCE, "line": SOURCE_LINE}, None),
        ({"line": SOURCE_LINE}, "'line_of.document' names 'source'"),
        (
            {"entry": SOURCE, "line": SOURCE_LINE.replace("    column: { type: uuid }\n", "")},
            "'line_of' needs a 'data' field with 'column: { type: uuid }'",
        ),
        (
            {"entry": SOURCE, "line": SOURCE_LINE.replace("document: source, ", "")},
            "line_of/document: is missing",
        ),
    ],
)
def test_a_patch_may_name_the_line_of_another_document(
    repo: Repo, patches: dict[str, str], problem: str | None
) -> None:
    """The rules of an owner's field, with what the module's other patches add (issue #501)."""
    repo.write(
        "books",
        {"metadata/entities/entry.yaml": ENTRY, "metadata/entities/entry_line.yaml": ENTRY_LINE},
    )
    repo.write("shop", {f"metadata/patches/{name}.yaml": text for name, text in patches.items()})
    output = repo.run("check").output
    if problem is None:
        assert "its patch declares books.entry_line.source_line, but no migration" in output
    else:
        assert problem in output
        assert "source_line" in output


def test_a_patch_needs_the_module_it_patches(repo: Repo) -> None:
    """The table of a module that is only used may not exist when the migration runs."""
    manifest = SHOP["module.yaml"].replace(
        "depends: [books >=1.0]\nuses: [", "uses: [{ feature: books.x, fallback: skip }, "
    )
    order = ORDER.replace("  - { name: account, type: link, target: books.Account }\n", "")
    repo.write("shop", {"module.yaml": manifest, "metadata/entities/order.yaml": order})
    repo.write("shop", {"metadata/patches/x.yaml": PATCH})
    result = repo.run("check")
    assert result.exit_code == 1
    assert "'shop' only uses 'books', so the table may not exist" in result.output

    manifest = manifest.replace("{ feature: books.x, fallback: skip }, ", "")
    repo.write("shop", {"module.yaml": manifest})
    result = repo.run("check")
    assert result.exit_code == 1
    assert "'shop' does not depend on 'books', so the table may not exist" in result.output
    # The advice for a link does not hold for a patch.
    assert "to 'uses'" not in result.output
    assert "links to" not in result.output


# ---------------------------------------------------------------------------
# The kernel
# ---------------------------------------------------------------------------
#: A change to the kernel's schema that its definitions do not know, and how the check names it.
KERNEL_CHANGES = {
    "a dropped check": (
        "ALTER TABLE core.tenant DROP CONSTRAINT ck_tenant_status",
        "+ constraint core.tenant.ck_tenant_status: CHECK",
    ),
    "a dropped foreign key": (
        "ALTER TABLE core.role DROP CONSTRAINT fk_role_tenant_id",
        "+ constraint core.role.fk_role_tenant_id: FOREIGN KEY (tenant_id)",
    ),
    "a nullable column": (
        "ALTER TABLE events.outbox ALTER event_type DROP NOT NULL",
        "- column events.outbox.event_type: text",
    ),
    "an entity's column": (
        "ALTER TABLE core.company ADD COLUMN extra text",
        "- column core.company.extra: text",
    ),
    "a renamed index": (
        "ALTER INDEX events.ix_outbox_pending RENAME TO ix_outbox_waiting",
        "- index events.outbox.ix_outbox_waiting",
    ),
    "a table": ("CREATE TABLE queue.extra (a int)", "- table queue.extra: table"),
    "a function": (_FUNCTION.format("core"), "- object core.one(): CREATE OR REPLACE FUNCTION"),
    "the id function": (
        "ALTER FUNCTION core.uuid_v7() STABLE",
        "- object core.uuid_v7(): CREATE OR REPLACE FUNCTION",
    ),
    "a rule of one partition": (
        "CREATE INDEX extra ON audit.change_log_default (actor)",
        "- index audit.change_log_default.extra",
    ),
    "a partition that is lost in a crash": (
        "ALTER TABLE audit.change_log_default SET UNLOGGED",
        "- object audit.change_log_default.partition settings: UNLOGGED",
    ),
    "row level security on a partition": (
        "ALTER TABLE audit.change_log_default ENABLE ROW LEVEL SECURITY",
        "- object audit.change_log_default.partition settings: ROW LEVEL SECURITY",
    ),
    "no default partition": (
        "DROP TABLE audit.change_log_default",
        "+ object audit.change_log.default partition: DEFAULT",
    ),
    "a missing partition of the records": (
        "DROP TABLE core.record_p07",
        "- object core.record.partitions: 31 of 32",
    ),
    "a default of one partition": (
        "ALTER TABLE audit.change_log_default ALTER action SET DEFAULT 'x'",
        "- column audit.change_log_default.action: text NOT NULL DEFAULT 'x'::text",
    ),
    "a public table": ("CREATE TABLE public.t (a int)", "- table public.t: table"),
    "another schema": ("CREATE SCHEMA extra", "- schema extra"),
    "another extension": (
        "CREATE EXTENSION hstore SCHEMA extensions",
        "- object extensions.hstore: extension",
    ),
}


@pytest.mark.parametrize("change", KERNEL_CHANGES)
def test_the_kernel_is_checked_like_a_module(repo: Repo, change: str) -> None:
    statement, line = KERNEL_CHANGES[change]
    path = repo.root / "db" / "migrations" / "9999_extra.sql"
    path.write_text(f"{statement};")
    for command in (["check"], ["check", "core"], ["check", "books"]):
        result = repo.run(*command)
        assert result.exit_code == 1
        assert "module core: " in result.output
        assert line in result.output
        assert "module books" not in result.output


def test_a_revision_of_the_kernel_restores_what_was_dropped(repo: Repo) -> None:
    migrations = repo.root / "db" / "migrations"
    (migrations / "9998_drop.sql").write_text(
        "ALTER TABLE core.role DROP COLUMN description;"
        "ALTER TABLE meta.patch DROP CONSTRAINT ck_patch_kind;"
        "ALTER TABLE meta.customization DROP CONSTRAINT fk_customization_tenant_id;"
        "DROP TABLE core.platform_admin;"
    )
    result = repo.run("revision", "core", "-m", "restore")
    assert result.exit_code == 0, result.output
    path = migrations / "9999_restore.sql"
    assert f"wrote db/migrations/{path.name}" in result.output
    sql = path.read_text()
    assert "Generated from erp_core.kernel by `erp db revision core`" in sql
    assert "ALTER TABLE core.role ADD COLUMN description TEXT;" in sql
    assert "ADD CONSTRAINT ck_patch_kind CHECK" in sql
    assert "CREATE TABLE core.platform_admin" in sql
    # The partitions are nobody's difference.
    assert "change_log" not in sql
    unreviewed = repo.run("check", "core")
    assert unreviewed.exit_code == 1
    assert f"db/migrations/{path.name}: do what its REVIEW comment says" in unreviewed.output
    path.write_text(re.sub(r"^-- (REVIEW|\*).*\n", "", sql, flags=re.MULTILINE))
    assert repo.run("check", "core").exit_code == 0

    again = repo.run("revision", "core", "-m", "nothing")
    assert again.exit_code == 0
    assert "module core: the migrations already match the metadata" in again.output


def test_the_kernel_can_be_regenerated_from_its_definitions(repo: Repo) -> None:
    """``erp db check`` proves in CI that the committed files match."""
    migrations = repo.root / "db" / "migrations"
    for path in migrations.glob("*.sql"):
        if not path.name.startswith("0001_"):
            path.unlink()
    result = repo.run("revision", "core", "-m", "kernel_tables")
    # Only the partitions are left: they are written by hand.
    assert result.exit_code == 1
    left = result.output.partition("'+' metadata):")[2]
    differences = re.split(r"\s+(?=[+-] object )", left.strip())
    assert sorted(differences) == [
        "+ object audit.change_log.default partition: DEFAULT",
        "+ object core.record.partitions: all 32",
        "+ object core.record_row.partitions: all 32",
        "- object core.record.partitions: 0 of 32",
        "- object core.record_row.partitions: 0 of 32",
    ]


def test_the_notes_example_matches_its_metadata(
    tmp_path: Path, admin_dsn: str, clean: Clean
) -> None:
    """What the example shows a module author is what the generator writes."""
    root = tmp_path / "repo"
    for name in ("db", "schemas"):
        shutil.copytree(repo_root() / name, root / name)
    example = repo_root() / "examples" / "notes-distribution" / "modules"
    shutil.copytree(example, root / "modules")
    result = Repo(root, admin_dsn, clean).run("check")
    assert result.exit_code == 0, result.output
    assert "migrations match the metadata: core, notes" in result.output


@pytest.mark.parametrize(
    ("old", "new", "blamed"),
    [
        (
            "total >= 0",
            "LENGHT(customer) > 0",
            "ck_order_doc_total: function lenght(text) does not exist",
        ),
        (
            "where: status = 'Open'",
            "where: total = customer",
            "ix_order_doc_open: operator does not exist: numeric = text",
        ),
    ],
)
def test_a_mistake_in_an_expression_is_named(repo: Repo, old: str, new: str, blamed: str) -> None:
    repo.edit_order(old, new)
    for command in (["check"], ["revision", "shop", "-m", "x"]):
        result = repo.run(*command)
        assert result.exit_code == 1
        assert f"error: module shop, shop.Order, {blamed}" in result.output


@pytest.mark.parametrize(
    ("comment", "exit_code"),
    [
        ("-- REVIEWED by accounting", 0),
        ("  -- REVIEW, then remove these lines. This migration:", 1),
    ],
)
def test_only_the_generators_review_comment_blocks(
    repo: Repo, comment: str, exit_code: int
) -> None:
    repo.write("shop", {"migrations/0002_note.sql": f"{comment}\nSELECT 1;\n"})
    assert repo.run("check").exit_code == exit_code


def test_table_settings_are_undone_by_hand(repo: Repo) -> None:
    statement = "ALTER TABLE shop.order_doc ENABLE ROW LEVEL SECURITY;"
    repo.write("shop", {"migrations/0002_rls.sql": statement})
    assert "correct these in the migrations, by hand" in repo.run("check").output
    assert "never generated" in repo.run("revision", "shop", "-m", "x").output


def test_a_default_alembic_calls_equal_is_a_step_by_hand(repo: Repo) -> None:
    repo.edit_order("column: { default: 0 }", "column: { default: 0.0 }")
    assert repo.run("check").exit_code == 1
    result = repo.run("revision", "shop", "-m", "x")
    assert result.exit_code == 1
    assert "Write the step by hand (--empty)" in result.output
    assert "never generated" not in result.output
    assert len(repo.migrations("shop")) == 1


def test_an_empty_first_migration_makes_its_directory(repo: Repo) -> None:
    shutil.rmtree(repo.root / "modules" / "shop" / "migrations")
    result = repo.run("revision", "shop", "-m", "init", "--empty")
    assert result.exit_code == 0, result.output
    assert [path.name for path in repo.migrations("shop")] == ["0001_init.sql"]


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
