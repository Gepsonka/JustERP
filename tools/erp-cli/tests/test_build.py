"""Distribution build tests: manifest validation, fetching, locking (no database)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from erp_cli import build as build_module
from erp_cli.build import (
    BuildError,
    Distribution,
    FetchedModule,
    check_metadata,
    fetch_modules,
    load_distribution,
    load_lock,
    render_backend_dockerfile,
    render_backend_package_requirements,
    resolve_distribution,
    run_build,
)
from erp_cli.cli import app
from erp_cli.common import repo_root
from settings_in_code import read_by, read_by_modules
from typer.testing import CliRunner

REAL_DEPLOY_SCHEMA = repo_root() / "schemas" / "justerp.deploy.schema.json"
REAL_PATCH_SCHEMA = repo_root() / "schemas" / "patch.schema.json"


def current_platform() -> str:
    return build_module.platform_version()


def _entity(module: str, name: str) -> str:
    """An entity without fields."""
    table = f"{module}.{name.lower()}"
    return f"entity: {name}\nmodule: {module}\ntable: {table}\nlabel: {name}\nfields: []\n"


def write_module(
    base: Path,
    name: str,
    *,
    depends: tuple[str, ...] = (),
    platform: str | None = None,
    frontend_package: str | None = None,
    python_package: str | None = None,
    pyproject: bool = False,
    pyproject_dependencies: tuple[str, ...] | None = None,
    system_dependencies: tuple[str, ...] | None = None,
    available_when: list[dict[str, str]] | None = None,
    api_prefix: str | None = None,
    entities: dict[str, str] | None = None,
    views: dict[str, str] | None = None,
    patches: dict[str, str] | None = None,
) -> Path:
    """Create a minimal module directory; return its path."""
    module_dir = base / name
    lines = [f"name: {name}", "version: 0.1.0"]
    if depends:
        lines.append("depends:")
        lines.extend(f"  - {dep}" for dep in depends)
    if platform is not None:
        lines.append(f"platform: {platform!r}")
    if frontend_package is not None:
        lines.append(f"frontend_package: {frontend_package!r}")
    if python_package is not None:
        lines.append(f"python_package: {python_package!r}")
    if api_prefix is not None:
        lines.append(f"api_prefix: {api_prefix}")
    if system_dependencies is not None:
        lines.append("system_dependencies:")
        lines.append("  debian:")
        for package in system_dependencies:
            lines.append(f"    - {package}")
    if available_when is not None:
        lines.append("available_when:")
        for entry in available_when:
            # Single-key mappings like {python_import: weasyprint}.
            key, value = next(iter(entry.items()))
            lines.append(f"  - {key}: {value}")
    module_dir.mkdir(parents=True, exist_ok=True)
    (module_dir / "module.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if pyproject:
        deps_block = ""
        if pyproject_dependencies is not None:
            quoted = ", ".join(f'"{dep}"' for dep in pyproject_dependencies)
            deps_block = f"dependencies = [{quoted}]\n"
        (module_dir / "pyproject.toml").write_text(
            '[project]\nname = "example-module-' + name + '"\nversion = "0.1.0"\n' + deps_block,
            encoding="utf-8",
        )
    for kind, files in (
        ("entities", entities or {}),
        ("views", views or {}),
        ("patches", patches or {}),
    ):
        for filename, content in files.items():
            target = module_dir / "metadata" / kind / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    return module_dir


def write_manifest(path: Path, modules: list[dict[str, object]], **overrides: object) -> Path:
    """Write a distribution manifest; return its path."""
    data: dict[str, object] = {
        "apiVersion": "justerp/v1",
        "kind": "Distribution",
        "name": "demo",
        "version": "0.1.0",
        "platform": f"=={current_platform()}",
        "modules": modules,
        "image": {"registry": "local", "name": "demo"},
    }
    data.update(overrides)
    path.write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")
    return path


def builtin(path: str = "builtin") -> dict[str, object]:
    return {"name": "alpha", "source": path}


def test_load_valid_manifest(tmp_path: Path) -> None:
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "notes", "source": {"path": "modules/notes"}},
            {"name": "shop", "source": {"git": "https://example.com/shop.git", "ref": "v1.2.0"}},
            {
                "name": "pay",
                "source": {"package": "justerp-pay==0.3.0", "index": "https://example.com/simple"},
            },
        ],
        remote_modules=[{"url": "https://example.com/remote.yaml"}],
        defaults={"enabled_for_new_tenants": []},
        image={"registry": "example.com/erp", "name": "demo", "platforms": ["linux/amd64"]},
    )
    dist = load_distribution(manifest, schema_path=REAL_DEPLOY_SCHEMA)
    assert [s.name for s in dist.modules] == ["notes", "shop", "pay"]
    assert [s.kind for s in dist.modules] == ["path", "git", "package"]
    assert dist.remote_modules == ("https://example.com/remote.yaml",)
    assert dist.enabled_for_new_tenants == ()
    assert dist.registry == "example.com/erp"
    assert dist.platforms == ("linux/amd64",)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update({"apiVersion": "other/v9"}),
        lambda m: m.update({"kind": "Deployment"}),
        lambda m: m.update({"modules": [{"name": "a", "source": {}}]}),
        lambda m: m.update(
            {"modules": [{"name": "a", "source": {"path": "x", "git": "y", "ref": "z"}}]}
        ),
        lambda m: m.update({"modules": [{"name": "a", "source": {"git": "https://x/y.git"}}]}),
        lambda m: m.update({"modules": [{"name": "a", "source": {"package": ""}}]}),
        lambda m: m.update(
            {"modules": [{"name": "a", "source": "builtin"}, {"name": "a", "source": "builtin"}]}
        ),
        lambda m: m.update({"defaults": {"enabled_for_new_tenants": ["ghost"]}}),
        lambda m: m.update({"image": {"name": "demo"}}),
        lambda m: m.update({"platform": "not a range !!!"}),
        lambda m: m.update({"remote_modules": [{"href": "https://x"}]}),
    ],
)
def test_load_manifest_rejects(tmp_path: Path, mutate: Callable[[dict[str, object]], None]) -> None:
    manifest = tmp_path / "justerp.deploy.yaml"
    write_manifest(manifest, [builtin()])
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    mutate(data)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(BuildError):
        load_distribution(manifest, schema_path=REAL_DEPLOY_SCHEMA)


def test_schema_layer_catches_what_structural_checks_ignore(tmp_path: Path) -> None:
    manifest = tmp_path / "justerp.deploy.yaml"
    write_manifest(
        manifest, [{"name": "oops bad name!", "source": "builtin"}], extra_key="surprise"
    )
    # Structural validation tolerates both; the JSON schema rejects them.
    load_distribution(manifest)
    with pytest.raises(BuildError, match=r"[Aa]dditional properties|fails schema"):
        load_distribution(manifest, schema_path=REAL_DEPLOY_SCHEMA)


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    write_module(repo / "modules", "alpha")
    write_module(repo / "modules", "beta", depends=("alpha >=0.1",))
    (repo / "schemas").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_DEPLOY_SCHEMA, repo / "schemas" / "justerp.deploy.schema.json")
    shutil.copy2(REAL_PATCH_SCHEMA, repo / "schemas" / "patch.schema.json")
    return repo


def test_fetch_builtin_and_path(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_module(
        tmp_path / "custom",
        "gamma",
        depends=("beta >=0.1",),
        entities={"thing.yaml": _entity("gamma", "Thing")},
    )
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "alpha", "source": "builtin"},
            {"name": "beta", "source": "builtin"},
            {"name": "gamma", "source": {"path": "custom/gamma"}},
        ],
    )
    dist = load_distribution(manifest)
    fetched = fetch_modules(
        dist,
        manifest_dir=tmp_path,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        lock=None,
        frozen=False,
    )
    assert set(fetched) == {"alpha", "beta", "gamma"}
    assert fetched["alpha"].kind == "builtin"
    assert fetched["gamma"].pin["path"] == "custom/gamma"
    assert resolve_distribution(fetched) == ["alpha", "beta", "gamma"]
    check_metadata(fetched)


def test_empty_repo_root_uses_default_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty --repo-root falls back to the CLI default, not the manifest directory."""
    repo = make_repo(tmp_path)
    monkeypatch.setattr(build_module, "default_repo_root", lambda: repo)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": "builtin"}],
    )
    out = tmp_path / "build"
    run_build(
        manifest=manifest,
        out=out,
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=Path(),
        cache_dir=tmp_path / "cache",
    )
    assert (out / "Dockerfile.backend").is_file()


def test_fetch_missing_module_yaml(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml", [{"name": "ghost", "source": "builtin"}]
    )
    with pytest.raises(BuildError, match=r"no module\.yaml"):
        fetch_modules(
            load_distribution(manifest),
            manifest_dir=tmp_path,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            lock=None,
            frozen=False,
        )


def test_fetch_name_mismatch(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_module(tmp_path, "other")
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml", [{"name": "gamma", "source": {"path": "other"}}]
    )
    with pytest.raises(BuildError, match="declares name 'other'"):
        fetch_modules(
            load_distribution(manifest),
            manifest_dir=tmp_path,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            lock=None,
            frozen=False,
        )


def test_platform_exclusion(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(tmp_path / "justerp.deploy.yaml", [builtin()], platform=">=99.0")
    with pytest.raises(BuildError, match="excludes platform version"):
        fetch_modules(
            load_distribution(manifest),
            manifest_dir=tmp_path,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            lock=None,
            frozen=False,
        )
    write_module(repo / "modules", "picky", platform=">=99.0")
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "picky", "source": "builtin"}],
    )
    with pytest.raises(BuildError, match=r"picky.*excludes platform version"):
        fetch_modules(
            load_distribution(manifest),
            manifest_dir=tmp_path,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            lock=None,
            frozen=False,
        )


def test_resolve_errors(tmp_path: Path) -> None:
    base = tmp_path / "mods"
    write_module(base, "lonely", depends=("ghost >=0.1",))
    fetched = {
        "lonely": build_module.FetchedModule(
            name="lonely",
            version="0.1.0",
            kind="path",
            source_dir=base / "lonely",
            pin={},
            frontend_package=None,
            has_backend=False,
        )
    }
    with pytest.raises(BuildError, match="missing module"):
        resolve_distribution(fetched)
    write_module(base, "old", depends=("lonely ==9.9.9",))
    fetched["old"] = build_module.FetchedModule(
        name="old",
        version="0.1.0",
        kind="path",
        source_dir=base / "old",
        pin={},
        frontend_package=None,
        has_backend=False,
    )
    with pytest.raises(BuildError, match="cannot resolve module dependencies"):
        resolve_distribution(fetched)
    cyclic = tmp_path / "cyclic"
    write_module(cyclic, "aaa", depends=("bbb >=0.1",))
    write_module(cyclic, "bbb", depends=("aaa >=0.1",))
    loop = {
        name: build_module.FetchedModule(
            name=name,
            version="0.1.0",
            kind="path",
            source_dir=cyclic / name,
            pin={},
            frontend_package=None,
            has_backend=False,
        )
        for name in ("aaa", "bbb")
    }
    with pytest.raises(BuildError, match=r"[Cc]ycle"):
        resolve_distribution(loop)


