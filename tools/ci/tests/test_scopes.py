import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _load_script(name: str) -> ModuleType:
    """Load a stdlib-only script from tools/ci by file path (no install needed)."""
    path = Path(__file__).resolve().parents[1] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module via sys.modules
    spec.loader.exec_module(module)
    return module


ci = _load_script("scopes")

SCOPES, KIND_PATHS, GLOBAL_ALL = ci.load()


def run(*files: str) -> set[str]:
    selected: set[str] = ci.affected(list(files), SCOPES, KIND_PATHS, GLOBAL_ALL)
    return selected


def test_glob_matching() -> None:
    assert ci.matches("apps/api/src/x.py", "apps/api/**")
    assert ci.matches("pyproject.toml", "**/pyproject.toml")
    assert ci.matches("apps/api/pyproject.toml", "**/pyproject.toml")
    assert ci.matches("modules/core/module.yaml", "modules/*/module.yaml")
    assert not ci.matches("modules/core/x/module.yaml", "modules/*/module.yaml")
    assert not ci.matches("apps/apix/a.py", "apps/api/**")


def test_leaf_change_runs_only_that_scope() -> None:
    # Python sources also run the licenses job: it hosts the
    # platform-dependency gate, which must see every first-party change.
    assert run("packages/erp-remote-sdk/src/erp_remote_sdk/security.py") == {
        "erp-remote-sdk",
        "licenses",
    }
    # API changes also run the db job (it runs pytest -m db for the API),
    # the bench scope (its unit tests import erp_api), the api-reference
    # scope (its drift test regenerates the OpenAPI reference from the API),
    # the openapi-contract scope (its snapshot covers the API routes), and
    # the MCP server (its live tests use the API's test helpers).
    assert run("apps/api/src/erp_api/main.py") == {
        "api",
        "api-reference",
        "bench",
        "e2e",
        "db",
        "licenses",
        "mcp",
        "openapi-contract",
        "pilot",
    }
    # Worker changes also run the db job (it runs pytest -m db for the worker),
    # which pulls the pilot flows (issue #58).
    assert run("apps/worker/src/erp_worker/dispatcher.py") == {
        "worker",
        "db",
        "licenses",
        "pilot",
    }


def test_core_change_retests_dependents() -> None:
    selected = run("packages/erp-core/src/erp_core/hooks.py")
    assert {"erp-core", "api", "worker", "mcp", "erp-cli", "db", "e2e"} <= selected
    assert "erp-remote-sdk" not in selected
    assert "web" not in selected


def test_frontend_package_change_retests_web_and_e2e() -> None:
    assert run("packages/ui/src/theme/css.ts") == {"ui", "web", "e2e", "pilot", "lint"}
    assert run("packages/engine-web/src/schema.ts") == {"engine", "web", "e2e", "pilot", "lint"}


def test_lockfiles_run_their_kind_and_licenses() -> None:
    selected = run("pnpm-lock.yaml")
    assert {"engine", "ui", "web", "licenses"} <= selected
    assert "erp-core" not in selected
    selected = run("uv.lock")
    assert {"erp-core", "api", "erp-remote-sdk", "licenses"} <= selected
    assert "ui" not in selected


def test_migrations_and_modules_run_db() -> None:
    # Platform migrations also reselect the upgrade suite (issue #42)
    # and the pilot flows (issue #58, via the db scope).
    assert run("db/migrations/0004_x.sql") == {"db", "pilot", "upgrade", "lint", "selfhost"}
    selected = run("modules/crm/migrations/0003_x.sql")
    assert {"module-crm", "db", "upgrade"} <= selected
    assert "mcp" not in selected
    assert "mcp" in run("modules/crm/metadata/entities/customer.yaml")
    assert "mcp" in run("modules/webhooks/src/erp_webhooks/definitions/delivery_log.py")
    assert "mcp" in run("modules/crm/backend/src/erp_crm/definitions/customer.py")


def test_the_recorded_answers_of_the_api_run_db() -> None:
    assert {"db", "web"} <= run("apps/web/src/test/serverAnswers.json")
    assert "db" not in run("apps/web/src/test/writeBackend.ts")


def test_the_mcp_server_runs_db() -> None:
    # Its document tools are tested against the real API and database.
    assert {"mcp", "db"} <= run("apps/mcp/src/erp_mcp/api.py")


def test_ci_changes_run_everything() -> None:
    assert run(".github/workflows/ci.yml") == set(SCOPES)


