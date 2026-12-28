import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_script(name: str) -> ModuleType:
    path = Path(__file__).resolve().parents[1] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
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


def test_accounting_trace_is_reported(tmp_path: Path) -> None:
    """The optional accounting module leaves no trace in a minimal build."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/accounting ./modules/accounting\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("accounting" in failure and "minimal" in failure for failure in failures)


def test_accounting_table_trace_is_reported(tmp_path: Path) -> None:
    """The ``gl_entry`` ledger table belongs to the module (issue #59)."""
    build = _clean_build(tmp_path)
    web = build / "Dockerfile.web"
    web.write_text(
        web.read_text(encoding="utf-8") + "# ledger table gl_entry\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("accounting" in failure and "minimal" in failure for failure in failures)


def test_compliance_trace_is_reported(tmp_path: Path) -> None:
    """The optional compliance module leaves no trace in a minimal build."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/compliance ./modules/compliance\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("compliance" in failure and "minimal" in failure for failure in failures)


def test_compliance_route_trace_is_reported(tmp_path: Path) -> None:
    """The stable ``/api/v1/compliance`` prefix belongs to the module."""
    build = _clean_build(tmp_path)
    web = build / "Dockerfile.web"
    web.write_text(
        web.read_text(encoding="utf-8") + "# compliance route /api/v1/compliance/exports\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("compliance" in failure and "minimal" in failure for failure in failures)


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
    """Openpyxl is module-level (issue #223): minimal requirements stay clean."""
    build = _clean_build(tmp_path)
    (build / "backend-requirements.txt").write_text("openpyxl==3.1.5\n", encoding="utf-8")
    failures = check.check_build(build)
    assert any("openpyxl" in failure for failure in failures)


def test_jinja_in_minimal_thirdparty_is_reported(tmp_path: Path) -> None:
    """A printing-module library in a minimal build names the module and dimension."""
    build = _clean_build(tmp_path)
    (build / "backend-thirdparty-requirements.txt").write_text(
        "jinja2==3.1.6\n    --hash=sha256:aaa\n", encoding="utf-8"
    )
    failures = check.check_build(build)
    assert any("jinja2" in failure and "python dependency" in failure for failure in failures)


def test_nonempty_thirdparty_in_minimal_is_reported(tmp_path: Path) -> None:
    """Any third-party content at all fails a minimal build, even unknown libs."""
    build = _clean_build(tmp_path)
    (build / "backend-thirdparty-requirements.txt").write_text(
        "someotherlib==1.0\n    --hash=sha256:aaa\n", encoding="utf-8"
    )
    failures = check.check_build(build)
    assert any("non-empty" in failure for failure in failures)


def test_apt_install_in_minimal_is_reported(tmp_path: Path) -> None:
    """System libraries ship for selected modules only."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "RUN apt-get update && apt-get install -y --no-install-recommends libpango-1.0-0\n",
        encoding="utf-8",
    )
    failures = check.check_build(build)
    assert any("system" in failure.lower() and "minimal" in failure for failure in failures)


# ---------------------------------------------------------------------------
# Generic repo-derived loop (issue #221): any module, any dimension
# ---------------------------------------------------------------------------

FAKE_MANIFEST = """\
name: fakeprobe
version: 0.1.0
api_prefix: /api/v1/fakeprobe
python_package: erp_fakeprobe
frontend_package: "@justerp/module-fakeprobe"
provides:
  entities:
    - fakeprobe.Widget
navigation:
  - label: Widgets
    icon: Box
    entity: fakeprobe.Widget
"""


def _fake_repo(tmp_path: Path) -> Path:
    """A checkout-shaped repo root with one optional module and two dists."""
    root = tmp_path / "repo"
    module_dir = root / "modules" / "fakeprobe"
    module_dir.mkdir(parents=True)
    (module_dir / "module.yaml").write_text(FAKE_MANIFEST, encoding="utf-8")
    src = module_dir / "src" / "erp_fakeprobe"
    src.mkdir(parents=True)
    (src / "api.py").write_text("from fastapi import APIRouter\nrouter = APIRouter()\n")
    dists = root / "distributions"
    dists.mkdir(parents=True)
    (dists / "tiny.yaml").write_text(
        "apiVersion: justerp/v1\nkind: Distribution\nname: tiny\nmodules: []\n",
        encoding="utf-8",
    )
    (dists / "full.yaml").write_text(
        "apiVersion: justerp/v1\nkind: Distribution\nname: full\nmodules:\n"
        "  - name: fakeprobe\n    source: builtin\n",
        encoding="utf-8",
    )
    return root


def _full_build(tmp_path: Path) -> Path:
    """Generated files for a distribution containing only fakeprobe."""
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/fakeprobe ./modules/fakeprobe\n",
        encoding="utf-8",
    )
    index = build / "frontend-modules" / "index.ts"
    index.write_text(
        index.read_text(encoding="utf-8")
        + 'import FakeprobeModule from "@justerp/module-fakeprobe";\n',
        encoding="utf-8",
    )
    compose = build / "docker-compose.yml"
    compose.write_text("# Modules: fakeprobe.\n", encoding="utf-8")
    helm = build / "helm-values.yaml"
    helm.write_text("modules:\n- kind: builtin\n  name: fakeprobe\n", encoding="utf-8")
    (build / "backend-requirements.txt").write_text("./modules/fakeprobe\n", encoding="utf-8")
    return build


def test_generic_loop_catches_backend_package_in_minimal(tmp_path: Path) -> None:
    """The loop derives the module list from the repo, not hardcoded names."""
    root = _fake_repo(tmp_path)
    build = _clean_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8") + "RUN uv pip install erp_fakeprobe\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "tiny", root)
    assert any("fakeprobe" in failure for failure in failures)


def test_generic_loop_catches_stable_prefix_and_entity(tmp_path: Path) -> None:
    """Route prefixes and entity keys count as traces, from the manifest."""
    root = _fake_repo(tmp_path)
    build = _clean_build(tmp_path)
    compose = build / "docker-compose.yml"
    compose.write_text(
        compose.read_text(encoding="utf-8") + "# route /api/v1/fakeprobe/hooks\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "tiny", root)
    assert any("fakeprobe" in failure and "stable prefix" in failure for failure in failures)
    helm = build / "helm-values.yaml"
    helm.write_text(
        helm.read_text(encoding="utf-8") + "# entity fakeprobe.Widget\n", encoding="utf-8"
    )
    failures = check.check_build(build, "tiny", root)
    assert any("fakeprobe" in failure and "entity" in failure for failure in failures)


def test_generic_loop_catches_forbidden_module_in_standard(tmp_path: Path) -> None:
    """Non-minimal distributions reject unlisted repo modules in both directions."""
    root = _fake_repo(tmp_path)
    build = _full_build(tmp_path)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "COPY --from=builder /src/modules/other ./modules/other\n",
        encoding="utf-8",
    )
    (root / "modules" / "other").mkdir(parents=True)
    (root / "modules" / "other" / "module.yaml").write_text(
        "name: other\nversion: 0.1.0\n", encoding="utf-8"
    )
    failures = check.check_build(build, "full", root)
    assert any("other" in failure for failure in failures)


def test_shared_library_between_selected_and_unselected(tmp_path: Path) -> None:
    """A library shared with a selected module is not an unselected module's trace."""
    root = _fake_repo(tmp_path)
    shared = ("fakeprobe", ["sharedlib", "probelib"])
    unselected = ("other", ["sharedlib", "otherlib"])
    for name, deps in (shared, unselected):
        module_dir = root / "modules" / name
        module_dir.mkdir(parents=True, exist_ok=True)
        if name == "fakeprobe":
            (module_dir / "module.yaml").write_text(FAKE_MANIFEST, encoding="utf-8")
        else:
            (module_dir / "module.yaml").write_text(
                "name: other\nversion: 0.1.0\n", encoding="utf-8"
            )
        (module_dir / "pyproject.toml").write_text(
            '[project]\nname = "example-module-' + name + '"\nversion = "0.1.0"\n'
            "dependencies = [" + ", ".join(f'"{dep}>=1"' for dep in deps) + "]\n",
            encoding="utf-8",
        )
    build = _full_build(tmp_path)
    snapshot = root / "apps" / "api" / "openapi" / "modules" / "fakeprobe.json"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text("{}", encoding="utf-8")
    (build / "backend-thirdparty-requirements.txt").write_text(
        "probelib==1.0\n    --hash=sha256:aaa\nsharedlib==2.0\n    --hash=sha256:bbb\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "full", root)
    assert not [f for f in failures if "other" in f and "sharedlib" in f], failures
    assert failures == [], failures
    # The unselected module's *unique* library is still caught.
    (build / "backend-thirdparty-requirements.txt").write_text(
        "otherlib==3.0\n    --hash=sha256:ccc\n"
        "probelib==1.0\n    --hash=sha256:aaa\n"
        "sharedlib==2.0\n    --hash=sha256:bbb\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "full", root)
    assert any("other" in f and "otherlib" in f for f in failures), failures


def _full_repo_with_other(tmp_path: Path, other_manifest: str) -> Path:
    """Fake repo whose unselected module has ``other_manifest``."""
    root = _fake_repo(tmp_path)
    other = root / "modules" / "other"
    other.mkdir(parents=True, exist_ok=True)
    (other / "module.yaml").write_text(other_manifest, encoding="utf-8")
    return root


def _passing_full_build(tmp_path: Path, root: Path) -> Path:
    """The ``full`` build with the fakeprobe snapshot committed (passes as-is)."""
    build = _full_build(tmp_path)
    snapshot = root / "apps" / "api" / "openapi" / "modules" / "fakeprobe.json"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text("{}", encoding="utf-8")
    return build


def test_a_setting_of_an_unselected_module_is_caught(tmp_path: Path) -> None:
    """Issue #605; one that a selected module names as well is fine."""
    settings = "settings:\n  - name: SHARED_KEY\n"
    root = _full_repo_with_other(
        tmp_path, f"name: other\nversion: 0.1.0\n{settings}  - name: ONLY_KEY\n"
    )
    (root / "modules" / "fakeprobe" / "module.yaml").write_text(
        FAKE_MANIFEST.rstrip("\n") + "\n" + settings, encoding="utf-8"
    )
    build = _passing_full_build(tmp_path, root)
    compose = build / "docker-compose.yml"
    clean = compose.read_text(encoding="utf-8")
    compose.write_text(clean + "# SHARED_KEY\n", encoding="utf-8")
    assert check.check_build(build, "full", root) == []
    compose.write_text(clean + "# ONLY_KEY\n", encoding="utf-8")
    failures = check.check_build(build, "full", root)
    assert [f for f in failures if "other (setting 'ONLY_KEY')" in f], failures
    # The sign-in service, part of every distribution, reads it as well.
    config = root / "apps" / "auth" / "src" / "config.ts"
    config.parent.mkdir(parents=True)
    config.write_text("const key = env.ONLY_KEY;\n", encoding="utf-8")
    assert check.check_build(build, "full", root) == []


def test_shared_debian_package_between_selected_and_unselected(tmp_path: Path) -> None:
    """A system package shared with a selected module is not a leak trace."""
    root = _full_repo_with_other(
        tmp_path,
        "name: other\nversion: 0.1.0\nsystem_dependencies:\n  debian: [libshared1, libonly2]\n",
    )
    (root / "modules" / "fakeprobe" / "module.yaml").write_text(
        FAKE_MANIFEST.rstrip("\n") + "\nsystem_dependencies:\n  debian: [libshared1]\n",
        encoding="utf-8",
    )
    build = _passing_full_build(tmp_path, root)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "RUN apt-get install -y --no-install-recommends libshared1\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "full", root)
    assert not [f for f in failures if "libshared1" in f], failures
    # The unselected module's unique system package is still caught.
    backend.write_text(
        backend.read_text(encoding="utf-8")
        + "RUN apt-get install -y --no-install-recommends libonly2\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "full", root)
    assert any("other" in f and "libonly2" in f for f in failures), failures


def test_shared_backend_package_between_selected_and_unselected(tmp_path: Path) -> None:
    """A backend package shared with a selected module is not a leak trace."""
    shared_manifest = "name: other\nversion: 0.1.0\npython_package: erp_shared\n"
    root = _full_repo_with_other(tmp_path, shared_manifest)
    (root / "modules" / "fakeprobe" / "module.yaml").write_text(
        FAKE_MANIFEST.replace("python_package: erp_fakeprobe", "python_package: erp_shared"),
        encoding="utf-8",
    )
    build = _passing_full_build(tmp_path, root)
    backend = build / "Dockerfile.backend"
    backend.write_text(
        backend.read_text(encoding="utf-8") + "RUN python -c 'import erp_shared'\n",
        encoding="utf-8",
    )
    failures = check.check_build(build, "full", root)
    assert not [f for f in failures if "erp_shared" in f], failures
    # A backend package unique to the unselected module is still caught.
    (root / "modules" / "other" / "module.yaml").write_text(
        shared_manifest + "icon: Box\n", encoding="utf-8"
    )
    backend.write_text(
        backend.read_text(encoding="utf-8") + "RUN python -c 'import erp_other_only'\n",
        encoding="utf-8",
    )
    (root / "modules" / "other" / "module.yaml").write_text(
        "name: other\nversion: 0.1.0\npython_package: erp_other_only\n", encoding="utf-8"
    )
    failures = check.check_build(build, "full", root)
    assert any("other" in f and "erp_other_only" in f for f in failures), failures


def test_standard_presence_requires_full_module(tmp_path: Path) -> None:
    """A listed module must be fully present: COPY, UI, requirements, snapshot."""
    root = _fake_repo(tmp_path)
    build = _full_build(tmp_path)
    failures = check.check_build(build, "full", root)
    assert any("snapshot" in failure and "fakeprobe" in failure for failure in failures)
    # Committing the module snapshot completes the presence proof.
    snapshot = root / "apps" / "api" / "openapi" / "modules" / "fakeprobe.json"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text(
        '{"openapi": "3.1.0", "info": {"version": "0.1.0"}, "paths": {}}',
        encoding="utf-8",
    )
    assert check.check_build(build, "full", root) == []


def test_kernel_snapshot_scan_catches_module_path(tmp_path: Path) -> None:
    """The kernel snapshot must be module-free in every distribution."""
    import json

    root = _fake_repo(tmp_path)
    kernel = root / "apps" / "api" / "openapi" / "kernel.v1.json"
    kernel.parent.mkdir(parents=True)
    kernel.write_text(
        json.dumps(
            {
                "openapi": "3.1.0",
                "info": {"version": "1.0"},
                "paths": {"/api/v1/fakeprobe/things": {"get": {"tags": ["fakeprobe"]}}},
                "components": {"schemas": {}},
            }
        ),
        encoding="utf-8",
    )
    build = _clean_build(tmp_path)
    failures = check.check_build(build, "tiny", root)
    assert any("kernel snapshot" in failure and "fakeprobe" in failure for failure in failures)