def test_check_metadata_bad_patch_targets(tmp_path: Path) -> None:
    base = tmp_path / "mods"
    write_module(
        base,
        "notes",
        entities={"note.yaml": _entity("notes", "Note")},
        patches={"extra.yaml": "target: notes.Missing\nmodify_fields: [{name: a}]\n"},
    )
    fetched = {
        "notes": build_module.FetchedModule(
            name="notes",
            version="0.1.0",
            kind="path",
            source_dir=base / "notes",
            pin={},
            frontend_package=None,
            has_backend=False,
        )
    }
    with pytest.raises(BuildError, match=r"unknown entity 'notes\.Missing'"):
        check_metadata(fetched)
    (base / "notes" / "metadata" / "patches" / "extra.yaml").write_text(
        "target: notes.Note\nmodify_fields:\n  - name: title\n    required: true\n",
        encoding="utf-8",
    )
    check_metadata(fetched)
    (base / "notes" / "metadata" / "patches" / "extra.yaml").write_text(
        "target: notes.Note\nadd_fields:\n  - name: mood\n    type: text\n", encoding="utf-8"
    )
    with pytest.raises(BuildError, match=r"extra\.yaml: 'notes\.Note' is the module's own entity"):
        check_metadata(fetched)
    (base / "notes" / "metadata" / "patches" / "extra.yaml").write_text(
        "target: notes.Note.card\noperations: []\n", encoding="utf-8"
    )
    with pytest.raises(BuildError, match=r"unknown view 'notes\.Note\.card'"):
        check_metadata(fetched)


def test_example_distribution(tmp_path: Path) -> None:
    """The shipped example builds offline against the real builtin modules."""
    manifest = repo_root() / "examples" / "notes-distribution" / "justerp.deploy.yaml"
    out = tmp_path / "build"
    written = run_build(
        manifest=manifest,
        out=out,
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo_root(),
        cache_dir=tmp_path / "cache",
    )
    compose = yaml.safe_load(written["compose"].read_text(encoding="utf-8"))
    assert set(compose["services"]) == {"api", "worker", "auth", "web", "migrate", "db", "rustfs"}
    index = written["frontend_index"].read_text(encoding="utf-8")
    assert 'from "@justerp/module-notes"' in index
    lock = load_lock(tmp_path / "justerp.lock")
    assert lock is not None
    assert set(lock["modules"]) == {"crm", "notes"}


def run_demo_build(tmp_path: Path, *, extra_args: list[str] | None = None) -> dict[str, Path]:
    repo = make_repo(tmp_path)
    gamma_dir = write_module(
        tmp_path / "custom",
        "gamma",
        depends=("beta >=0.1",),
        frontend_package="@example/module-gamma",
        entities={"thing.yaml": _entity("gamma", "Thing")},
        views={
            "thing.list.yaml": "view: Thing.list\nentity: gamma.Thing\ntype: list\n"
            "layout: [{ table: { id: tbl_things } }]\n"
        },
        patches={
            "tweak.yaml": "target: gamma.Thing\nmodify_fields:\n  - name: mood\n    label: M\n"
        },
    )
    frontend_src = gamma_dir / "frontend" / "src"
    frontend_src.mkdir(parents=True, exist_ok=True)
    (gamma_dir / "frontend" / "package.json").write_text(
        json.dumps({"name": "@example/module-gamma", "version": "0.1.0", "private": True}),
        encoding="utf-8",
    )
    (frontend_src / "index.ts").write_text("export default {} as const;\n", encoding="utf-8")
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "alpha", "source": "builtin"},
            {"name": "beta", "source": "builtin"},
            {"name": "gamma", "source": {"path": "custom/gamma"}},
        ],
        defaults={"enabled_for_new_tenants": ["gamma"]},
    )
    return run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=None,
        frozen="--frozen" in (extra_args or []),
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )


def test_build_is_deterministic(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path_factory.mktemp("second")
    written_first = run_demo_build(first)
    written_second = run_demo_build(second)
    # Same inputs in different directories: identical generated bytes.
    for key in ("backend_dockerfile", "web_dockerfile", "entrypoint", "frontend_index", "compose"):
        assert written_first[key].read_bytes() == written_second[key].read_bytes()
    lock_first = json.loads((first / "justerp.lock").read_text(encoding="utf-8"))
    lock_second = json.loads((second / "justerp.lock").read_text(encoding="utf-8"))
    assert lock_first == lock_second
    # Rebuilding in place is stable too (lockfile keeps its pins).
    run_demo_build(first)
    for key in ("backend_dockerfile", "web_dockerfile", "compose", "helm_values"):
        assert (
            written_first[key].read_bytes()
            == (first / "build" / written_first[key].name).read_bytes()
        )


def test_the_web_app_finds_every_name_it_imports_from_the_module_list(tmp_path: Path) -> None:
    """The generated list replaces the committed one, or `tsc` ends the web image's build."""
    exported = re.compile(r"^export const (\w+: .+?) = ", re.MULTILINE)
    committed = Path(__file__).parents[3] / "apps/web/src/modules/index.ts"
    index = run_demo_build(tmp_path)["frontend_index"].read_text(encoding="utf-8")
    assert exported.findall(index) == exported.findall(committed.read_text(encoding="utf-8"))
    versions = dict(re.findall(r'^  "(\w+)": "([^"]*)",$', index, re.MULTILINE))
    manifests = [*tmp_path.rglob("modules/*/module.yaml"), *tmp_path.rglob("custom/*/module.yaml")]
    declared = {
        manifest["name"]: str(manifest["version"])
        for manifest in (yaml.safe_load(path.read_text(encoding="utf-8")) for path in manifests)
    }
    assert versions["gamma"] == declared["gamma"]
    assert versions.items() <= declared.items()


def test_build_outputs_content(tmp_path: Path) -> None:
    run_demo_build(tmp_path)
    out = tmp_path / "build"
    compose = yaml.safe_load((out / "docker-compose.yml").read_text(encoding="utf-8"))
    assert set(compose["services"]) == {"api", "worker", "auth", "web", "migrate", "db", "rustfs"}
    assert compose["services"]["api"]["environment"]["ERP_ROLE"] == "api"
    # The demo out dir is outside its repo: compose is deploy-only, no build.
    assert "build" not in compose["services"]["api"]
    backend = (out / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "uv sync" in backend
    assert "ERP_ROLE" not in backend
    entrypoint = (out / "entrypoint.sh").read_text(encoding="utf-8")
    assert "ERP_ROLE" in entrypoint
    assert "uvicorn" in entrypoint
    if sys.platform != "win32":  # Windows has no POSIX exec bit
        assert os.stat(out / "entrypoint.sh").st_mode & stat.S_IXUSR
    index = (out / "frontend-modules" / "index.ts").read_text(encoding="utf-8")
    assert 'from "@example/module-gamma"' in index
    web = (out / "Dockerfile.web").read_text(encoding="utf-8")
    assert "--frozen-lockfile" in web
    assert "pnpm --filter @justerp/web add @example/module-gamma@workspace:* --lockfile-only" in web
    helm = yaml.safe_load((out / "helm-values.yaml").read_text(encoding="utf-8"))
    assert [m["name"] for m in helm["modules"]] == ["alpha", "beta", "gamma"]
    assert helm["enabledForNewTenants"] == ["gamma"]
    lock = load_lock(tmp_path / "justerp.lock")
    assert lock is not None
    assert set(lock["modules"]) == {"alpha", "beta", "gamma"}
    staged = sorted((out / "staging" / "modules" / "gamma").rglob("*"))
    assert any(p.name == "module.yaml" for p in staged)


def test_builtin_backend_installed_when_listed(tmp_path: Path) -> None:
    """A listed builtin with a ``pyproject.toml`` is pip-installed into the image."""
    repo = make_repo(tmp_path)
    write_module(repo / "modules", "gamma", python_package="erp_gamma", pyproject=True)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "alpha", "source": "builtin"},
            {"name": "gamma", "source": "builtin"},
        ],
    )
    written = run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )
    backend = (tmp_path / "build" / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "backend-requirements.txt" in backend
    # Module backends install into the build venv with --no-deps (local paths
    # carry no hash; their dependencies are pinned in the third-party file).
    assert "uv pip install --python /app/.venv/bin/python --no-deps" in backend
    requirements = written["backend_requirements"].read_text(encoding="utf-8")
    assert "./modules/gamma\n" in requirements
    assert "alpha" not in requirements


def test_builtin_backend_missing_when_not_listed(tmp_path: Path) -> None:
    """An unlisted builtin backend leaves no install behind."""
    repo = make_repo(tmp_path)
    write_module(repo / "modules", "gamma", python_package="erp_gamma", pyproject=True)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": "builtin"}],
    )
    run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )
    backend = (tmp_path / "build" / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "backend-requirements" not in backend
    assert "uv pip install --python" not in backend
    assert not (tmp_path / "build" / "backend-requirements.txt").exists()


def test_extra_frontends(tmp_path: Path) -> None:
    """Non-builtin frontends resolve to installable specs; dangling ones fail."""

    def fetched(
        name: str,
        kind: str,
        source_dir: Path,
        frontend_package: str | None = None,
    ) -> FetchedModule:
        return FetchedModule(
            name=name,
            version="0.1.0",
            kind=kind,
            source_dir=source_dir,
            pin={},
            frontend_package=frontend_package,
            has_backend=False,
        )

    local = tmp_path / "local"
    (local / "frontend").mkdir(parents=True)
    (local / "frontend" / "package.json").write_text(
        json.dumps({"name": "@example/local"}), encoding="utf-8"
    )
    bare = tmp_path / "bare"
    bare.mkdir()
    dangling = tmp_path / "dangling"
    dangling.mkdir()
    broken = tmp_path / "broken"
    (broken / "frontend").mkdir(parents=True)
    modules = {
        "core": fetched("core", "builtin", tmp_path, "@example/core"),
        "local": fetched("local", "path", local, "@example/local"),
        "bare": fetched("bare", "path", bare),
        "pay": fetched("pay", "package", tmp_path, "@example/pay"),
        "plain": fetched("plain", "package", tmp_path),
    }
    assert build_module._extra_frontends(["core", "local", "bare", "pay", "plain"], modules) == [
        "@example/local@workspace:*",
        "@example/pay@0.1.0",
    ]
    with pytest.raises(BuildError, match=r"no frontend/package.json"):
        build_module._extra_frontends(["broken"], {"broken": fetched("broken", "git", broken)})
    with pytest.raises(BuildError, match=r"ships no frontend/ directory"):
        build_module._extra_frontends(
            ["dangling"],
            {"dangling": fetched("dangling", "path", dangling, "@example/dangling")},
        )


def _known_env_vars() -> set[str]:
    """What the services read: `.env.example` plus every setting found in the code.

    `ERP_ROLE`/`PORT` are consumed by the image entrypoint, not Python.
    """
    env_example = (repo_root() / ".env.example").read_text(encoding="utf-8")
    known = {
        line.split("=", 1)[0]
        for line in env_example.splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    known.update(read_by_modules(), {"ERP_ROLE", "PORT"})
    for package in ("erp_core", "erp_api", "erp_worker"):
        known.update(read_by(package))
    return known


def test_generated_compose_uses_known_variables(tmp_path: Path) -> None:
    """Every generated service variable must be read by the backend.

    Catches drift like `JWT_SECRET`, which no settings class reads (the
    api needs `DATABASE_URL` + `JWT_*`).
    """
    run_demo_build(tmp_path)
    compose = yaml.safe_load(
        (tmp_path / "build" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    known = _known_env_vars()
    assert "DATABASE_URL" in known and "JWT_JWKS_URL" in known
    for service in ("api", "worker", "migrate", "auth"):
        variables = set(compose["services"][service]["environment"])
        assert variables <= known, f"{service} uses unknown variables: {sorted(variables - known)}"


def test_compose_runs_on_its_own_plain_postgres() -> None:
    """Issue #328: a bundled postgres:17, migrated before anything else starts."""
    text = build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    services = yaml.safe_load(text)["services"]
    assert services["db"]["image"] == "postgres:17"
    assert "pg_isready" in " ".join(services["db"]["healthcheck"]["test"])
    assert "ports" not in services["db"]
    assert services["migrate"]["depends_on"] == {"db": {"condition": "service_healthy"}}
    for name in ("api", "worker", "auth"):
        assert services[name]["depends_on"]["migrate"] == {
            "condition": "service_completed_successfully"
        }
    for name, variable in (
        ("api", "DATABASE_URL"),
        ("worker", "DATABASE_URL"),
        ("migrate", "DATABASE_URL"),
        # The platform API paths (catalog, runtime installs, frontend
        # bundles) need the owner URL inside the network too (#328 review).
        ("api", "DATABASE_URL"),
        ("worker", "DATABASE_URL"),
    ):
        assert "@db:5432/justerp}" in services[name]["environment"][variable]
    # The sign-in service alone uses its own database next to it (#362).
    assert "@db:5432/justerp_identity}" in services["auth"]["environment"]["AUTH_DATABASE_URL"]
    # Token claims come from the API's internal listener, never the public port,
    # and no service publishes that listener (#362).
    assert services["auth"]["environment"]["ENGINE_INTERNAL_URL"].endswith("http://api:8003}")
    assert services["api"]["environment"]["ENGINE_INTERNAL_PORT"] == "8003"
    published = [port for service in services.values() for port in service.get("ports", [])]
    assert published
    assert not [port for port in published if "8003" in str(port)]
    for name in ("api", "worker"):
        assert "AUTH_INTERNAL_URL" in services[name]["environment"]
    assert "54322" not in text


def test_compose_keeps_files_in_a_storage_of_its_own() -> None:
    """Issue #608: nothing led to the storage, and it had the password everyone knows."""
    rendered = yaml.safe_load(
        build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    )
    services = rendered["services"]
    storage = services["rustfs"]
    assert storage["volumes"] == ["rustfs-data:/data"]
    assert "rustfs-data" in rendered["volumes"]
    for name in ("S3_ACCESS_KEY", "S3_SECRET_KEY"):
        required = f"${{{name}:?set {name}}}"
        assert storage["environment"][name.replace("S3", "RUSTFS")] == required
        for service in ("api", "worker"):
            assert services[service]["environment"][name] == required
    for service in ("api", "worker"):
        environment = services[service]["environment"]
        assert environment["S3_ENDPOINT_URL"] == "${S3_ENDPOINT_URL:-http://rustfs:9000}"
        # A browser can't look up `rustfs`: links name the published port.
        assert environment["S3_PUBLIC_URL"].endswith("http://127.0.0.1:${RUSTFS_PORT:-9000}}}")
    assert storage["ports"] == ["${RUSTFS_PORT:-9000}:9000"]
    # It may upload from the web app's address, which is the sidecar's AUTH_WEB_URL.
    origins = storage["environment"]["RUSTFS_CORS_ALLOWED_ORIGINS"]
    assert origins == services["auth"]["environment"]["AUTH_WEB_URL"]


def test_compose_repeats_a_lost_name_lookup_quickly() -> None:
    """Issue #510: the resolver's usual 5 seconds are as long as the services' patience."""
    services = yaml.safe_load(
        build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    )["services"]
    for name in ("api", "auth", "worker", "migrate"):
        assert services[name]["dns_opt"] == ["timeout:1", "attempts:5"], name
    # Alpine's resolver takes the timeout for the whole lookup, not for one attempt.
    assert "FROM nginx:alpine AS runtime" in Path(build_module.__file__).read_text()
    assert services["web"]["dns_opt"] == ["timeout:5", "attempts:5"]


def test_the_web_proxy_looks_names_up_while_serving(tmp_path: Path) -> None:
    """Issue #521: nginx keeps the address of a name written into proxy_pass for good.

    It also does not start where the name is unknown, as in a cluster, whose
    services are called differently.
    """
    run_demo_build(tmp_path)
    generated = (tmp_path / "build" / "Dockerfile.web").read_text(encoding="utf-8")
    setup = generated[generated.index("ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1") :]
    # Only /run is written to at the start, so a read-only file system works too,
    # and an nginx that does not know the configuration fails the build.
    assert "NGINX_ENVSUBST_OUTPUT_DIR=/run\n" in setup
    assert "echo 'include /run/justerp.conf;' > /etc/nginx/conf.d/default.conf" in setup
    assert "&& nginx -t &&" in setup
    # `nginx -t` opens every port, and a build by rootless podman may not open port 80.
    replaced = re.findall(r"sed -i 's\|(listen .*?;)\|listen unix:/run/test\.sock;\|'", setup)
    conf = (repo_root() / "apps/web/nginx.conf").read_text(encoding="utf-8")
    assert replaced == re.findall(r"^\s*(listen .*;)", conf, re.MULTILINE)
    # What the Helm job starts in a cluster is set up the same way.
    stub = (repo_root() / "deploy/helm/justerp/ci/Dockerfile.web-stub").read_text(encoding="utf-8")
    assert setup.replace("apps/web/nginx.conf", "nginx.conf").removesuffix("EXPOSE 80\n") in stub

    assert re.findall(r"^\s*proxy_pass (\S+);", conf, re.MULTILINE) == ["http://api", "http://auth"]
    upstreams = dict(re.findall(r"^upstream (\w+) \{(.*?)^\}", conf, re.MULTILINE | re.DOTALL))
    for name, address in (("api", "api:8000"), ("auth", "auth:8001")):
        assert "resolver ${NGINX_LOCAL_RESOLVERS} valid=5s" in upstreams[name]
        assert f"zone {name} " in upstreams[name]
        assert re.findall(r"server (.*);", upstreams[name]) == [f"{address} resolve"]


def test_migrate_role_applies_platform_then_module_migrations(tmp_path: Path) -> None:
    run_demo_build(tmp_path)
    out = tmp_path / "build"
    entrypoint = (out / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'migrate) erp db migrate && exec erp modules upgrade --all "$@" ;;' in entrypoint
    backend = (out / "Dockerfile.backend").read_text(encoding="utf-8")
    runtime = backend.split(" AS runtime", 1)[1]
    assert "COPY db/migrations ./db/migrations" in runtime
    assert "COPY schemas ./schemas" in runtime
    assert "ENV JUSTERP_REPO_ROOT=/app" in runtime


def test_compose_lets_the_worker_drain_before_the_kill() -> None:
    """Issue #396: the stop timeout covers the worker's shutdown grace period."""
    services = yaml.safe_load(
        build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    )["services"]
    dev = yaml.safe_load((repo_root() / "docker-compose.yml").read_text(encoding="utf-8"))
    assert services["worker"]["stop_grace_period"] == "${WORKER_STOP_GRACE_PERIOD:-30s}"
    assert dev["services"]["worker"]["stop_grace_period"] == "${WORKER_STOP_GRACE_PERIOD:-30s}"


def test_compose_checks_and_restarts_the_worker() -> None:
    """Issue #487: a worker that ends itself comes back; one without a database shows."""
    services = yaml.safe_load(
        build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    )["services"]
    dev = yaml.safe_load((repo_root() / "docker-compose.yml").read_text(encoding="utf-8"))
    for worker in (services["worker"], dev["services"]["worker"]):
        port = worker["environment"]["WORKER_HEALTH_PORT"]
        kind, command = worker["healthcheck"]["test"]
        assert kind == "CMD-SHELL"
        python, option, program = shlex.split(command)
        assert (python, option) == ("python", "-c")
        assert f"http://127.0.0.1:{port}/ready" in program
        compile(program, "healthcheck", "exec")
        assert worker["restart"] == "on-failure"
        assert "ports" not in worker


def test_no_generated_health_check_is_a_list_that_podman_would_split() -> None:
    """Podman 4 splits the arguments of a list at their spaces."""
    text = build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    for name, service in yaml.safe_load(text)["services"].items():
        kind, *arguments = service.get("healthcheck", {}).get("test", ["NONE"])
        assert kind != "CMD" or not any(" " in argument for argument in arguments), name


def test_compose_passes_the_limits_of_heavy_work_on() -> None:
    """Issue #522: what an operator sets in ``.env`` reaches the containers."""
    services = yaml.safe_load(
        build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    )["services"]
    for name in ("api", "worker"):
        assert services[name]["environment"]["CHILD_PROCESSES"] == "${CHILD_PROCESSES:-2}"


def _compose_with_settings(modules_dir: Path, settings: str) -> str:
    module = write_module(modules_dir, "crm")
    manifest = module / "module.yaml"
    manifest.write_text(f"{manifest.read_text('utf-8')}settings:\n{settings}", encoding="utf-8")
    fetched = {"crm": _fetched_stub("crm", module)}
    return build_module.render_compose(_demo_distribution(), ["crm"], fetched, "build", "..")


def test_compose_passes_the_settings_of_a_module_on(tmp_path: Path) -> None:
    """To all three backend containers, with what the operator has to know at the top."""
    text = _compose_with_settings(
        tmp_path, "  - name: CRM_LIMIT\n  - name: CRM_KEY\n    description: signs\n      letters\n"
    )
    services = yaml.safe_load(text)["services"]
    for name in ("api", "worker", "migrate"):
        environment = services[name]["environment"]
        assert {"CRM_KEY", "CRM_LIMIT"} <= set(environment)
        # Without a value, Compose leaves out what nobody set, and the module's default counts.
        assert environment["CRM_KEY"] is None and environment["CRM_LIMIT"] is None
    assert "CRM_KEY" not in services["auth"]["environment"]
    head = text.partition("\nname: ")[0]
    assert "# CRM_KEY: signs letters" in head
    assert "CRM_LIMIT" not in head


@pytest.mark.parametrize("name", ["DATABASE_URL", "S3_BUCKET", "RATE_LIMIT_ENABLED"])
def test_a_module_cannot_take_a_setting_of_the_platform(tmp_path: Path, name: str) -> None:
    with pytest.raises(BuildError, match=name):
        _compose_with_settings(tmp_path, f"  - name: {name}\n")


def test_compose_module_store_is_fixed_and_shared() -> None:
    """Both backend containers mount the same store at the image's fixed path."""
    rendered = yaml.safe_load(
        build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    )
    services = rendered["services"]
    for name in ("api", "worker"):
        assert services[name]["environment"]["JUSTERP_MODULE_STORE"] == "/data/module-store"
        assert "module-store:/data/module-store" in services[name]["volumes"]
    assert "module-store" in rendered["volumes"]
    # The path is fixed: no ${...} interpolation that could point the
    # containers at different, non-persistent directories.
    text = build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    assert "JUSTERP_MODULE_STORE: ${" not in text


def test_render_compose_build_sections() -> None:
    """In-repo out dirs get `build:` so `compose up --build` works."""
    dist = build_module.Distribution(
        name="demo",
        version="0.1.0",
        platform=">=0.1,<0.2",
        modules=(),
        remote_modules=(),
        enabled_for_new_tenants=(),
        registry="local",
        image_name="demo",
        platforms=("linux/amd64",),
    )
    rendered = yaml.safe_load(build_module.render_compose(dist, [], {}, "build", ".."))
    assert rendered["services"]["api"]["build"] == {
        "context": "..",
        "dockerfile": "build/Dockerfile.backend",
    }
    assert rendered["services"]["web"]["build"]["dockerfile"] == "build/Dockerfile.web"
    assert "build" not in rendered["services"]["worker"]
    outside = yaml.safe_load(build_module.render_compose(dist, [], {}, "build", None))
    assert "build" not in outside["services"]["api"]


def test_frozen_build(tmp_path: Path) -> None:
    run_demo_build(tmp_path)
    manifest = tmp_path / "justerp.deploy.yaml"
    repo = tmp_path / "repo"
    # Frozen with a fresh lock passes without fetching.
    run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=None,
        frozen=True,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# touched\n", encoding="utf-8")
    with pytest.raises(BuildError, match=r"stale.*manifest changed"):
        run_build(
            manifest=manifest,
            out=tmp_path / "build",
            lock_path=None,
            frozen=True,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
        )


def test_frozen_without_lock(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(tmp_path / "justerp.deploy.yaml", [builtin()])
    with pytest.raises(BuildError, match="--frozen needs"):
        run_build(
            manifest=manifest,
            out=tmp_path / "build",
            lock_path=None,
            frozen=True,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
        )


def test_push_invokes_buildx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_docker_build(
        *,
        context: Path,
        dockerfile: Path,
        tag: str,
        platforms: tuple[str, ...],
        push: bool,
    ) -> None:
        calls.append({"tag": tag, "platforms": platforms, "push": push})

    monkeypatch.setattr(build_module, "_docker_build", fake_docker_build)
    run_demo_build(tmp_path)
    repo = tmp_path / "repo"
    run_build(
        manifest=tmp_path / "justerp.deploy.yaml",
        out=tmp_path / "build",
        lock_path=None,
        frozen=False,
        push=True,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )
    assert [c["tag"] for c in calls] == ["local/demo-backend:0.1.0", "local/demo-web:0.1.0"]
    assert all(c["push"] is True for c in calls)


def test_cli_build_wiring(
    runner: CliRunner, tmp_path: Path, clean: Callable[[str | None], str]
) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(tmp_path / "justerp.deploy.yaml", [builtin()])
    result = runner.invoke(
        app,
        [
            "build",
            "--manifest",
            str(manifest),
            "--out",
            str(tmp_path / "build"),
            "--repo-root",
            str(repo),
            "--cache-dir",
            str(tmp_path / "cache"),
        ],
    )
    assert result.exit_code == 0, clean(result.output)
    assert "wrote" in clean(result.output)
    bad = tmp_path / "bad.deploy.yaml"
    bad.write_text("kind: Distribution\n", encoding="utf-8")
    result = runner.invoke(app, ["build", "--manifest", str(bad)])
    assert result.exit_code == 1
    assert "error:" in clean(result.output)


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable not on PATH")
def test_git_source_end_to_end(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    origin = tmp_path / "origin"
    origin.mkdir(parents=True, exist_ok=True)
    (origin / "module.yaml").write_text("name: shop\nversion: 0.1.0\n", encoding="utf-8")
    for args in (["init", "-b", "main"], ["add", "-A"]):
        build_module._run(["git", *args], cwd=origin)
    build_module._run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "init"],
        cwd=origin,
    )
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "alpha", "source": "builtin"},
            {"name": "shop", "source": {"git": str(origin), "ref": "main"}},
        ],
    )
    dist = load_distribution(manifest)
    fetched = fetch_modules(
        dist,
        manifest_dir=tmp_path,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        lock=None,
        frozen=False,
    )
    commit = fetched["shop"].pin["commit"]
    assert len(commit) == 40
    lock_path = tmp_path / "justerp.lock"
    order = resolve_distribution(fetched)
    lock = build_module.write_lock(
        lock_path, manifest_path=manifest, dist=dist, order=order, fetched=fetched
    )
    # Frozen rebuild reuses the locked commit from the cache without cloning.
    cached = fetch_modules(
        dist,
        manifest_dir=tmp_path,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        lock=lock,
        frozen=True,
    )
    assert cached["shop"].pin["commit"] == commit


def test_package_source_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "pay", "source": {"package": "not a spec !!!"}}],
    )
    with pytest.raises(BuildError, match="invalid package specifier"):
        fetch_modules(
            load_distribution(manifest),
            manifest_dir=tmp_path,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            lock=None,
            frozen=False,
        )

    def fake_download(cmd: list[str], *, cwd: Path | None = None) -> str:
        dest = Path(cmd[cmd.index("--dest") + 1])
        archive = dest / "pay-0.3.0.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("README.md", "no manifest here")
        return ""

    monkeypatch.setattr(build_module, "_run", fake_download)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "pay", "source": {"package": "pay==0.3.0"}}],
    )
    with pytest.raises(BuildError, match=r"does not ship module\.yaml"):
        fetch_modules(
            load_distribution(manifest),
            manifest_dir=tmp_path,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            lock=None,
            frozen=False,
        )