def test_docs_only_change_runs_only_the_docs_check() -> None:
    # ...plus the repository-wide lint job (Prettier formats Markdown).
    assert run("README.md", "ARCHITECTURE.md") == {"docs", "lint"}
    assert run("apps/docs/internal/contributing/index.md") == {"docs", "lint"}
    assert run("skills/REACT.md") == {"docs", "lint"}
    # The lockfile feeds every frontend build, the docs build and the license check.
    assert run("pnpm-lock.yaml") == {
        "auth",
        "distribution",
        "docs",
        "e2e",
        "engine",
        "licenses",
        "lint",
        "pilot",
        "ui",
        "vitest-env",
        "web",
    }
    # The identity migration also runs the sidecar's schema-drift test.
    assert "auth" in run("db/identity/migrations/0001_identity.sql")
    # Docs plus code: both run (bench, api-reference and openapi-contract
    # follow the API change; licenses follows the Python change for the
    # platform-dependency gate).
    assert run("apps/docs/internal/runbooks/migrations.md", "apps/api/src/erp_api/main.py") == {
        "api",
        "api-reference",
        "bench",
        "e2e",
        "db",
        "docs",
        "licenses",
        "lint",
        "mcp",
        "openapi-contract",
        "pilot",
    }


def test_bench_scope_selection() -> None:
    # A change inside tools/bench/ runs the bench scope plus the licenses
    # job (platform-dependency gate): nothing depends on it, and the
    # benchmark run itself is never CI.
    assert run("tools/bench/src/erp_bench/stats.py") == {"bench", "licenses"}
    assert run("tools/bench/tests/test_stats.py") == {"bench", "ci-tools"}


def test_api_reference_scope_selection() -> None:
    # The generator and the pages it produces run the drift check plus the
    # docs build (the generator lives under apps/docs/**). An API change
    # re-runs the drift check because the scope depends on the API.
    assert run("apps/docs/scripts/generate_api_reference.py") == {
        "api-reference",
        "docs",
    }
    assert run("apps/docs/public/api-reference/paths.md") == {"api-reference", "docs", "lint"}
    assert "api-reference" in run("apps/api/src/erp_api/main.py")
    # erp-core changes retest bench (it imports erp_core).
    assert "bench" in run("packages/erp-core/src/erp_core/db.py")


def test_openapi_contract_scope_selection() -> None:
    # The snapshot, its tooling and its tests run the contract gate (alongside
    # the api scope, whose `apps/api/**` paths cover them); an API change
    # re-runs the gate because the scope depends on the API.
    assert {"api", "openapi-contract"} <= run("apps/api/openapi/openapi.v1.json")
    assert {"api", "openapi-contract"} <= run("apps/api/scripts/dump_openapi.py")
    assert {"api", "openapi-contract"} <= run("apps/api/tests/test_ui_api_contract.py")
    assert "openapi-contract" in run("apps/api/src/erp_api/main.py")
    # Modules mount routes into the snapshot: a route can change it without touching apps/api.
    for path in ("src/erp_crm/api.py", "backend/erp_crm/api.py", "module.yaml", "pyproject.toml"):
        assert "openapi-contract" in run(f"modules/crm/{path}"), path
    assert "openapi-contract" not in run("modules/crm/tests/test_crm.py")


def test_pilot_scope_selection() -> None:
    # The pilot fixture, its flows and the live project run the pilot
    # job (issue #58) alongside the scopes that own the touched files.
    assert "pilot" in run("apps/api/tests/pilot_fixture.py")
    assert "pilot" in run("apps/api/tests/test_pilot_quote_to_delivery.py")
    assert "pilot" in run("apps/api/tests/pilot_seed.py")
    assert "pilot" in run("apps/web/e2e-live/quote-to-delivery.spec.ts")
    assert "pilot" in run("apps/web/playwright.live.config.ts")
    # Unrelated leaf changes never pull the pilot flows (issue #290).
    assert "pilot" not in run("packages/erp-remote-sdk/src/erp_remote_sdk/security.py")
    assert "pilot" not in run("tools/bench/src/erp_bench/stats.py")


def test_module_dependencies_from_manifest(tmp_path: Path) -> None:
    for name, depends in [
        ("core", "depends: []"),
        ("crm", "depends:\n  - core >=1.0,<2.0\n"),
        ("sales", "depends: [crm >=1.2, core]"),
    ]:
        (tmp_path / "modules" / name).mkdir(parents=True)
        (tmp_path / "modules" / name / "module.yaml").write_text(f"name: {name}\n{depends}\n")
    found = {s.name: s.deps for s in ci.discover_modules(tmp_path)}
    assert found == {
        "module-core": [],
        "module-crm": ["module-core"],
        "module-sales": ["module-crm", "module-core"],
    }


