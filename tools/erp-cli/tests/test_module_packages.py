"""A module arrives whole, however it is packaged (issue #621).

``uv build`` made an accounting wheel without any Python file, and ``erp build``
took only ``module.yaml`` from a downloaded source package: the module was
installed without its entities, and nothing said so.
"""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml
from erp_cli import build as build_module
from erp_cli.build import BuildError, run_build
from erp_cli.common import repo_root
from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.modules.manifest import load_manifest
from erp_core.schema import named_entities
from test_build import write_manifest, write_module

ROOT = repo_root()
MODULES = sorted(path.parent.name for path in ROOT.glob("modules/*/module.yaml"))
#: The parts of a module that are not in its wheel.
BESIDE_THE_CODE = ("module.yaml", "metadata/", "migrations/", "demo/", "schemas/")


def _uv_build(module: Path, out: Path, *flags: str) -> None:
    command = ["uv", "build", "--quiet", *flags, "--out-dir", str(out), str(module)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def _files_of_wheel(folder: Path) -> dict[str, bytes]:
    (wheel,) = folder.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _tracked(module: str) -> set[str]:
    """The module's files in git, and new ones that are not ignored."""
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "."],
        cwd=ROOT / "modules" / module,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return {name for name in listed if (ROOT / "modules" / module / name).is_file()}


@pytest.mark.parametrize("module", MODULES)
def test_a_source_package_gives_the_same_wheel(module: str, tmp_path: Path) -> None:
    source = ROOT / "modules" / module
    _uv_build(source, tmp_path / "sdist")
    _uv_build(source, tmp_path / "direct", "--wheel")

    direct = _files_of_wheel(tmp_path / "direct")
    assert _files_of_wheel(tmp_path / "sdist") == direct
    package = load_manifest(source / "module.yaml").python_package
    code = {name.removeprefix("src/") for name in _tracked(module) if name.startswith("src/")}
    assert f"{package}/__init__.py" in code
    assert code <= set(direct)

    (sdist,) = (tmp_path / "sdist").glob("*.tar.gz")
    with tarfile.open(sdist) as archive:
        packed = {name.partition("/")[2] for name in archive.getnames()}
    needed = {name for name in _tracked(module) if name.startswith(BESIDE_THE_CODE)}
    assert "module.yaml" in needed
    assert needed <= packed


@pytest.mark.parametrize(
    "module_dir",
    [*(ROOT / "modules" / name for name in MODULES), *ROOT.glob("examples/*/modules/*")],
    ids=lambda path: path.name,
)
def test_a_module_with_entities_names_one(module_dir: Path) -> None:
    """Otherwise nothing notices when a package of it lacks its definitions."""
    manifest = load_manifest(module_dir / "module.yaml")
    shipped = load_definitions(module_folders(manifest.name, module_dir)).entities
    assert bool(shipped) == bool(named_entities(manifest))


# -- erp build ---------------------------------------------------------------
def _serve(monkeypatch: pytest.MonkeyPatch, artifact: Path) -> list[list[str]]:
    """Let ``pip download`` give this file; the list gets its commands."""
    commands: list[list[str]] = []

    def download(command: list[str], *, cwd: Path | None = None) -> str:
        commands.append(command)
        shutil.copy2(artifact, command[command.index("--dest") + 1])
        return ""

    monkeypatch.setattr(build_module, "_run", download)
    return commands


def _build(
    base: Path, module: str, source: dict[str, str], *, frozen: bool = False
) -> dict[str, Path]:
    base.mkdir(exist_ok=True)
    needs = load_manifest(ROOT / "modules" / module / "module.yaml").required_names
    entries: list[dict[str, object]] = [{"name": name, "source": "builtin"} for name in needs]
    return run_build(
        manifest=write_manifest(
            base / "justerp.deploy.yaml", [*entries, {"name": module, "source": source}]
        ),
        out=base / "build",
        lock_path=None,
        frozen=frozen,
        push=False,
        repo_root=ROOT,
        cache_dir=base / "cache",
    )