def test_package_source_download_and_lock_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)

    def fake_download(cmd: list[str], *, cwd: Path | None = None) -> str:
        dest = Path(cmd[cmd.index("--dest") + 1])
        archive = dest / "pay-0.3.0.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("pay-0.3.0/module.yaml", "name: pay\nversion: 0.3.0\n")
        return ""

    monkeypatch.setattr(build_module, "_run", fake_download)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "pay", "source": {"package": "pay==0.3.0"}}],
    )
    dist = load_distribution(manifest)
    fetched = fetch_modules(
        dist,
        manifest_dir=tmp_path,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        lock=None,
        frozen=False,
    )
    assert len(fetched["pay"].pin["sha256"]) == 64
    lock_path = tmp_path / "justerp.lock"
    lock = build_module.write_lock(
        lock_path,
        manifest_path=manifest,
        dist=dist,
        order=["pay"],
        fetched=fetched,
    )

    # A locked build never touches the network: the fake raises if called.
    def no_network(cmd: list[str], *, cwd: Path | None = None) -> str:
        raise AssertionError(f"network use in locked build: {cmd}")

    monkeypatch.setattr(build_module, "_run", no_network)
    relocked = fetch_modules(
        dist,
        manifest_dir=tmp_path,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        lock=lock,
        frozen=True,
    )
    assert relocked["pay"].pin["sha256"] == fetched["pay"].pin["sha256"]


def make_selection_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo-sel"
    write_module(repo / "modules", "alpha")
    write_module(repo / "modules", "beta", depends=("alpha >=0.1",))
    (repo / "schemas").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_DEPLOY_SCHEMA, repo / "schemas" / "justerp.deploy.schema.json")
    shutil.copy2(REAL_PATCH_SCHEMA, repo / "schemas" / "patch.schema.json")
    return repo


def fetch_selection(
    tmp_path: Path, repo: Path, names: tuple[str, ...] = ("alpha", "beta")
) -> tuple[Distribution, dict[str, FetchedModule]]:
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": name, "source": "builtin"} for name in names],
    )
    dist = load_distribution(manifest)
    fetched = fetch_modules(
        dist,
        manifest_dir=tmp_path,
        repo_root=repo,
        cache_dir=tmp_path / "cache-sel",
        lock=None,
        frozen=False,
    )
    return dist, fetched


def test_parse_module_csv() -> None:
    assert build_module.parse_module_csv("") == []
    assert build_module.parse_module_csv("crm ,, notes") == ["crm", "notes"]