def test_a_shipped_label_runs_the_checks_that_draw_it() -> None:
    label = run("modules/inventory/metadata/labels/item.yaml")
    assert {"module-inventory", "module-labels"} <= label
    assert "module-labels" not in run("modules/inventory/src/erp_inventory/definitions/item.py")


def test_shipped_rights_run_the_check_that_everybody_can_print() -> None:
    assert "module-printing" in run("modules/purchasing/metadata/permissions.yaml")
    assert "module-printing" in run("modules/purchasing/metadata/entities/supplier.yaml")
    assert "module-printing" in run("modules/sales/src/erp_sales/definitions/sales_order.py")
    assert "module-printing" not in run("modules/purchasing/metadata/views/supplier.yaml")


def test_module_backend_detected_from_pyproject(tmp_path: Path) -> None:
    (tmp_path / "modules" / "plain").mkdir(parents=True)
    (tmp_path / "modules" / "plain" / "module.yaml").write_text("name: plain\n")
    (tmp_path / "modules" / "rootpkg").mkdir(parents=True)
    (tmp_path / "modules" / "rootpkg" / "module.yaml").write_text("name: rootpkg\n")
    (tmp_path / "modules" / "rootpkg" / "pyproject.toml").write_text(
        '[project]\nname = "example-rootpkg"\nversion = "0.1.0"\n'
    )
    (tmp_path / "modules" / "subpkg" / "backend").mkdir(parents=True)
    (tmp_path / "modules" / "subpkg" / "module.yaml").write_text("name: subpkg\n")
    (tmp_path / "modules" / "subpkg" / "backend" / "pyproject.toml").write_text(
        '[project]\nname = "example-subpkg"\nversion = "0.1.0"\n'
    )
    found = {s.name: s.backend for s in ci.discover_modules(tmp_path)}
    assert found == {
        "module-plain": None,
        "module-rootpkg": "modules/rootpkg",
        "module-subpkg": "modules/subpkg/backend",
    }
    scopes = {s.name: s for s in ci.discover_modules(tmp_path)}
    out = ci.outputs({"module-rootpkg", "module-subpkg"}, scopes)
    assert json.loads(out["modules"]) == [
        {
            "name": "module-rootpkg",
            "path": "modules/rootpkg",
            "tests": "",
            "package": "",
            "backend": "modules/rootpkg",
        },
        {
            "name": "module-subpkg",
            "path": "modules/subpkg",
            "tests": "",
            "package": "",
            "backend": "modules/subpkg/backend",
        },
    ]


def test_outputs_are_matrices() -> None:
    out = ci.outputs({"api", "ui", "db", "module-crm"}, SCOPES)
    assert json.loads(out["python"]) == [
        {"name": "api", "src": "apps/api", "tests": "apps/api/tests"}
    ]
    assert json.loads(out["node"])[0]["package"] == "@justerp/ui"
    assert json.loads(out["modules"])[0]["path"] == "modules/crm"
    assert (out["db"], out["e2e"], out["licenses"]) == ("true", "false", "false")


def test_business_module_change_skips_platform_scopes() -> None:
    # Issue #177: a business-module change runs only module scopes (its own
    # and those of the modules that depend on it, such as sales) plus db for
    # its migrations, never the platform test scopes. Issue #42 adds the
    # upgrade suite: module metadata/migrations feed it. The licenses job
    # still runs: it hosts the platform-dependency gate, which must see
    # module code changes too (a refactor can orphan a platform dependency
    # without touching a manifest).
    selected = run("modules/crm/backend/src/erp_crm/service.py")
    assert {"module-crm", "db", "pilot", "upgrade", "licenses"} <= selected
    assert {scope for scope in selected if not scope.startswith("module-")} == {
        "db",
        "licenses",
        "openapi-contract",
        "pilot",
        "upgrade",
    }
    for platform in ("api", "erp-core", "worker", "erp-cli", "minimal", "standard", "mcp"):
        assert platform not in selected


def test_minimal_scope_selection() -> None:
    assert run("examples/minimal/justerp.deploy.yaml") == {"minimal", "lint"}
    selected = run("tools/erp-cli/src/erp_cli/build.py")
    assert {"erp-cli", "minimal", "standard"} <= selected
    # A pure business-module change never triggers the core-only gate.
    assert "minimal" not in run("modules/crm/backend/src/erp_crm/service.py")
    assert "minimal" not in run("modules/crm/metadata/entities/customer.yaml")
    assert "standard" not in run("modules/crm/backend/src/erp_crm/service.py")


