"""Named distributions plus explicit module lists (issue #219, ARCH 9.13)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from erp_cli import build as build_module
from erp_cli.build import (
    BuildError,
    collect_explicit_sources,
    flatten_module_args,
    list_named_distributions,
    load_distribution,
    resolve_named_chain,
    run_build,
)
from erp_cli.cli import app
from erp_cli.common import repo_root
from typer.testing import CliRunner

REAL_DEPLOY_SCHEMA = repo_root() / "schemas" / "justerp.deploy.schema.json"
REAL_DIST_SCHEMA = repo_root() / "schemas" / "distribution.schema.json"


def current_platform() -> str:
    return build_module.platform_version()


def write_module(base: Path, name: str, *, depends: tuple[str, ...] = ()) -> Path:
    module_dir = base / name
    lines = [f"name: {name}", "version: 0.1.0"]
    if depends:
        lines.append("depends:")
        lines.extend(f"  - {dep}" for dep in depends)
    module_dir.mkdir(parents=True, exist_ok=True)
    (module_dir / "module.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return module_dir


def write_manifest(path: Path, modules: list[dict[str, object] | str], **overrides: object) -> Path:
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


def write_named(
    repo: Path, name: str, *, extends: str | None = None, modules: list[object]
) -> Path:
    dist_dir = repo / "distributions"
    dist_dir.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {
        "apiVersion": "justerp/v1",
        "kind": "Distribution",
        "name": name,
        "modules": modules,
    }
    if extends is not None:
        data["extends"] = extends
    path = dist_dir / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")
    return path


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    write_module(repo / "modules", "alpha")
    write_module(repo / "modules", "beta", depends=("alpha >=0.1",))
    write_module(repo / "modules", "crm")
    (repo / "schemas").mkdir(parents=True, exist_ok=True)
    import shutil

    shutil.copy2(REAL_DEPLOY_SCHEMA, repo / "schemas" / "justerp.deploy.schema.json")
    shutil.copy2(REAL_DIST_SCHEMA, repo / "schemas" / "distribution.schema.json")
    return repo


def test_shipped_distributions_validate() -> None:
    """Every distributions/*.yaml validates against the distribution schema."""
    from erp_core.modules.manifest import validate_against_schema

    schema = json.loads(REAL_DIST_SCHEMA.read_text(encoding="utf-8"))
    names = sorted(p.stem for p in (repo_root() / "distributions").glob("*.yaml"))
    # Exact pin: a new distribution updates this list on purpose.
    assert names == ["accounting", "compliance", "crm", "minimal", "reporting", "standard"]
    for name in names:
        data = yaml.safe_load((repo_root() / "distributions" / f"{name}.yaml").read_text())
        validate_against_schema(data, schema)
        # Kernel is never listed.
        modules = data.get("modules", [])
        assert all((m if isinstance(m, str) else m.get("name")) != "core" for m in modules), (
            f"{name} must not list core"
        )


def test_minimal_is_kernel_only() -> None:
    sources, _origins, chain = resolve_named_chain("minimal", repo_root())
    assert sources == []
    assert chain == ["minimal"]


def test_crm_extends_standard() -> None:
    sources, origins, chain = resolve_named_chain("crm", repo_root())
    assert chain == ["standard", "crm"]
    # `standard` gains a module whenever a first-party facility is extracted: read it, don't pin it.
    standard = yaml.safe_load((repo_root() / "distributions" / "standard.yaml").read_text())
    standard_names = [item["name"] for item in standard["modules"]]
    assert [s.name for s in sources] == [*standard_names, "crm"]
    assert origins["crm"] == "named distribution 'crm'"


def test_extends_chain_and_cycle(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "base", modules=[{"name": "alpha", "source": "builtin"}])
    write_named(repo, "mid", extends="base", modules=[{"name": "beta", "source": "builtin"}])
    sources, origins, chain = resolve_named_chain("mid", repo)
    assert chain == ["base", "mid"]
    assert [s.name for s in sources] == ["alpha", "beta"]
    assert origins["alpha"] == "named distribution 'base'"
    # Cycle detection names the chain.
    write_named(repo, "a", extends="b", modules=[])
    write_named(repo, "b", extends="a", modules=[])
    with pytest.raises(BuildError, match=r"extends cycle.*a -> b -> a"):
        resolve_named_chain("a", repo)
    # Unknown base names the missing file.
    write_named(repo, "lonely", extends="ghost", modules=[])
    with pytest.raises(BuildError, match="unknown distribution 'ghost'"):
        resolve_named_chain("lonely", repo)


def test_short_entries_and_missing_warns_not_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "short", modules=["alpha", {"name": "beta"}])
    sources, _, _ = resolve_named_chain("short", repo)
    assert [s.name for s in sources] == ["alpha", "beta"]
    # Missing builtin warns and skips; --strict fails.
    write_named(repo, "future", modules=[{"name": "webhooks", "source": "builtin"}])
    sources, _, _ = resolve_named_chain("future", repo)
    assert sources == []
    with pytest.raises(BuildError, match="--strict"):
        resolve_named_chain("future", repo, strict=True)


def test_resolution_order_named_deploy_flags(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "base", modules=[{"name": "alpha", "source": "builtin"}])
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "beta", "source": "builtin"}],
    )
    dist = load_distribution(manifest)
    named_sources, named_origins, _ = resolve_named_chain("base", repo)
    combined, origins = collect_explicit_sources(
        dist, named_sources, named_origins, modules_flags=["crm"], repo_root=repo
    )
    assert [s.name for s in combined] == ["alpha", "beta", "crm"]
    assert origins["alpha"] == "named distribution 'base'"
    assert origins["beta"] == "deploy manifest"
    assert origins["crm"] == "--modules flag"
    assert "core" not in origins


def test_exclude_then_include_is_error(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": "builtin"}],
    )
    with pytest.raises(BuildError, match=r"both included.*excluded"):
        run_build(
            manifest=manifest,
            out=tmp_path / "out",
            lock_path=tmp_path / "justerp.lock",
            frozen=False,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            modules=["alpha"],
            without=["alpha"],
        )


def test_excluding_needed_dep_names_both(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [
            {"name": "alpha", "source": "builtin"},
            {"name": "beta", "source": "builtin"},
        ],
    )
    with pytest.raises(BuildError, match=r"cannot exclude 'alpha'.*module 'beta' needs it"):
        run_build(
            manifest=manifest,
            out=tmp_path / "out",
            lock_path=tmp_path / "justerp.lock",
            frozen=False,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            modules=["beta"],
            without=["alpha"],
        )


def test_conflicting_sources_are_errors(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "base", modules=[{"name": "alpha", "source": "builtin"}])
    (tmp_path / "custom" / "alpha").mkdir(parents=True, exist_ok=True)
    write_module(tmp_path / "custom", "alpha")
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": {"path": "custom/alpha"}}],
    )
    dist = load_distribution(manifest)
    named_sources, named_origins, _ = resolve_named_chain("base", repo)
    with pytest.raises(BuildError, match="different source"):
        collect_explicit_sources(
            dist, named_sources, named_origins, modules_flags=[], repo_root=repo
        )


def test_distribution_flag_conflicts_with_extends(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "one", modules=[])
    write_named(repo, "two", modules=[])
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": "builtin"}],
        extends="one",
    )
    with pytest.raises(BuildError, match="conflicts with deploy manifest"):
        run_build(
            manifest=manifest,
            out=tmp_path / "out",
            lock_path=tmp_path / "justerp.lock",
            frozen=False,
            push=False,
            repo_root=repo,
            cache_dir=tmp_path / "cache",
            distribution="two",
        )


def test_without_absent_is_noop(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": "builtin"}],
    )
    run_build(
        manifest=manifest,
        out=tmp_path / "out",
        lock_path=tmp_path / "justerp.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache",
        without=["ghost-absent"],
    )
    assert (tmp_path / "out" / "Dockerfile.backend").is_file()


def test_lock_records_origins_and_locks_differ(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "minimal", modules=[])
    minimal_manifest = write_manifest(tmp_path / "m1.yaml", [], extends="minimal")
    run_build(
        manifest=minimal_manifest,
        out=tmp_path / "out-min",
        lock_path=tmp_path / "min.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache-min",
    )
    write_named(repo, "standard", modules=[])
    standard_manifest = write_manifest(tmp_path / "m2.yaml", [], extends="standard")
    run_build(
        manifest=standard_manifest,
        out=tmp_path / "out-std",
        lock_path=tmp_path / "std.lock",
        frozen=False,
        push=False,
        repo_root=repo,
        cache_dir=tmp_path / "cache-std",
        modules=["crm"],
        without=["webhooks"],
        distribution=None,
    )
    min_lock = json.loads((tmp_path / "min.lock").read_text())
    std_lock = json.loads((tmp_path / "std.lock").read_text())
    assert set(min_lock["modules"]) == set()
    assert set(std_lock["modules"]) >= {"crm"}
    assert min_lock != std_lock
    assert std_lock["origins"]["crm"] == "--modules flag"
    assert "core" not in std_lock["origins"]


def test_cli_repeatable_flags_and_distributions(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    write_named(repo, "minimal", modules=[])
    manifest = write_manifest(
        tmp_path / "justerp.deploy.yaml",
        [{"name": "alpha", "source": "builtin"}],
    )
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "build",
            "--manifest",
            str(manifest),
            "--out",
            str(tmp_path / "out-cli"),
            "--lock",
            str(tmp_path / "cli.lock"),
            "--repo-root",
            str(repo),
            "--cache-dir",
            str(tmp_path / "cache-cli"),
            "--modules",
            "alpha,beta",
            "--modules",
            "crm",
            "--without",
            "ghost-absent",
        ],
    )
    assert result.exit_code == 0, result.output
    lock = json.loads((tmp_path / "cli.lock").read_text())
    assert "crm" in lock["modules"]
    # distributions list/show work offline.
    from typer.testing import CliRunner as _R

    r = _R().invoke(app, ["distributions", "list"])
    # Uses the real checkout (core/crm exist); at least minimal/crm appear.
    assert r.exit_code == 0


def test_flatten_module_args() -> None:
    assert flatten_module_args(None) == []
    assert flatten_module_args(["a,b", "c", "a"]) == ["a", "b", "c"]
    assert flatten_module_args("x, y") == ["x", "y"]


def test_list_named_distributions_real_repo() -> None:
    named = list_named_distributions(repo_root())
    assert named == ["accounting", "compliance", "crm", "minimal", "reporting", "standard"]