def test_selection_kernel_never_listed(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    dist, fetched = fetch_selection(tmp_path, repo)
    filtered, order, filtered_fetched = build_module.apply_module_selection(
        dist, fetched, modules=["alpha"], without=None
    )
    assert set(filtered_fetched) == {"alpha"}
    assert order == ["alpha"]
    assert set(filtered.modules and [s.name for s in filtered.modules]) == {"alpha"}


def test_selection_unknown_module_fails(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    dist, fetched = fetch_selection(tmp_path, repo)
    with pytest.raises(BuildError, match="unknown module"):
        build_module.apply_module_selection(dist, fetched, modules=["nope"], without=None)


def test_selection_naming_core_is_rejected(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    dist, fetched = fetch_selection(tmp_path, repo)
    with pytest.raises(BuildError, match="core is the kernel"):
        build_module.apply_module_selection(dist, fetched, modules=None, without=["core"])
    with pytest.raises(BuildError, match="core is the kernel"):
        build_module.apply_module_selection(dist, fetched, modules=["core"], without=None)


def test_selection_excluding_needed_dep_fails_with_chain(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    dist, fetched = fetch_selection(tmp_path, repo)
    with pytest.raises(BuildError, match="cannot exclude"):
        build_module.apply_module_selection(dist, fetched, modules=["beta"], without=["alpha"])


def test_selection_auto_includes_deps_and_filters_files(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": name, "source": "builtin"} for name in ("alpha", "beta")],
    )
    written = run_build(
        manifest=manifest,
        out=tmp_path / "build-sel",
        lock_path=tmp_path / "justerp-sel.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache-sel-build",
        modules=["beta"],
        without=None,
    )
    backend = (written["backend_dockerfile"]).read_text(encoding="utf-8")
    web = (written["web_dockerfile"]).read_text(encoding="utf-8")
    builder, _, runtime = backend.partition("AS runtime")
    assert "COPY modules ./modules" in builder
    assert "COPY modules ./modules" not in runtime
    web_builder, _, web_runtime = web.partition("AS runtime")
    assert "COPY modules ./modules" in web_builder
    assert "COPY modules ./modules" not in web_runtime
    for name in ("alpha", "beta"):
        assert f"COPY --from=builder /src/modules/{name} ./modules/{name}" in runtime
    assert "modules/core" not in runtime
    index = (written["frontend_index"]).read_text(encoding="utf-8")
    assert "crm" not in index
    compose = (written["compose"]).read_text(encoding="utf-8")
    assert "beta" in compose


def test_selection_without_filters_generated_files(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": name, "source": "builtin"} for name in ("alpha", "beta")],
    )
    written = run_build(
        manifest=manifest,
        out=tmp_path / "build-without",
        lock_path=tmp_path / "justerp-without.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache-without-build",
        modules=None,
        without=["beta"],
    )
    backend = (written["backend_dockerfile"]).read_text(encoding="utf-8")
    _, _, runtime = backend.partition("AS runtime")
    assert "modules/beta" not in runtime
    assert "modules/core" not in runtime
    assert "COPY --from=builder /src/modules/alpha ./modules/alpha" in runtime


def test_build_cli_modules_wiring(tmp_path: Path) -> None:
    repo = make_selection_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": name, "source": "builtin"} for name in ("alpha",)],
    )
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "build",
            "--manifest",
            str(manifest),
            "--out",
            str(tmp_path / "build-cli"),
            "--repo-root",
            str(repo),
            "--cache-dir",
            str(tmp_path / "cache-cli"),
            "--modules",
            "alpha",
        ],
    )
    assert result.exit_code == 0, result.output
    backend = (tmp_path / "build-cli" / "Dockerfile.backend").read_text(encoding="utf-8")
    assert "modules/core" not in backend
    assert "COPY --from=builder /src/modules/alpha ./modules/alpha" in backend
    bad = runner.invoke(
        app,
        [
            "build",
            "--manifest",
            str(manifest),
            "--out",
            str(tmp_path / "build-cli-bad"),
            "--repo-root",
            str(repo),
            "--cache-dir",
            str(tmp_path / "cache-cli-bad"),
            "--modules",
            "nope",
        ],
    )
    assert bad.exit_code != 0
    assert "unknown module" in bad.output


def test_minimal_example_build_has_no_other_module(tmp_path: Path) -> None:
    """Issue #218 minimal proof: examples/minimal builds without any module trace."""
    manifest = repo_root() / "examples" / "minimal" / "justerp.deploy.yaml"
    assert manifest.is_file()
    written = run_build(
        manifest=manifest,
        out=tmp_path / "minimal-build",
        lock_path=tmp_path / "minimal.lock",
        frozen=False,
        push=False,
        repo_root=repo_root(),
        cache_dir=tmp_path / "cache-minimal",
    )
    backend = written["backend_dockerfile"].read_text(encoding="utf-8")
    web = written["web_dockerfile"].read_text(encoding="utf-8")
    index = written["frontend_index"].read_text(encoding="utf-8")
    compose = written["compose"].read_text(encoding="utf-8")
    builder, _, runtime = backend.partition("AS runtime")
    assert "COPY modules ./modules" in builder
    assert "COPY modules ./modules" not in runtime
    assert "modules/core" not in runtime
    for text in (backend, web, index, compose):
        assert "crm" not in text.lower()
    assert "CoreModule" not in index
    assert "NotesModule" not in index
    # Minimal allows the empty set: no modules comment or "(none)".
    requirements = written.get("backend_requirements")
    if requirements is not None:
        assert "crm" not in requirements.read_text(encoding="utf-8").lower()


def test_minimal_adding_crm_back_changes_build(tmp_path: Path) -> None:
    """Adding crm to a minimal manifest changes the generated files accordingly."""
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "crm", "source": "builtin"},
        ],
    )
    written = run_build(
        manifest=manifest,
        out=tmp_path / "with-crm-build",
        lock_path=tmp_path / "with-crm.lock",
        frozen=False,
        push=False,
        repo_root=repo_root(),
        cache_dir=tmp_path / "cache-with-crm",
    )
    backend = written["backend_dockerfile"].read_text(encoding="utf-8")
    assert "COPY --from=builder /src/modules/crm ./modules/crm" in backend
    assert "CrmModule" in written["frontend_index"].read_text(encoding="utf-8")


def _feature_repo(tmp_path: Path) -> Path:
    """Repo with a scratch provider (courier) and a user (shop), never CRM."""
    repo = tmp_path / "featrepo"
    courier = repo / "modules" / "courier"
    courier.mkdir(parents=True)
    (courier / "module.yaml").write_text(
        "name: courier\nversion: 0.1.0\nprovides:\n  features: [post.send]\n",
        encoding="utf-8",
    )
    shop = repo / "modules" / "shop"
    shop.mkdir(parents=True)
    (shop / "module.yaml").write_text(
        "name: shop\nversion: 0.1.0\n"
        "uses:\n  - feature: post.send\n    fallback: skip\n    reason: Order confirmations\n",
        encoding="utf-8",
    )
    (repo / "schemas").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REAL_DEPLOY_SCHEMA, repo / "schemas" / "justerp.deploy.schema.json")
    shutil.copy2(REAL_PATCH_SCHEMA, repo / "schemas" / "patch.schema.json")
    return repo


def test_build_reports_unmet_features_without_failing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _feature_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "courier", "source": "builtin"},
            {"name": "shop", "source": "builtin"},
        ],
    )
    run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        without=["courier"],
    )

    output = capsys.readouterr().out
    assert "post.send" in output
    assert "courier" in output
    assert "shop" in output


def test_build_strict_features_fails_on_unmet_uses(tmp_path: Path) -> None:
    repo = _feature_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "courier", "source": "builtin"},
            {"name": "shop", "source": "builtin"},
        ],
    )
    with pytest.raises(BuildError, match=r"strict-features.*shop needs post\.send"):
        run_build(
            manifest=manifest,
            out=tmp_path / "build",
            lock_path=tmp_path / "justerp.lock",
            frozen=False,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            without=["courier"],
            strict_features=True,
        )


def test_build_met_features_report_all_met(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _feature_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "courier", "source": "builtin"},
            {"name": "shop", "source": "builtin"},
        ],
    )
    run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )

    assert "every 'uses' entry has a provider" in capsys.readouterr().out


def test_build_duplicate_feature_providers_fail(tmp_path: Path) -> None:
    repo = _feature_repo(tmp_path)
    pigeon = repo / "modules" / "pigeon"
    pigeon.mkdir(parents=True)
    (pigeon / "module.yaml").write_text(
        "name: pigeon\nversion: 0.1.0\nprovides:\n  features: [post.send]\n",
        encoding="utf-8",
    )
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "courier", "source": "builtin"},
            {"name": "pigeon", "source": "builtin"},
        ],
    )
    with pytest.raises(BuildError, match="provided twice"):
        run_build(
            manifest=manifest,
            out=tmp_path / "build",
            lock_path=tmp_path / "justerp.lock",
            frozen=False,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
        )


def test_modules_check_reports_and_strict(
    tmp_path: Path, clean: Callable[[str | None], str]
) -> None:
    from typer.testing import CliRunner

    repo = _feature_repo(tmp_path)
    shutil.copytree(repo_root() / "schemas", repo / "schemas", dirs_exist_ok=True)
    runner = CliRunner()

    full = runner.invoke(app, ["modules", "check", "--repo-root", str(repo)])
    assert full.exit_code == 0, full.output
    assert "every 'uses' entry has a provider" in full.output

    shop_only = runner.invoke(
        app, ["modules", "check", "--repo-root", str(repo), "--modules", "shop"]
    )
    assert shop_only.exit_code == 0, shop_only.output
    assert "post.send" in shop_only.output
    assert "courier" in shop_only.output

    strict = runner.invoke(
        app,
        ["modules", "check", "--repo-root", str(repo), "--modules", "shop", "--strict-features"],
    )
    assert strict.exit_code == 1, strict.output
    assert "post.send" in strict.output

    unknown = runner.invoke(
        app, ["modules", "check", "--repo-root", str(repo), "--modules", "ghost"]
    )
    assert unknown.exit_code != 0

    # A link to a module the shop does not declare is an error (issue #365).
    write_module(
        repo / "modules",
        "stray",
        entities={"note.yaml": _LINKED_NOTE.replace("notes", "stray")},
    )
    linked = runner.invoke(app, ["modules", "check", "--repo-root", str(repo)])
    assert linked.exit_code == 2
    assert "stray.Note.customer" in clean(linked.output)


_LINKED_NOTE = """\
entity: Note
module: notes
table: notes.note
label: Note
fields:
  - { name: customer, type: link, target: clients.Client }
"""


@pytest.mark.parametrize(("depends", "allowed"), [((), False), (("clients",), True)])
def test_links_to_undeclared_modules_fail_the_build(
    tmp_path: Path, depends: tuple[str, ...], allowed: bool
) -> None:
    """A link's target module must be in ``depends`` or behind ``uses`` (issue #365)."""
    base = tmp_path / "modules"
    write_module(
        base,
        "clients",
        entities={"client.yaml": _entity("clients", "Client")},
    )
    write_module(base, "notes", depends=depends, entities={"note.yaml": _LINKED_NOTE})
    fetched = _fetched(base, "clients", "notes")
    if allowed:
        check_metadata(fetched)
        return
    with pytest.raises(BuildError, match=r"notes\.Note\.customer: links to 'clients\.Client'"):
        check_metadata(fetched)