def test_standard_scope_selection() -> None:
    # Named distributions feed erp-cli (the resolver reads them), so they
    # run erp-cli plus dependents; the gates themselves are subset-checked.
    assert {"standard"} <= run("distributions/standard.yaml")
    assert "minimal" not in run("distributions/standard.yaml")
    assert {"standard"} <= run("distributions/crm.yaml")
    assert {"minimal", "standard"} <= run("distributions/minimal.yaml")
    selected = run("schemas/distribution.schema.json")
    assert {"erp-cli", "minimal", "standard"} <= selected
    # Business changes never trigger the distribution gates.
    assert "standard" not in run("modules/crm/metadata/entities/customer.yaml")


def test_outputs_include_minimal_flag() -> None:
    out = ci.outputs({"minimal", "api"}, SCOPES)
    assert out["minimal"] == "true"
    out = ci.outputs({"api"}, SCOPES)
    assert out["minimal"] == "false"


def test_upgrade_scope_selection() -> None:
    # Issue #42: the upgrade suite runs when the metadata engine, the
    # module CLI, platform migrations, any business module, or the tool
    # itself changes -- and nothing else pulls it in.
    assert "upgrade" in run("packages/erp-core/src/erp_core/metadata/compiler.py")
    assert "upgrade" in run("tools/erp-cli/src/erp_cli/modules.py")
    assert "upgrade" in run("db/migrations/0004_x.sql")
    assert "upgrade" in run("modules/crm/backend/src/erp_crm/service.py")
    assert "upgrade" in run("modules/crm/metadata/entities/customer.yaml")
    assert "upgrade" in run("tools/ci/upgrade_snapshot.py")
    assert "upgrade" not in run("apps/docs/internal/contributing/index.md")
    assert "upgrade" not in run("apps/api/src/erp_api/main.py")
    assert "upgrade" not in run("apps/worker/src/erp_worker/dispatcher.py")
    assert "upgrade" not in run("packages/ui/src/theme/css.ts")


def test_selfhost_scope_selection() -> None:
    # Issue #328: the compose quick start reruns when its files, the images
    # it builds, the platform migrations or the auth sidecar change, never
    # for a business module or an unrelated platform change.
    for path in (
        "docker-compose.yml",
        ".env.example",
        "db/Dockerfile",
        "db/migrations/0004_x.sql",
        "apps/auth/src/main.ts",
        "apps/api/Dockerfile",
        "apps/web/Dockerfile",
        "tools/ci/selfhost-smoke.sh",
    ):
        assert "selfhost" in run(path), path
    assert "selfhost" not in run("modules/crm/backend/src/erp_crm/service.py")
    assert "selfhost" not in run("modules/crm/migrations/0003_x.sql")
    assert "selfhost" not in run("apps/api/src/erp_api/main.py")
    assert "selfhost" not in run("README.md")


def test_outputs_include_selfhost_flag() -> None:
    assert ci.outputs({"selfhost"}, SCOPES)["selfhost"] == "true"
    assert ci.outputs({"api"}, SCOPES)["selfhost"] == "false"


def test_distribution_scope_selection() -> None:
    # Issue #608: building and starting a distribution takes minutes, so only what
    # decides whether that works selects it.
    for path in (
        "tools/erp-cli/src/erp_cli/build.py",
        "tools/erp-cli/src/erp_cli/build_deps.py",
        "distributions/standard.yaml",
        "modules/new_one/module.yaml",
        "modules/crm/pyproject.toml",
        "packages/erp-core/pyproject.toml",
        "uv.lock",
        "pnpm-lock.yaml",
        "apps/auth/Dockerfile",
        "apps/web/nginx.conf",
        "apps/web/src/modules/index.ts",
        "tools/ci/distribution_smoke.py",
    ):
        assert "distribution" in run(path), path
    for path in (
        "modules/crm/backend/src/erp_crm/service.py",
        "modules/crm/frontend/src/index.ts",
        "apps/api/src/erp_api/main.py",
        "apps/web/src/views/FormView.tsx",
        "packages/erp-core/src/erp_core/storage.py",
        "tools/erp-cli/src/erp_cli/tenant.py",
        "docker-compose.yml",
        "README.md",
    ):
        assert "distribution" not in run(path), path
    assert ci.outputs({"distribution"}, SCOPES)["distribution"] == "true"
    assert ci.outputs({"api"}, SCOPES)["distribution"] == "false"