def _tree(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_erp_build_from_a_source_package_equals_the_source_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without what is not in git: caches and installed npm packages.
    tree = tmp_path / "sales"
    for name in _tracked("sales"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "modules" / "sales" / name, tree / name)
    from_tree = _build(tmp_path / "tree", "sales", {"path": str(tree)})

    _uv_build(ROOT / "modules" / "sales", tmp_path / "dist", "--sdist")
    (sdist,) = (tmp_path / "dist").glob("*.tar.gz")
    commands = _serve(monkeypatch, sdist)
    package = {"package": "justerp-module-sales==0.1.0"}
    from_package = _build(tmp_path / "package", "sales", package)

    # An index may have both; only the source package has more than the code.
    assert commands[0][commands[0].index("--no-binary") + 1] == "justerp-module-sales"
    staged = [
        _tree(written["compose"].parent / "staging" / "modules" / "sales")
        for written in (from_tree, from_package)
    ]
    added = {"PKG-INFO", ".gitignore"}
    assert {name: data for name, data in staged[1].items() if name not in added} == staged[0]
    for part in ("compose", "entrypoint", "frontend_index", "web_dockerfile"):
        assert from_package[part].read_text() == from_tree[part].read_text(), part

    # The code is installed from the package itself, by its hash.
    requirements = from_package["backend_package_requirements"].read_text()
    assert sdist.name in requirements
    assert "--hash=sha256:" in requirements
    in_context = f"build/staging/artifacts/{sdist.name}"
    assert f"./{in_context} \\\n" in requirements
    copied = from_package["backend_dockerfile"].read_text()
    assert f"COPY {in_context} ./{in_context}\n" in copied
    artifacts = from_package["compose"].parent / "staging" / "artifacts"
    assert (artifacts / sdist.name).read_bytes() == sdist.read_bytes()
    lock = yaml.safe_load((tmp_path / "package" / "justerp.lock").read_text())
    assert lock["modules"]["sales"]["version"] == "0.1.0"

    # The next build takes the unpacked package from the cache.
    before = {part: path.read_text() for part, path in from_package.items()}
    again = _build(tmp_path / "package", "sales", package, frozen=True)
    assert len(commands) == 1
    assert {part: path.read_text() for part, path in again.items()} == before


def _packed(base: Path, module_dir: Path, *, leave_out: str = "") -> Path:
    """A source package of the module, without the folder ``leave_out``."""
    artifact = base / "shop-0.1.0.tar.gz"
    with tarfile.open(artifact, "w:gz") as archive:
        for path in sorted(module_dir.rglob("*")):
            name = path.relative_to(module_dir)
            if path.is_file() and not (leave_out and name.is_relative_to(leave_out)):
                archive.add(path, f"shop-0.1.0/{name}")
    return artifact


def _shop(base: Path) -> Path:
    """A module with one entity, which its menu names."""
    module_dir = write_module(base, "shop", python_package="erp_shop")
    with (module_dir / "module.yaml").open("a") as manifest:
        manifest.write("navigation:\n  - {label: Orders, entity: shop.Order}\n")
    definitions = module_dir / "src" / "erp_shop" / "definitions"
    definitions.mkdir(parents=True)
    (definitions.parent / "__init__.py").write_text("")
    note = ROOT / "examples/notes-distribution/modules/notes/src/erp_notes/definitions/note.py"
    text = note.read_text().replace("class Note(", "class Order(").replace("notes", "shop")
    (definitions / "order.py").write_text(text)
    return module_dir


@pytest.mark.parametrize(
    ("leave_out", "message"),
    [
        ("src/erp_shop/definitions", r"module 'shop': its module\.yaml names shop\.Order, but"),
        ("src", r"shop-0\.1\.0\.tar\.gz has no Python package 'erp_shop'"),
    ],
)
def test_erp_build_refuses_an_incomplete_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leave_out: str, message: str
) -> None:
    module_dir = _shop(tmp_path)
    source: list[dict[str, object]] = [{"name": "shop", "source": {"package": "shop==0.1.0"}}]

    def build(artifact: Path) -> dict[str, Path]:
        _serve(monkeypatch, artifact)
        return run_build(
            manifest=write_manifest(tmp_path / "justerp.deploy.yaml", source),
            out=tmp_path / "build",
            lock_path=None,
            frozen=False,
            push=False,
            repo_root=ROOT,
            cache_dir=tmp_path / "cache",
        )

    with pytest.raises(BuildError, match=message):
        build(_packed(tmp_path, module_dir, leave_out=leave_out))
    assert not (tmp_path / "justerp.lock").exists()
    build(_packed(tmp_path, module_dir))


def test_erp_build_refuses_a_wheel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wheel = tmp_path / "justerp_module_sales-0.1.0-py3-none-any.whl"
    wheel.write_bytes(b"")
    _serve(monkeypatch, wheel)
    with pytest.raises(BuildError, match=r"a wheel lacks module\.yaml, metadata/ and migrations/"):
        _build(tmp_path / "wheel", "sales", {"package": "justerp-module-sales==0.1.0"})