def test_a_patch_link_follows_the_rule_of_the_patching_module(
    runner: CliRunner, tmp_path: Path
) -> None:
    """The build and ``modules check`` hold it to the patching module's dependencies."""
    repo = tmp_path / "repo"
    shutil.copytree(repo_root() / "schemas", repo / "schemas")
    base = repo / "modules"
    client = _entity("clients", "Client")
    patch = "target: clients.Client\nadd_fields:\n  - { name: ref, type: link, target: %s }\n"
    write_module(base, "clients", entities={"client.yaml": client})
    for target, allowed in (("clients.Client", True), ("elsewhere.Thing", False)):
        shutil.rmtree(base / "notes", ignore_errors=True)
        write_module(base, "notes", depends=("clients",), patches={"p.yaml": patch % target})
        fetched = _fetched(base, "clients", "notes")
        result = runner.invoke(
            app, ["modules", "check", "--repo-root", str(repo), "--modules", "notes"]
        )
        if allowed:
            check_metadata(fetched)
            assert result.exit_code == 0, result.output
            continue
        with pytest.raises(BuildError, match=r"p\.yaml: clients\.Client\.ref: links to 'elsewhere"):
            check_metadata(fetched)
        assert result.exit_code == 2


def test_two_modules_that_patch_in_the_same_column_fail_the_build(
    runner: CliRunner, tmp_path: Path, clean: Callable[[str | None], str]
) -> None:
    """The migration of the second would find the column there."""
    repo = tmp_path / "repo"
    shutil.copytree(repo_root() / "schemas", repo / "schemas")
    base = repo / "modules"
    client = _entity("clients", "Client")
    patch = "target: clients.Client\nadd_fields:\n  - { name: points, type: int }\n"
    write_module(base, "clients", entities={"client.yaml": client})
    for name in ("la", "lb"):
        write_module(base, name, depends=("clients",), patches={"p.yaml": patch})
    message = "modules 'la' and 'lb' both add the column clients.client.points"
    with pytest.raises(BuildError, match=message):
        check_metadata(_fetched(base, "clients", "la", "lb"))
    check = ["modules", "check", "--repo-root", str(repo)]
    result = runner.invoke(app, check)
    assert result.exit_code == 2
    assert message in clean(result.output)
    # One of them alone is fine.
    check_metadata(_fetched(base, "clients", "la"))
    assert runner.invoke(app, [*check, "--modules", "clients,la"]).exit_code == 0


def test_links_of_a_table_without_an_entity_fail_the_build(tmp_path: Path) -> None:
    """``metadata/tables`` follow the same rule as entities (issue #365)."""
    shutil.copytree(repo_root() / "schemas", tmp_path / "schemas")
    base = tmp_path / "modules"
    write_module(
        base,
        "clients",
        entities={"client.yaml": _entity("clients", "Client")},
    )
    write_module(base, "notes")
    table = base / "notes" / "metadata" / "tables" / "log.yaml"
    table.parent.mkdir(parents=True)
    link = "  - { name: ref, type: link, target: clients.Client }\n"
    table.write_text("table: notes.log\ndescription: A log\ncolumns:\n" + link)
    fetched = _fetched(base, "clients", "notes")
    with pytest.raises(BuildError, match=r"notes\.log\.ref: links to 'clients\.Client'"):
        check_metadata(fetched)
    table.write_text("table: notes.log\n")
    with pytest.raises(
        BuildError, match=r"notes/metadata/tables/log\.yaml: description: is missing"
    ):
        check_metadata(fetched)


def _fetched(modules_dir: Path, *names: str) -> dict[str, FetchedModule]:
    """Fetched-module stubs for collision checks (manifests come from disk)."""
    return {
        name: FetchedModule(
            name=name,
            version="0.1.0",
            kind="builtin",
            source_dir=modules_dir / name,
            pin={},
            frontend_package=None,
            has_backend=False,
        )
        for name in names
    }


def test_api_prefix_collision_fails_build(tmp_path: Path) -> None:
    """Two modules claiming one stable prefix fail the build naming both (issue #221)."""
    from erp_cli.build import check_api_prefix_collisions

    modules_dir = tmp_path / "modules"
    write_module(modules_dir, "alpha", api_prefix="/api/v1/things")
    write_module(modules_dir, "beta", api_prefix="/api/v1/things")
    with pytest.raises(BuildError, match=r"alpha.*beta|beta.*alpha"):
        check_api_prefix_collisions(["alpha", "beta"], _fetched(modules_dir, "alpha", "beta"))


def test_api_prefix_kernel_shadow_fails_build(tmp_path: Path) -> None:
    """A prefix shadowing a kernel route fails the build (issue #221)."""
    from erp_cli.build import check_api_prefix_collisions

    modules_dir = tmp_path / "modules"
    write_module(modules_dir, "alpha", api_prefix="/api/v1/me")
    with pytest.raises(BuildError, match="kernel route"):
        check_api_prefix_collisions(["alpha"], _fetched(modules_dir, "alpha"))


def test_excluding_colliding_module_unbreaks_build(tmp_path: Path) -> None:
    """Collision validation covers the selected set: exclusion un-breaks the build."""
    from erp_cli.build import check_api_prefix_collisions

    modules_dir = tmp_path / "modules"
    write_module(modules_dir, "alpha", api_prefix="/api/v1/things")
    write_module(modules_dir, "beta", api_prefix="/api/v1/things/hooks")
    check_api_prefix_collisions(["alpha"], _fetched(modules_dir, "alpha", "beta"))


def _write_uv_lock(
    repo: Path, packages: dict[str, tuple[str, list[str]] | tuple[str, list[str], list[str]]]
) -> None:
    """Minimal ``uv.lock`` for dependency tests.

    ``{name: (version, [hashes])}`` or ``{name: (version, [hashes], [deps])}``
    where ``deps`` are locked dependency names (``extra`` edges are not
    needed for the unit closure walks).
    """
    lines = ["version = 1"]
    for name in sorted(packages):
        entry = packages[name]
        version: str = entry[0]
        hashes: list[str] = entry[1]
        deps: list[str] = list(entry[2]) if len(entry) > 2 else []
        lines.append("")
        lines.append("[[package]]")
        lines.append(f'name = "{name}"')
        lines.append(f'version = "{version}"')
        lines.append('source = { registry = "https://pypi.org/simple" }')
        if deps:
            lines.append("dependencies = [")
            for dep in sorted(deps):
                lines.append(f'    {{ name = "{dep}" }},')
            lines.append("]")
        for digest in hashes:
            lines.append(f'sdist = {{ url = "https://example/{name}.tar.gz", hash = "{digest}" }}')
            break
        if hashes:
            lines.append("wheels = [")
            for digest in hashes:
                lines.append(f'    {{ url = "https://example/{name}.whl", hash = "{digest}" }},')
            lines.append("]")
    (repo / "uv.lock").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_workspace_pyproject(repo: Path) -> None:
    """Minimal workspace root so module deps resolve as third-party."""
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "test-root"\nversion = "0.1.0"\n'
        '[tool.uv.workspace]\nmembers = ["modules/*"]\n',
        encoding="utf-8",
    )


def _fetched_stub(name: str, source_dir: Path, *, kind: str = "builtin") -> FetchedModule:
    return FetchedModule(
        name=name,
        version="0.1.0",
        kind=kind,
        source_dir=source_dir,
        pin={} if kind == "builtin" else {"spec": name, "version": "0.1.0"},
        frontend_package=None,
        has_backend=True,
    )


def _demo_distribution() -> Distribution:
    return Distribution(
        name="demo",
        version="0.1.0",
        platform="==0.1.0",
        modules=(),
        remote_modules=(),
        enabled_for_new_tenants=(),
        registry="local",
        image_name="demo",
        platforms=("linux/amd64",),
        extends=None,
    )


def _parse_requirements_txt(text: str) -> list[tuple[str, str, list[str]]]:
    r"""Parse generated requirements back into ``(name, version, [hashes])``.

    Joins ``\\`` continuations first, so a missing trailing backslash (or a
    hash line without one) fails here instead of in a Docker build.
    """
    logical: list[str] = []
    current = ""
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\n")
        if line.endswith("\\"):
            current += line[:-1]
            continue
        current += line
        logical.append(current)
        current = ""
    assert not current, f"dangling continuation at end of file: {current!r}"
    parsed: list[tuple[str, str, list[str]]] = []
    for entry in logical:
        requirement, _, hash_blob = entry.partition(" --hash=")
        requirement = requirement.strip()
        name, sep, version = requirement.partition("==")
        assert sep == "==" and name and version, f"unpinned requirement: {entry!r}"
        assert "--" not in name, f"malformed requirement: {entry!r}"
        hashes = [chunk.strip() for chunk in hash_blob.split(" --hash=")] if hash_blob else []
        hashes = [digest for digest in hashes if digest]
        assert hashes, f"pin {name}=={version} carries no hash"
        parsed.append((name, version, hashes))
    return parsed


def test_thirdparty_closure_only_selected(tmp_path: Path) -> None:
    """Only selected modules' full locked closures ship, pinned with hashes."""
    from erp_cli.build import (
        collect_module_python_requirements,
        render_backend_dockerfile,
        render_backend_thirdparty_requirements,
    )

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(
        repo,
        {
            "jinja2": ("3.1.6", ["sha256:aaa", "sha256:bbb"], ["markupsafe"]),
            "markupsafe": ("2.1.5", ["sha256:mmm"]),
            "weasyprint": ("70.0", ["sha256:ccc"]),
        },
    )
    write_module(
        repo / "modules",
        "printing",
        python_package="erp_printing",
        pyproject=True,
        pyproject_dependencies=("jinja2>=3.1", "weasyprint>=62"),
    )
    write_module(repo / "modules", "crm", python_package="erp_crm", pyproject=True)
    fetched = {
        "printing": _fetched_stub("printing", repo / "modules" / "printing"),
        "crm": _fetched_stub("crm", repo / "modules" / "crm"),
    }
    per, pinned = collect_module_python_requirements(["printing"], fetched, repo)
    # Full closure: direct deps plus the transitive markupsafe.
    assert per == {"printing": {"jinja2": "3.1.6", "markupsafe": "2.1.5", "weasyprint": "70.0"}}
    assert set(pinned) == {"jinja2", "markupsafe", "weasyprint"}
    thirdparty = render_backend_thirdparty_requirements(["printing"], fetched, repo)
    assert thirdparty is not None
    parsed = _parse_requirements_txt(thirdparty)
    assert [(name, version) for name, version, _ in parsed] == [
        ("jinja2", "3.1.6"),
        ("markupsafe", "2.1.5"),
        ("weasyprint", "70.0"),
    ]
    # An unselected module's deps never appear: kernel-only has neither.
    assert render_backend_thirdparty_requirements([], fetched, repo) is None
    assert render_backend_thirdparty_requirements(["crm"], fetched, repo) is None
    docker = render_backend_dockerfile(
        _demo_distribution(), ["printing"], fetched, "build", "build/staging", repo
    )
    assert "backend-thirdparty-requirements.txt" in docker
    assert "uv pip install --python /app/.venv/bin/python --require-hashes -r" in docker
    # The runtime stage ships uv and prepares the shared module store.
    assert "COPY --from=uv /uv /bin/" in docker
    assert "ENV JUSTERP_MODULE_STORE=/data/module-store" in docker
    assert "mkdir -p /data/module-store && chown app:app /data/module-store" in docker
    assert "USER app" in docker
    # The runtime stage ships uv so Platform API install jobs can
    # ``uv pip install --target`` into the shared module store.
    assert "COPY --from=uv /uv /bin/" in docker
    kernel_docker = render_backend_dockerfile(
        _demo_distribution(), [], fetched, "build", "build/staging", repo
    )
    assert "backend-thirdparty-requirements" not in kernel_docker
    assert "jinja2" not in kernel_docker
    assert "weasyprint" not in kernel_docker.lower()