def test_outputs_include_upgrade_flag() -> None:
    out = ci.outputs({"upgrade", "api"}, SCOPES)
    assert out["upgrade"] == "true"
    out = ci.outputs({"api"}, SCOPES)
    assert out["upgrade"] == "false"


def test_i18n_scope_selection() -> None:
    # Kernel catalogs, the check tool, module catalogs and language
    # declarations, and converted shell files run the i18n gate (issue 254).
    assert "i18n" in run("packages/erp-core/src/erp_core/i18n/catalogs/de.json")
    assert "i18n" in run("tools/erp-cli/src/erp_cli/i18n.py")
    assert "i18n" in run("apps/web/src/app/AppShell.tsx")
    assert "i18n" in run("packages/engine-web/src/i18n/registry.ts")
    assert "i18n" in run("packages/ui/src/components/error-boundary.tsx")
    assert "i18n" in run("modules/crm/src/erp_crm/i18n/de.json")
    assert "i18n" in run("modules/crm/module.yaml")
    assert "i18n" in run("modules/crm/frontend/src/ConvertLeadPanel.tsx")
    assert "i18n" in run("schemas/module.schema.json")
    assert "i18n" in run("apps/api/src/erp_api/languages.py")
    # Unrelated backend and frontend files do not.
    assert "i18n" not in run("apps/api/src/erp_api/main.py")
    assert "i18n" not in run("packages/engine-web/src/schema.ts")
    assert "i18n" not in run("apps/docs/internal/contributing/index.md")


def test_outputs_include_i18n_flag() -> None:
    out = ci.outputs({"i18n", "api"}, SCOPES)
    assert out["i18n"] == "true"
    out = ci.outputs({"api"}, SCOPES)
    assert out["i18n"] == "false"


def test_lint_scope_selection() -> None:
    # Non-code files and the lint configs run the repository-wide lint job...
    for path in (
        "db/migrations/0004_x.sql",
        ".github/workflows/tests.yml",
        "modules/crm/metadata/entities/customer.yaml",
        "schemas/module.schema.json",
        "deploy/helm/justerp/ci/entrypoint-stub.sh",
        ".sqlfluff",
        ".yamllint.yaml",
        ".prettierignore",
    ):
        assert "lint" in run(path), path
    # ...Python is linted by its own scope job (ruff, mypy), not by this one.
    assert "lint" not in run("apps/api/src/erp_api/main.py")
    assert ci.outputs(run(".sqlfluff"), SCOPES)["lint"] == "true"
    assert ci.outputs(run("apps/api/src/erp_api/main.py"), SCOPES)["lint"] == "false"


# --- Database test shards (issue #422) ------------------------------------------------------

DB_TESTS = ci.load_db_tests()
PLATFORM_DB_TESTS = {
    "packages/erp-core/tests",
    "apps/api/tests",
    "apps/worker/tests",
    "apps/mcp/tests",
    "tools/erp-cli/tests",
    "tools/bench/tests",
}
MODULE_DB_TESTS = {s.tests for s in SCOPES.values() if s.kind == "module" and s.tests}


def db_dirs(*files: str) -> set[str]:
    selected: set[str] = ci.db_test_dirs(
        list(files), SCOPES, KIND_PATHS, GLOBAL_ALL, db_tests=DB_TESTS
    )
    return selected


def modules_of(dirs: set[str]) -> set[str]:
    return {d.split("/")[1] for d in dirs if d.startswith("modules/")}


def test_a_full_run_puts_every_test_directory_in_one_shard() -> None:
    every = ci.db_test_dirs(None, SCOPES, KIND_PATHS, GLOBAL_ALL, db_tests=DB_TESTS)
    assert every == PLATFORM_DB_TESTS | MODULE_DB_TESTS
    shards = ci.db_shards(every, DB_TESTS)
    assert [s["name"] for s in shards] == list(DB_TESTS.shards)
    args = [a for s in shards for a in s["args"].split()]
    paths = [a for a in args if not a.startswith("--")]
    files = {p for p in paths if p.endswith(".py")}
    assert sorted(set(paths) - files) == sorted(every)
    assert len(paths) == len(set(paths))
    # A file with a job of its own, and the upgrade suite, are left out of their directory's.
    assert sorted(a for a in args if a.startswith("--")) == sorted(
        f"--ignore={path}" for path in {DB_TESTS.upgrade, *files}
    )
    assert all((ci.ROOT / path).is_file() for path in files)


