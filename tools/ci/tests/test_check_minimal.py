import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_script(name: str) -> ModuleType:
    path = Path(__file__).resolve().parents[1] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = _load_script("check_minimal_distribution")


def _clean_build(tmp_path: Path) -> Path:
    build = tmp_path / "build"
    (build / "frontend-modules").mkdir(parents=True)
    (build / "Dockerfile.backend").write_text(
        "FROM python:slim AS builder\nCOPY modules ./modules\nFROM python:slim AS runtime\n",
        encoding="utf-8",
    )
    (build / "Dockerfile.web").write_text(
        "FROM node:slim AS builder\n"
        "COPY modules ./modules\n"
        "FROM nginx:alpine AS runtime\n"
        "COPY build/frontend-modules/index.ts ./apps/web/src/modules/index.ts\n",
        encoding="utf-8",
    )
    (build / "frontend-modules" / "index.ts").write_text(
        'import type { FrontendModule } from "@justerp/engine";\n'
        "export const frontendModules: FrontendModule[] = [];\n",
        encoding="utf-8",
    )
    (build / "docker-compose.yml").write_text("# Modules: (none).\n", encoding="utf-8")
    (build / "helm-values.yaml").write_text("modules: []\n", encoding="utf-8")
    return build


def test_clean_minimal_build_passes(tmp_path: Path) -> None:
    assert check.check_build(_clean_build(tmp_path)) == []


def test_crm_copy_is_reported(tmp_path: Path) -> None:
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8") + "COPY modules/crm ./modules/crm\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("crm" in failure for failure in failures)


def test_runtime_wholesale_copy_is_reported(tmp_path: Path) -> None:
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8") + "COPY modules ./modules\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("runtime copies every module" in failure for failure in failures)


def test_missing_file_is_reported(tmp_path: Path) -> None:
    build = _clean_build(tmp_path)
    (build / "Dockerfile.web").unlink()
    failures = check.check_build(build)
    assert any("missing generated file" in failure for failure in failures)


def test_frontend_import_of_other_module_is_reported(tmp_path: Path) -> None:
    build = _clean_build(tmp_path)
    index = build / "frontend-modules" / "index.ts"
    index.write_text(
        index.read_text(encoding="utf-8") + 'import NotesModule from "@justerp/module-notes";\n',
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("NotesModule" in failure for failure in failures)


def test_webhook_trace_is_reported(tmp_path: Path) -> None:
    """The optional webhooks module leaves no trace in a minimal build."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/webhooks ./modules/webhooks\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("webhooks" in failure for failure in failures)


def test_import_export_trace_is_reported(tmp_path: Path) -> None:
    """The optional import_export module leaves no trace in a minimal build."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/import_export ./modules/import_export\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("import" in failure and "minimal" in failure for failure in failures)


def test_config_trace_is_reported(tmp_path: Path) -> None:
    """The optional config_as_code module leaves no trace in a minimal build."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/config_as_code ./modules/config_as_code\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("config" in failure and "minimal" in failure for failure in failures)


def test_config_route_trace_is_reported(tmp_path: Path) -> None:
    """The stable ``/api/v1/config`` prefix belongs to the module (issue #224)."""
    build = _clean_build(tmp_path)
    web = build / "Dockerfile.web"
    web.write_text(
        web.read_text(encoding="utf-8") + "# config route /api/v1/config/export\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("config" in failure and "minimal" in failure for failure in failures)


def test_openpyxl_in_minimal_requirements_is_reported(tmp_path: Path) -> None:
    """openpyxl is module-level (issue #223): minimal requirements stay clean."""
    build = _clean_build(tmp_path)
    (build / "backend-requirements.txt").write_text("openpyxl==3.1.5\n", encoding="utf-8")
    failures = check.check_build(build)
    assert any("openpyxl" in failure for failure in failures)