def test_thirdparty_direct_extras_join_closure(tmp_path: Path) -> None:
    """A module requiring ``libx[feat]`` pulls the extra-gated deps."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    # The [package.optional-dependencies] table attaches to the preceding
    # [[package]] (libx), recording its `feat` extra.
    (repo / "uv.lock").write_text(
        "version = 1\n"
        "\n"
        "[[package]]\n"
        'name = "libx"\n'
        'version = "2.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        'sdist = { url = "https://example/libx.tar.gz", hash = "sha256:xxx" }\n'
        "\n"
        "[package.optional-dependencies]\n"
        'feat = [{ name = "liby" }]\n'
        "\n"
        "[[package]]\n"
        'name = "liby"\n'
        'version = "3.1"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        'sdist = { url = "https://example/liby.tar.gz", hash = "sha256:yyy" }\n',
        encoding="utf-8",
    )
    write_module(
        repo / "modules",
        "shop",
        python_package="erp_shop",
        pyproject=True,
        pyproject_dependencies=("libx[feat]>=2",),
    )
    fetched = {"shop": _fetched_stub("shop", repo / "modules" / "shop")}
    per, pinned = collect_module_python_requirements(["shop"], fetched, repo)
    assert per == {"shop": {"libx": "2.0", "liby": "3.1"}}
    assert set(pinned) == {"libx", "liby"}


def test_thirdparty_unrecorded_extra_fails(tmp_path: Path) -> None:
    """A direct extra the lock does not record fails naming module and extra."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(repo, {"libx": ("2.0", ["sha256:xxx"])})
    write_module(
        repo / "modules",
        "shop",
        python_package="erp_shop",
        pyproject=True,
        pyproject_dependencies=("libx[nope]>=2",),
    )
    fetched = {"shop": _fetched_stub("shop", repo / "modules" / "shop")}
    with pytest.raises(ValueError, match=r"shop.*no recorded extra 'nope'"):
        collect_module_python_requirements(["shop"], fetched, repo)


def test_thirdparty_file_is_host_independent(tmp_path: Path) -> None:
    """The generated file is identical on any generating host (markers per target).

    Markers are evaluated against the image targets (linux amd64 + arm64,
    CPython 3.12), never the host: a macOS checkout and a Linux CI runner
    produce the same requirements file.
    """
    from erp_cli import build_deps
    from erp_cli.build_deps import render_backend_thirdparty_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    (repo / "uv.lock").write_text(
        """version = 1

[[package]]
name = "libx"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://example/libx.tar.gz", hash = "sha256:xxx" }
dependencies = [
    { name = "linux-lib", marker = "sys_platform == 'linux'" },
    { name = "arm-lib", marker = "platform_machine == 'aarch64'" },
    { name = "mac-lib", marker = "sys_platform == 'darwin'" },
]

[[package]]
name = "linux-lib"
version = "2.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://example/linux-lib.tar.gz", hash = "sha256:lll" }

[[package]]
name = "arm-lib"
version = "3.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://example/arm-lib.tar.gz", hash = "sha256:aaa" }

[[package]]
name = "mac-lib"
version = "4.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://example/mac-lib.tar.gz", hash = "sha256:mmm" }
""",
        encoding="utf-8",
    )
    write_module(
        repo / "modules",
        "shop",
        python_package="erp_shop",
        pyproject=True,
        pyproject_dependencies=("libx>=1",),
    )
    fetched = {"shop": _fetched_stub("shop", repo / "modules" / "shop")}
    first = render_backend_thirdparty_requirements(["shop"], fetched, repo)
    assert first is not None
    # Every image target architecture is covered, nothing host-specific.
    assert "linux-lib==2.0" in first
    assert "arm-lib==3.0" in first
    assert "mac-lib" not in first
    # Simulate a macOS generating host: the output must not change.
    import platform as _platform
    import sys as _sys

    original = (_platform.system, _platform.machine, _sys.platform)
    _platform.system = lambda: "Darwin"
    _platform.machine = lambda: "arm64"
    _sys.platform = "darwin"
    try:
        second = render_backend_thirdparty_requirements(["shop"], fetched, repo)
    finally:
        _platform.system, _platform.machine, _sys.platform = original
    assert second == first
    # The image targets are explicit and cover both built architectures.
    machines = {env["platform_machine"] for env in build_deps.IMAGE_MARKER_ENVS}
    assert machines == {"x86_64", "aarch64"}


def test_thirdparty_missing_lock_entry_fails_the_build(tmp_path: Path) -> None:
    """A dependency absent from ``uv.lock`` fails naming module and requirement."""
    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(repo, {"jinja2": ("3.1.6", ["sha256:aaa"])})
    write_module(
        repo / "modules",
        "printing",
        python_package="erp_printing",
        pyproject=True,
        pyproject_dependencies=("jinja2>=3.1", "not-in-the-lock>=1"),
    )
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml", [{"name": "printing", "source": "builtin"}]
    )
    with pytest.raises(BuildError, match=r"printing.*not-in-the-lock.*uv lock"):
        run_build(
            manifest=manifest,
            out=tmp_path / "build",
            lock_path=tmp_path / "justerp.lock",
            frozen=False,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
        )


def test_thirdparty_specifier_conflict_fails(tmp_path: Path) -> None:
    """A locked version outside the required specifier fails the build."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(repo, {"jinja2": ("3.1.6", ["sha256:aaa"])})
    write_module(
        repo / "modules",
        "printing",
        python_package="erp_printing",
        pyproject=True,
        pyproject_dependencies=("jinja2>=99",),
    )
    fetched = {"printing": _fetched_stub("printing", repo / "modules" / "printing")}
    with pytest.raises(ValueError, match=r"locked version '3.1.6' for 'jinja2'"):
        collect_module_python_requirements(["printing"], fetched, repo)


def test_thirdparty_unparsable_and_url_requirements_fail(tmp_path: Path) -> None:
    """Unparsable lines and URL/VCS/path references are refused loudly."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(repo, {"jinja2": ("3.1.6", ["sha256:aaa"])})
    write_module(
        repo / "modules",
        "badreq",
        python_package="erp_badreq",
        pyproject=True,
        pyproject_dependencies=("!!!not-a-requirement",),
    )
    fetched = {"badreq": _fetched_stub("badreq", repo / "modules" / "badreq")}
    with pytest.raises(ValueError, match=r"badreq.*unparsable"):
        collect_module_python_requirements(["badreq"], fetched, repo)
    write_module(
        repo / "modules",
        "urlreq",
        python_package="erp_urlreq",
        pyproject=True,
        pyproject_dependencies=("pwn @ https://example.com/pwn.tar.gz",),
    )
    fetched_url = {"urlreq": _fetched_stub("urlreq", repo / "modules" / "urlreq")}
    with pytest.raises(ValueError, match=r"urlreq.*not a plain index"):
        collect_module_python_requirements(["urlreq"], fetched_url, repo)


def test_package_artifact_metadata_pins_closure(tmp_path: Path) -> None:
    """Package-kind modules pin their artifact metadata deps against the lock."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(
        repo,
        {
            "jinja2": ("3.1.6", ["sha256:aaa"], ["markupsafe"]),
            "markupsafe": ("2.1.5", ["sha256:mmm"]),
        },
    )
    artifact_dir = repo / "pkg"
    artifact_dir.mkdir()
    (artifact_dir / "module.yaml").write_text("name: pay\nversion: 0.3.0\n", encoding="utf-8")
    dist_info = artifact_dir / "pay-0.3.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: pay\nVersion: 0.3.0\nRequires-Dist: jinja2>=3.1\n",
        encoding="utf-8",
    )
    fetched = {
        "pay": FetchedModule(
            name="pay",
            version="0.3.0",
            kind="package",
            source_dir=artifact_dir,
            pin={"spec": "pay==0.3.0", "version": "0.3.0"},
            frontend_package=None,
            has_backend=True,
        )
    }
    per, pinned = collect_module_python_requirements(["pay"], fetched, repo)
    assert per == {"pay": {"jinja2": "3.1.6", "markupsafe": "2.1.5"}}
    assert set(pinned) == {"jinja2", "markupsafe"}
    package_reqs = render_backend_package_requirements(["pay"], fetched, "build/staging")
    assert package_reqs == "pay==0.3.0\n"  # no artifact hash on the pin: plain spec line
    pinned_artifact = dict(fetched["pay"].pin, artifact="pay-0.3.0.zip", sha256="ab" * 32)
    fetched_pkg = {
        "pay": FetchedModule(
            name="pay",
            version="0.3.0",
            kind="package",
            source_dir=artifact_dir,
            pin=pinned_artifact,
            frontend_package=None,
            has_backend=True,
        )
    }
    hashed = render_backend_package_requirements(["pay"], fetched_pkg, "build/staging")
    assert hashed is not None
    assert "--hash=sha256:" in hashed
    docker = render_backend_dockerfile(
        _demo_distribution(), ["pay"], fetched_pkg, "build", "build/staging", repo
    )
    assert "backend-package-requirements.txt" in docker
    assert "--no-deps --require-hashes -r" in docker


def test_package_artifact_unknown_metadata_dep_fails(tmp_path: Path) -> None:
    """A package artifact depending on an unlocked library fails naming it."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(repo, {"jinja2": ("3.1.6", ["sha256:aaa"])})
    artifact_dir = repo / "pkg"
    artifact_dir.mkdir()
    (artifact_dir / "module.yaml").write_text("name: pay\nversion: 0.3.0\n", encoding="utf-8")
    dist_info = artifact_dir / "pay-0.3.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: pay\nVersion: 0.3.0\nRequires-Dist: mystery-lib>=2\n",
        encoding="utf-8",
    )
    fetched = {
        "pay": FetchedModule(
            name="pay",
            version="0.3.0",
            kind="package",
            source_dir=artifact_dir,
            pin={"spec": "pay==0.3.0", "version": "0.3.0"},
            frontend_package=None,
            has_backend=True,
        )
    }
    with pytest.raises(ValueError, match=r"pay.*mystery-lib"):
        collect_module_python_requirements(["pay"], fetched, repo)


