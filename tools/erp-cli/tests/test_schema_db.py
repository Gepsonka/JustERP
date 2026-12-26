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
    assert set(matching[1].strip().split(", ")) == shipped


def test_initial_migrations_match_and_leave_no_database_behind(
    repo: Repo, admin_dsn: str, scratch_prefix: str
) -> None:
    result = repo.run("check")
    assert result.exit_code == 0, result.output
    assert "migrations match the metadata: books, shop" in result.output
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
    "function": (_FUNCTION.format("shop"), "- object one(): function"),
    "trigger": (
        _TRIGGER,
        "- object order_doc.trg: trigger",
    ),
    "view": ("CREATE VIEW shop.v AS SELECT 1 AS a", "- object v: view"),
    "sequence": ("CREATE SEQUENCE shop.s", "- object s: sequence"),
    "enum": ("CREATE TYPE shop.e AS ENUM ('a')", "- object e: enum type"),
    "domain": ("CREATE DOMAIN shop.d AS text", "- object d: domain"),
    "composite type": ("CREATE TYPE shop.c AS (a text)", "- object c: composite type"),
    "row-level security": (
        "ALTER TABLE shop.order_doc ENABLE ROW LEVEL SECURITY",
        "- table order_doc: table ROW LEVEL SECURITY",
    ),
    "policy": ("CREATE POLICY p ON shop.order_doc USING (true)", "- object order_doc.p: policy"),
    "rule": (
        "CREATE RULE r AS ON DELETE TO shop.order_doc DO INSTEAD NOTHING",
        "- object order_doc.r: rule",
    ),
    "statistics": (
        "CREATE STATISTICS shop.st ON customer, status FROM shop.order_doc",
        "- object order_doc.st: extended statistics",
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
    assert "take these out of the migrations" in repo.run("check").output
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
    "a kernel function": (_FUNCTION.format("core"), "- object core.one(): function"),
    "a public table": ("CREATE TABLE public.t (a int)", "- table public.t: table"),
    "a new schema": ("CREATE SCHEMA extra", "- schema extra"),
}


@pytest.mark.parametrize("change", OUTSIDE)
def test_a_module_may_not_change_what_belongs_to_others(repo: Repo, change: str) -> None:
    statement, line = OUTSIDE[change]
    repo.write("shop", {"migrations/0002_extra.sql": f"{statement};"})
    result = repo.run("check")
    assert result.exit_code == 1
    assert "module shop: its migrations change what belongs to others" in result.output
    assert line in result.output
    assert "module books" not in result.output  # the one at fault is named, not its victim


def test_the_first_drops_free_the_foreign_keys(repo: Repo) -> None:
    """Dropping a link and its target table: the key goes before the index and the table."""
    repo.write(
        "shop",
        {"metadata/entities/kind.yaml": "entity: Kind\nmodule: shop\ntable: shop.kind\nlabel: K\n"},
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


def test_hand_written_modules_still_declare_their_links(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("erp_cli.schema.HAND_WRITTEN_MODULES", frozenset({"shop"}))
    assert "hand-written, not compared" in repo.run("check").output
    repo.edit_order("target: extras.Thing", "target: nowhere.Thing")
    result = repo.run("check")
    assert result.exit_code == 1
    assert "neither depends on 'nowhere' nor uses" in result.output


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
        (JOB.replace("type: binary", "type: blob"), "columns/2/type: 'blob' is not one of"),
        (JOB.replace("shop.job", "books.job"), "'table' must be 'shop.<name>', got 'books.job'"),
        (JOB + "purpose: jobs\n", "'purpose' was unexpected"),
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
    assert "table 'shop.job' is declared twice" in repo.run("check").output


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


def test_patch_columns_are_the_patching_modules_own_step(repo: Repo) -> None:
    repo.write("shop", {"metadata/patches/account.yaml": PATCH})
    missing = repo.run("check")
    assert missing.exit_code == 1
    advice = "module shop: its patch declares books.account.tier, but no migration adds it."
    assert advice in missing.output
    revision = repo.run("revision", "shop", "-m", "tier")
    assert revision.exit_code == 1
    assert advice in revision.output
    assert "`erp db revision shop -m <what> --empty`" in revision.output
    assert "already match" not in revision.output

    # The column and rules on it are expected, for the owner's comparison too.
    add = (
        "ALTER TABLE books.account ADD COLUMN tier text;"
        " CREATE INDEX ix_account_tier ON books.account (tenant_id, tier);"
    )
    repo.write("shop", {"migrations/0002_tier.sql": add})
    result = repo.run("check")
    assert result.exit_code == 0, result.output

    # It is no licence to change the owner's index.
    replace = (
        " DROP INDEX books.uq_account_tenant_id_code;"
        " CREATE UNIQUE INDEX uq_account_tenant_id_code ON books.account (tenant_id, tier);"
    )
    repo.write("shop", {"migrations/0002_tier.sql": add + replace})
    output = repo.run("check").output
    assert "- index books.account.uq_account_tenant_id_code" in output
    assert "+ index books.account.uq_account_tenant_id_code" in output


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        (PATCH.replace("Account", "Nope"), "unknown target entity 'books.Nope'"),
        (PATCH.replace("name: tier, ", ""), "every entry of 'add_fields' needs a 'name'"),
        ("target: [", "invalid YAML"),
        ("- target", "a patch is a mapping"),
    ],
)
def test_a_bad_patch_is_named(repo: Repo, patch: str, message: str) -> None:
    repo.write("shop", {"metadata/patches/x.yaml": patch})
    for command in (["check"], ["revision", "shop", "-m", "x"]):
        result = repo.run(*command)
        assert result.exit_code == 1
        assert f"error: modules/shop/metadata/patches/x.yaml: {message}" in result.output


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
    assert "take these out of the migrations" in repo.run("check").output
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


def test_hand_written_modules_are_not_generated(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("erp_cli.schema.HAND_WRITTEN_MODULES", frozenset({"shop"}))
    result = repo.run("revision", "shop", "-m", "x")
    assert result.exit_code == 2
    assert "hand-written" in result.output