def test_a_file_with_a_job_of_its_own_runs_with_its_directory() -> None:
    db_tests = ci.DbTests(
        shards={"a": ["x/tests"], "b": ["x/tests/test_slow.py", "y/tests"]},
        walkers=[],
        upgrade="x/tests/test_up.py",
    )
    assert ci.db_shards({"x/tests", "y/tests"}, db_tests) == [
        {
            "name": "a",
            "args": "x/tests --ignore=x/tests/test_up.py --ignore=x/tests/test_slow.py",
        },
        {"name": "b", "args": "x/tests/test_slow.py y/tests"},
    ]
    assert ci.db_shards({"y/tests"}, db_tests) == [{"name": "b", "args": "y/tests"}]


def test_platform_changes_run_every_database_test() -> None:
    for path in (
        "packages/erp-core/src/erp_core/hooks.py",
        "apps/api/src/erp_api/main.py",
        "apps/worker/src/erp_worker/dispatcher.py",
        "tools/erp-cli/src/erp_cli/modules.py",
        "db/migrations/0004_x.sql",
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/tests.yml",
        "tools/ci/scopes.toml",
        "schemas/module.schema.json",
        "apps/api/tests/scratch.py",
    ):
        assert db_dirs(path) == PLATFORM_DB_TESTS | MODULE_DB_TESTS, path
        # ...also next to a module change.
        assert db_dirs(path, "modules/webhooks/x.py") == PLATFORM_DB_TESTS | MODULE_DB_TESTS


def test_changes_outside_the_database_run_no_shard() -> None:
    assert db_dirs("README.md", "apps/docs/internal/contributing/index.md") == set()
    assert db_dirs("packages/ui/src/theme/css.ts") == set()
    assert db_dirs() == set()
    assert ci.db_shards(set(), DB_TESTS) == []


def test_an_mcp_change_runs_only_the_mcp_tests() -> None:
    assert db_dirs("apps/mcp/src/erp_mcp/api.py", "README.md") == {"apps/mcp/tests"}


def test_a_module_change_runs_the_platform_suites_and_the_modules_it_affects() -> None:
    dirs = db_dirs("modules/webhooks/src/erp_webhooks/api.py")
    assert dirs >= PLATFORM_DB_TESTS
    # Invoicing's tests look for a person's data in the deliveries.
    assert modules_of(dirs) == {"webhooks", "invoicing", *DB_TESTS.walkers}

    # Declared dependents (sales depends on crm) and `uses` of their features
    # (invoicing reads sales.invoice_sources) are retested.
    crm = modules_of(db_dirs("modules/crm/metadata/entities/customer.yaml"))
    assert {"crm", "sales", "invoicing", *DB_TESTS.walkers} <= crm
    assert not crm & {"masterdata", "tax_hu", "import_export"}

    # `uses` without any reference in the tests: inventory validates against masterdata.uom.
    assert "inventory" in modules_of(db_dirs("modules/masterdata/module.yaml"))
    # A reference in the tests without a declaration: invoicing prices with the tax_hu pack.
    assert "invoicing" in modules_of(db_dirs("modules/tax_hu/src/erp_tax_hu/x.py"))

    # The kernel reads every ledger when a document is cancelled: an accounting
    # ledger change reaches the stock documents, which never name accounting.
    accounting = modules_of(
        db_dirs("modules/accounting/src/erp_accounting/definitions/gl_entry.py")
    )
    assert {"accounting", "inventory", "purchasing", "sales"} <= accounting
    ledgers = {m.name for m in ci.ROOT.glob("modules/*") if ci.declares_ledger(m)}
    assert ledgers == {"accounting", "inventory"}

    both = modules_of(db_dirs("modules/webhooks/x.py", "modules/tax_hu/x.py"))
    assert {"webhooks", "tax_hu", "invoicing"} <= both


def test_the_isolation_walks_attack_files_tie_no_modules_together(tmp_path: Path) -> None:
    for name, test_file in (("shop", "shop_attacks.py"), ("till", "test_till.py")):
        tests = tmp_path / "modules" / name / "tests"
        tests.mkdir(parents=True)
        (tests / test_file).write_text('ENTITY = "crm.Customer"\n')

    references = ci.module_references(tmp_path, {"crm", "shop", "till"})
    assert references == {"crm": set(), "shop": set(), "till": {"crm"}}