def test_thirdparty_real_lock_closure_and_dry_run() -> None:
    """The real ``uv.lock`` closure parses, pins everything, and dry-run installs.

    Guards the exact round-1 failure: continuations after every hash line,
    at least one hash per pin, every locked dependency of a pinned package
    also pinned, and ``uv pip install --dry-run --require-hashes`` succeeds
    on the generated file.
    """
    import shutil
    import subprocess
    import sys
    import tomllib

    from erp_cli.build import FetchedModule, render_backend_thirdparty_requirements
    from erp_cli.common import repo_root

    root = repo_root()
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    from erp_cli.build_deps import IMAGE_MARKER_ENVS
    from packaging.markers import Marker

    def applies(marker: object) -> bool:
        """Whether a lock edge applies to any image target (same rule as the build)."""
        if not isinstance(marker, str) or not marker:
            return True
        parsed_marker = Marker(marker)
        return any(bool(parsed_marker.evaluate(environment=dict(env))) for env in IMAGE_MARKER_ENVS)

    locked_deps: dict[str, list[str]] = {}
    for entry in lock["package"]:
        if not isinstance(entry, dict) or "registry" not in entry.get("source", {}):
            continue
        names = [
            str(dep["name"]).lower().replace("_", "-").replace(".", "-")
            for dep in entry.get("dependencies", [])
            if isinstance(dep, dict)
            and isinstance(dep.get("name"), str)
            and applies(dep.get("marker"))
        ]
        optional = entry.get("optional-dependencies", {})
        if isinstance(optional, dict):
            for extra_deps in optional.values():
                if isinstance(extra_deps, list):
                    names.extend(
                        str(dep["name"]).lower().replace("_", "-").replace(".", "-")
                        for dep in extra_deps
                        if isinstance(dep, dict)
                        and isinstance(dep.get("name"), str)
                        and applies(dep.get("marker"))
                    )
        locked_deps[str(entry["name"]).lower().replace("_", "-").replace(".", "-")] = names

    def fetched(name: str) -> FetchedModule:
        return FetchedModule(
            name=name,
            version="0.1.0",
            kind="builtin",
            source_dir=root / "modules" / name,
            pin={"version": "0.1.0"},
            frontend_package=None,
            has_backend=True,
        )

    order = ["printing", "reporting", "import_export", "config_as_code"]
    fetched_map = {name: fetched(name) for name in order}
    text = render_backend_thirdparty_requirements(order, fetched_map, root)
    assert text is not None
    parsed = _parse_requirements_txt(text)
    assert {name for name, _, _ in parsed} >= {
        "jinja2",
        "markupsafe",
        "weasyprint",
        "openpyxl",
        "et-xmlfile",
        "sqlglot",
        "jsonschema",
    }
    pinned = {name for name, _, _ in parsed}
    for name, _, _ in parsed:
        for dep in locked_deps.get(name, []):
            assert dep in pinned, f"transitive dep {dep!r} of {name!r} is not pinned"
    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH here: the dry-run proof needs the uv binary")
    if os.environ.get("UV_OFFLINE"):
        pytest.skip("UV_OFFLINE=1 is set: skipping the network resolution step")
    proc = subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--dry-run",
            "--python",
            sys.executable,
            "--require-hashes",
            "-r",
            "-",
        ],
        input=text,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, f"uv dry-run failed:\n{proc.stderr[-2000:]}"


def test_run_build_writes_thirdparty_requirements(tmp_path: Path) -> None:
    """A full ``run_build`` writes the locked third-party file for selected modules."""
    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(
        repo,
        {
            "jinja2": ("3.1.6", ["sha256:aaa"], ["markupsafe"]),
            "markupsafe": ("2.1.5", ["sha256:mmm"]),
        },
    )
    write_module(
        repo / "modules",
        "printing",
        python_package="erp_printing",
        pyproject=True,
        pyproject_dependencies=("jinja2>=3.1",),
    )
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml", [{"name": "printing", "source": "builtin"}]
    )
    written = run_build(
        manifest=manifest,
        out=tmp_path / "build",
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
    )
    assert "backend_thirdparty_requirements" in written
    text = written["backend_thirdparty_requirements"].read_text(encoding="utf-8")
    assert "jinja2==3.1.6" in text
    assert "markupsafe==2.1.5" in text


def test_workspace_sibling_is_not_installed_as_third_party(tmp_path: Path) -> None:
    """A module depending on a workspace package gets no third-party pin for it."""
    from erp_cli.build_deps import collect_module_python_requirements

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    (repo / "packages" / "erp-core").mkdir(parents=True)
    (repo / "packages" / "erp-core" / "pyproject.toml").write_text(
        '[project]\nname = "erp-core"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "test-root"\nversion = "0.1.0"\n'
        '[tool.uv.workspace]\nmembers = ["modules/*", "packages/erp-core"]\n',
        encoding="utf-8",
    )
    _write_uv_lock(repo, {"jinja2": ("3.1.6", ["sha256:aaa"])})
    write_module(
        repo / "modules",
        "shop",
        python_package="erp_shop",
        pyproject=True,
        pyproject_dependencies=("erp-core", "jinja2>=3.1"),
    )
    # erp-core is not in the synthetic lock either: exclusion must happen
    # before lock resolution, or the build would fail on the workspace name.
    fetched = {"shop": _fetched_stub("shop", repo / "modules" / "shop")}
    per, pinned = collect_module_python_requirements(["shop"], fetched, repo)
    assert per == {"shop": {"jinja2": "3.1.6"}}
    assert set(pinned) == {"jinja2"}


def test_system_dependencies_only_selected(tmp_path: Path) -> None:
    """Debian packages ship for selected modules only."""
    from erp_cli.build import collect_system_dependencies, render_backend_dockerfile

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    write_module(
        repo / "modules",
        "printing",
        python_package="erp_printing",
        pyproject=True,
        system_dependencies=("libpango-1.0-0", "libpangoft2-1.0-0"),
    )
    write_module(repo / "modules", "crm")
    printing_dir = repo / "modules" / "printing"
    crm_dir = repo / "modules" / "crm"
    fetched = {
        "printing": _fetched_stub("printing", printing_dir),
        "crm": FetchedModule(
            name="crm",
            version="0.1.0",
            kind="builtin",
            source_dir=crm_dir,
            pin={},
            frontend_package=None,
            has_backend=False,
        ),
    }
    assert collect_system_dependencies(["printing"], fetched) == [
        "libpango-1.0-0",
        "libpangoft2-1.0-0",
    ]
    assert collect_system_dependencies(["crm"], fetched) == []
    assert collect_system_dependencies([], fetched) == []
    with_printing = render_backend_dockerfile(
        _demo_distribution(), ["printing"], fetched, "build", "build/staging", tmp_path
    )
    assert "libpango-1.0-0" in with_printing
    assert "apt-get install" in with_printing
    kernel_only = render_backend_dockerfile(
        _demo_distribution(), [], fetched, "build", "build/staging", tmp_path
    )
    assert "libpango" not in kernel_only
    assert "apt-get install" not in kernel_only


def test_lock_records_python_and_system_dependencies(tmp_path: Path) -> None:
    """``justerp.lock`` records pinned Python reqs and Debian packages."""
    from erp_cli.build import write_lock

    repo = tmp_path / "repo"
    (repo / "modules").mkdir(parents=True)
    _write_workspace_pyproject(repo)
    _write_uv_lock(repo, {"jinja2": ("3.1.6", ["sha256:aaa"])})
    write_module(
        repo / "modules",
        "printing",
        python_package="erp_printing",
        pyproject=True,
        pyproject_dependencies=("jinja2>=3.1",),
        system_dependencies=("libpango-1.0-0",),
    )
    source_dir = repo / "modules" / "printing"
    fetched = {
        "printing": FetchedModule(
            name="printing",
            version="0.1.0",
            kind="builtin",
            source_dir=source_dir,
            pin={"version": "0.1.0"},
            frontend_package=None,
            has_backend=True,
        )
    }
    manifest = write_manifest(tmp_path / "justerp.deploy.yaml", [])
    dist = load_distribution(manifest)
    lock_path = tmp_path / "justerp.lock"
    data = write_lock(
        lock_path,
        manifest_path=manifest,
        dist=dist,
        order=["printing"],
        fetched=fetched,
        repo_root=repo,
    )
    entry = data["modules"]["printing"]
    assert entry["python_requirements"] == {"jinja2": "3.1.6"}
    assert entry["system_dependencies"] == {"debian": ["libpango-1.0-0"]}
    # Frozen rebuilds stay fresh (informational keys are ignored for freshness).
    from erp_cli.build import check_lock_fresh

    check_lock_fresh(
        load_lock(lock_path),
        lock_path=lock_path,
        manifest_path=manifest,
        dist=dist,
        fetched=fetched,
    )


def test_compose_auth_trusts_only_the_web_proxy() -> None:
    """The sidecar believes X-Forwarded-For only from nginx's fixed address.

    Trusting the whole compose subnet would include the Docker gateway that
    browsers arrive from behind Docker Desktop or the userland proxy.
    """
    text = build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    rendered = yaml.safe_load(text)
    services = rendered["services"]
    web_address = build_module.COMPOSE_WEB_ADDRESS
    assert services["web"]["networks"]["default"]["ipv4_address"].endswith(f":-{web_address}}}")
    trusted = services["auth"]["environment"]["AUTH_TRUSTED_PROXIES"]
    assert trusted.endswith(f":-{web_address}}}")
    assert "/" not in trusted
    subnet = rendered["networks"]["default"]["ipam"]["config"][0]["subnet"]
    assert subnet.endswith(f":-{build_module.COMPOSE_SUBNET}}}")
    assert "auth" not in {name for name, svc in services.items() if svc.get("ports")}
