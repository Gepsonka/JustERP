import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scopes as ci

SCOPES, KIND_PATHS, GLOBAL_ALL = ci.load()


def run(*files: str) -> set[str]:
    return ci.affected(list(files), SCOPES, KIND_PATHS, GLOBAL_ALL)


def test_glob_matching() -> None:
    assert ci.matches("apps/api/src/x.py", "apps/api/**")
    assert ci.matches("pyproject.toml", "**/pyproject.toml")
    assert ci.matches("apps/api/pyproject.toml", "**/pyproject.toml")
    assert ci.matches("modules/core/module.yaml", "modules/*/module.yaml")
    assert not ci.matches("modules/core/x/module.yaml", "modules/*/module.yaml")
    assert not ci.matches("apps/apix/a.py", "apps/api/**")


def test_leaf_change_runs_only_that_scope() -> None:
    assert run("packages/erp-remote-sdk/src/erp_remote_sdk/security.py") == {"erp-remote-sdk"}
    # API changes also run the db job (it runs pytest -m db for the API).
    assert run("apps/api/src/erp_api/main.py") == {"api", "e2e", "db"}
    # Worker changes also run the db job (it runs pytest -m db for the worker).
    assert run("apps/worker/src/erp_worker/dispatcher.py") == {"worker", "db"}


def test_core_change_retests_dependents() -> None:
    selected = run("packages/erp-core/src/erp_core/hooks.py")
    assert {"erp-core", "api", "worker", "mcp", "erp-cli", "db", "e2e"} <= selected
    assert "erp-remote-sdk" not in selected
    assert "web" not in selected


def test_frontend_package_change_retests_web_and_e2e() -> None:
    assert run("packages/ui/src/theme/css.ts") == {"ui", "web", "e2e"}
    assert run("packages/engine-web/src/schema.ts") == {"engine", "web", "e2e"}


def test_lockfiles_run_their_kind_and_licenses() -> None:
    selected = run("pnpm-lock.yaml")
    assert {"engine", "ui", "web", "licenses"} <= selected
    assert "erp-core" not in selected
    selected = run("uv.lock")
    assert {"erp-core", "api", "erp-remote-sdk", "licenses"} <= selected
    assert "ui" not in selected


def test_migrations_and_modules_run_db() -> None:
    assert run("supabase/migrations/0004_x.sql") == {"db"}
    selected = run("modules/core/migrations/0003_x.sql")
    assert {"module-core", "db"} <= selected
    assert "mcp" not in selected
    assert "mcp" in run("modules/core/metadata/entities/company.yaml")


def test_ci_changes_run_everything() -> None:
    assert run(".github/workflows/ci.yml") == set(SCOPES)


def test_docs_only_change_runs_nothing() -> None:
    assert run("README.md", "ARCHITECTURE.md") == set()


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


def test_outputs_are_matrices() -> None:
    out = ci.outputs({"api", "ui", "db", "module-core"}, SCOPES)
    assert json.loads(out["python"]) == [
        {"name": "api", "src": "apps/api", "tests": "apps/api/tests"}
    ]
    assert json.loads(out["node"])[0]["package"] == "@justerp/ui"
    assert json.loads(out["modules"])[0]["path"] == "modules/core"
    assert (out["db"], out["e2e"], out["licenses"]) == ("true", "false", "false")