def test_module_features_match_the_manifests() -> None:
    # scopes.py reads module.yaml without a YAML library (it runs before any install).
    yaml = pytest.importorskip("yaml")
    for manifest in sorted(ci.ROOT.glob("modules/*/module.yaml")):
        data = yaml.safe_load(manifest.read_text())
        provided = set(data.get("provides", {}).get("features", []))
        used = {entry["feature"] for entry in data.get("uses", [])}
        assert ci.module_features(manifest) == (provided, used), manifest


def test_a_new_module_lands_in_the_shard_for_the_rest(tmp_path: Path) -> None:
    named = {d for dirs in DB_TESTS.shards.values() for d in dirs}
    assert ci.OTHER_MODULES in named
    shards = ci.db_shards({"modules/brand_new/tests"}, DB_TESTS)
    assert [s["args"] for s in shards] == ["modules/brand_new/tests"]


def test_walkers_are_modules_with_tests() -> None:
    assert {f"modules/{name}/tests" for name in DB_TESTS.walkers} <= MODULE_DB_TESTS


def test_main_prints_the_shard_matrix(capsys: pytest.CaptureFixture[str]) -> None:
    assert ci.main(["--files", "apps/mcp/src/erp_mcp/api.py"]) == 0
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert lines["db"] == "true"
    assert [s["args"] for s in json.loads(lines["db_shards"])] == ["apps/mcp/tests"]
    assert ci.main(["--files", "README.md"]) == 0
    assert "db_shards=[]" in capsys.readouterr().out


def test_the_commit_guards_run_for_every_module_change() -> None:
    """A module endpoint alone can answer before its commit (issue #409)."""
    selected = run("modules/sales/src/erp_sales/api.py")
    assert "api" not in selected  # so the api suite would not catch it
    assert json.loads(ci.outputs(selected, SCOPES)["modules"])

    job = (ci.ROOT / ".github/workflows/tests.yml").read_text().split("\n  tenant-sql:\n")[1]
    job = re.split(r"\n  \w[\w-]*:\n", job)[0]
    assert "if: inputs.python != '[]' || inputs.modules != '[]'" in job
    assert "apps/api/tests/test_dependency_scope.py" in job
    assert "packages/erp-core/tests/test_connection_class.py" in job
    assert "packages/erp-core/tests/test_table_definitions.py" in job


# --- Gaps found in review (issue #422) ------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "db/tests/test_x.py",
        "deploy/tests/test_x.py",
        "packages/newpkg/tests/test_x.py",
        "tools/newtool/tests/x_test.py",
        "examples/foo/tests/conftest.py",
        "tests/test_x.py",
    ],
)
def test_a_new_test_file_anywhere_runs_the_shard_check(path: str) -> None:
    # The check is in the tenant SQL guard job, which runs when a Python scope is selected.
    assert json.loads(ci.outputs(run(path), SCOPES)["python"])
    job = (ci.ROOT / ".github/workflows/tests.yml").read_text().split("\n  tenant-sql:\n")[1]
    job = re.split(r"\n  \w[\w-]*:\n", job)[0]
    assert "if: inputs.python != '[]' || inputs.modules != '[]'" in job
    assert "tools/ci/check_db_test_shards.py" in job


@pytest.mark.parametrize(
    "schema",
    [
        "workflow.schema.json",
        "permissions.schema.json",
        "record_rules.schema.json",
        "report.schema.json",
        "patch.schema.json",
        "expressions/vectors.json",
    ],
)
def test_a_schema_the_engine_loads_runs_its_tests(schema: str) -> None:
    assert {"erp-core", "api", "db"} <= run(f"schemas/{schema}")
    assert db_dirs(f"schemas/{schema}") == PLATFORM_DB_TESTS | MODULE_DB_TESTS


def test_the_shared_vectors_run_the_frontend_engine_too() -> None:
    assert "engine" in run("schemas/expressions/vectors.json")
    assert "engine" in run("packages/erp-core/src/erp_core/i18n/vectors.json")


@pytest.mark.parametrize("path", ["docker-compose.yml", ".env.example"])
def test_the_compose_files_run_what_starts_from_them(path: str) -> None:
    assert {"db", "upgrade", "pilot", "selfhost", "erp-cli", "ci-tools"} <= run(path)
    assert db_dirs(path) == PLATFORM_DB_TESTS | MODULE_DB_TESTS


