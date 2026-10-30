"""Tests for tools/ci/check_doc_links.py (issue #87)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def _load_script(name: str) -> ModuleType:
    """Load a stdlib-only script from tools/ci by file path (no install needed)."""
    path = Path(__file__).resolve().parents[1] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module via sys.modules
    spec.loader.exec_module(module)
    return module


links = _load_script("check_doc_links")


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_valid_relative_link_and_anchor(tmp_path: Path) -> None:
    write(tmp_path, "target.md", "# Hello World!\n")
    source = write(tmp_path, "source.md", "[t](target.md) [a](target.md#hello-world)\n")
    assert links.check_file(source, tmp_path) == []


def test_missing_file_is_reported(tmp_path: Path) -> None:
    source = write(tmp_path, "source.md", "[t](nope.md)\n")
    (errors,) = links.check_file(source, tmp_path)
    assert "nope.md" in errors and "does not exist" in errors


def test_missing_anchor_is_reported(tmp_path: Path) -> None:
    write(tmp_path, "target.md", "# Real Section\n")
    source = write(tmp_path, "source.md", "[a](target.md#no-such-section)\n")
    (errors,) = links.check_file(source, tmp_path)
    assert "no-such-section" in errors


def test_own_file_anchor(tmp_path: Path) -> None:
    source = write(tmp_path, "source.md", "# Setup\n\n[go](#setup) [bad](#missing)\n")
    (errors,) = links.check_file(source, tmp_path)
    assert "#missing" in errors and "#setup" not in errors


def test_links_in_code_blocks_are_ignored(tmp_path: Path) -> None:
    source = write(
        tmp_path,
        "source.md",
        "```\n[fenced](fenced-missing.md)\n```\n\n    [t](indented-missing.md)\n",
    )
    # Fenced blocks are ignored; the indented line is still checked.
    (errors,) = links.check_file(source, tmp_path)
    assert "indented-missing.md" in errors and "fenced-missing" not in errors


def test_external_urls_are_syntax_checked_only(tmp_path: Path) -> None:
    source = write(
        tmp_path,
        "source.md",
        "[ok](https://example.com/docs/page) [bad](https:///no-host)\n",
    )
    (errors,) = links.check_file(source, tmp_path)
    assert "no-host" in errors and "example.com" not in errors


def test_links_cannot_escape_the_repo(tmp_path: Path) -> None:
    source = write(tmp_path, "sub/source.md", "[up](../../outside.md)\n")
    (errors,) = links.check_file(source, tmp_path)
    assert "escapes the repo" in errors


def test_collect_files_covers_the_documented_scope(tmp_path: Path) -> None:
    write(tmp_path, "README.md", "# R\n")
    write(tmp_path, "ARCHITECTURE.md", "# A\n")
    write(tmp_path, "docs/internal/runbooks/x.md", "# X\n")
    write(tmp_path, "skills/CLEAN_CODE.md", "# C\n")
    write(tmp_path, "skills/nested/EXTRA.md", "# E\n")  # skills/*.md only: not covered
    found = {p.relative_to(tmp_path).as_posix() for p in links.collect_files(tmp_path)}
    assert found == {
        "README.md",
        "ARCHITECTURE.md",
        "docs/internal/runbooks/x.md",
        "skills/CLEAN_CODE.md",
    }