def _git(root: Path, *args: str) -> str:
    settings = ["user.name=t", "user.email=t@example.test", "commit.gpgsign=false"]
    options = [part for setting in settings for part in ("-c", setting)]
    return subprocess.run(
        ["git", *options, *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


def _commit(root: Path, files: dict[str, str]) -> str:
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    return _git(root, "rev-parse", "HEAD")


def test_an_empty_base_commit_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    # git would read "...HEAD" as no change at all, and nothing would be tested.
    with pytest.raises(SystemExit) as refused:
        ci.main(["--base", ""])
    assert refused.value.code != 0
    assert "needs a commit" in capsys.readouterr().err


def test_changed_files_keeps_a_non_ascii_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(tmp_path, "init", "-q")
    # git's default, whatever this machine is configured with.
    _git(tmp_path, "config", "core.quotepath", "true")
    base = _commit(tmp_path, {"README.md": "x\n"})
    path = "modules/tax_hu/src/erp_tax_hu/data/\u00e1fa.txt"
    head = _commit(tmp_path, {path: "27\n"})
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    assert ci.changed_files(base, head) == [path]


#: A module tree where `trade`, `shop` and `till` each depend on `books` in one way.
MODULES_BEFORE = {
    "modules/books/module.yaml": "name: books\nprovides:\n  features: [books.post]\n",
    "modules/books/metadata/entities/entry.yaml": "name: Entry\nledger:\n  x: 1\n",
    "modules/trade/module.yaml": "name: trade\n",
    "modules/trade/metadata/entities/move.yaml": "name: Move\nledger:\n  x: 1\n",
    "modules/shop/module.yaml": "name: shop\ndepends: [books]\n",
    "modules/till/module.yaml": "name: till\nuses:\n  - feature: books.post\n",
    **{f"modules/{m}/tests/test_{m}.py": "" for m in ("books", "trade", "shop", "till")},
}


@pytest.mark.parametrize("package", ["src", "backend/src"])
def test_a_ledger_is_found_in_both_kinds_of_definitions(tmp_path: Path, package: str) -> None:
    old = tmp_path / "old/metadata/entities/entry.yaml"
    new = tmp_path / "new" / package / "erp_new/definitions/entry.py"
    plain = tmp_path / "plain/src/erp_plain/definitions/note.py"
    for path, text in (
        (old, "entity: Entry\nledger:\n  x: 1\n"),
        (new, 'class Entry(Entity):\n    ledger = Ledger(dimensions=["a"], amounts=["b"])\n'),
        (plain, "class Note(Entity):\n    text = Text()\n"),
    ):
        path.parent.mkdir(parents=True)
        path.write_text(text)
    assert ci.declares_ledger(tmp_path / "old")
    assert ci.declares_ledger(tmp_path / "new")
    assert not ci.declares_ledger(tmp_path / "plain")


@pytest.mark.parametrize(
    ("removed", "lost"),
    [
        ({"modules/books/metadata/entities/entry.yaml": "name: Entry\n"}, "trade"),
        ({"modules/shop/module.yaml": "name: shop\n"}, "shop"),
        ({"modules/books/module.yaml": "name: books\n"}, "till"),
    ],
    ids=["ledger", "depends", "provides"],
)
def test_a_removed_link_between_modules_still_counts(
    removed: dict[str, str],
    lost: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(tmp_path, "init", "-q")
    base = _commit(tmp_path, MODULES_BEFORE)
    # The same change adds a module, which the base does not have.
    _commit(
        tmp_path,
        {
            **removed,
            "modules/books/service.py": "",
            "modules/fresh/module.yaml": "name: fresh\n",
        },
    )
    loaded = ci.load(tmp_path)
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "load", lambda: loaded)

    head_only = ci.db_test_dirs(["modules/books/service.py"], *loaded, db_tests=DB_TESTS)
    assert lost not in modules_of(head_only)

    assert ci.main(["--base", base, "--head", "HEAD"]) == 0
    printed = capsys.readouterr().out.split("db_shards=")[1]
    args = " ".join(shard["args"] for shard in json.loads(printed))
    assert f"modules/{lost}/tests" in args.split()


@pytest.mark.parametrize(
    "path",
    [
        "modules/crm/module.yaml",
        "modules/crm/frontend/src/index.ts",
        "packages/ui/src/components/icon.tsx",
        "packages/erp-core/src/erp_core/kernel/navigation.py",
        "apps/web/e2e-built/navigation.json",
    ],
)
def test_what_names_an_icon_runs_the_icon_guard(path: str) -> None:
    assert "ci-tools" in run(path)
