"""Previous-release mode for the upgrade suite (issue #42).

Installs the module set from a previous git ref into a scratch database
and then upgrades to the checked-out version, e.g.
``--from-ref v0.1.0``. The previous ref is exported with
``git archive <ref>`` into a temporary directory: the working tree is
never touched (no ``checkout``) and no ``worktree`` registration is left
behind.

There is no release tag yet: when none exists the mode reports
``no previous release to upgrade from`` and succeeds (exit 0), so the
upgrade job stays green on a project with no releases.
Standard library only.
"""

from __future__ import annotations

import argparse
import subprocess
import tarfile
import tempfile
from pathlib import Path

__all__ = [
    "export_ref_to_dir",
    "list_release_tags",
    "resolve_from_ref",
]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _git_bytes(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
    )


def list_release_tags(repo: Path) -> list[str]:
    """Return ``v*`` tags sorted newest-first (empty when no release yet)."""
    proc = _git(repo, "tag", "--list", "v*", "--sort=-v:refname")
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def resolve_from_ref(repo: Path, from_ref: str | None) -> str | None:
    """Resolve the ref to upgrade from, or ``None`` when no release exists.

    An explicit ``--from-ref`` always wins (verified to exist); otherwise
    the newest ``v*`` tag is used. ``None`` means "no previous release to
    upgrade from" and the caller must succeed without doing anything.
    """
    if from_ref:
        proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{from_ref}^{{commit}}")
        if proc.returncode != 0:
            raise SystemExit(f"unknown git ref {from_ref!r}")
        return from_ref
    tags = list_release_tags(repo)
    return tags[0] if tags else None


def export_ref_to_dir(repo: Path, ref: str, dest: Path) -> Path:
    """Export ``ref`` into ``dest`` with ``git archive`` (working tree untouched)."""
    dest.mkdir(parents=True, exist_ok=True)
    archive = _git_bytes(repo, "archive", ref)
    if archive.returncode != 0:
        detail = archive.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"cannot archive git ref {ref!r}: {detail}")
    # ``git archive`` writes a tar to stdout: feed it straight into tarfile
    # without shelling out to ``tar`` (Windows-safe, stdlib-only).
    import io

    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r") as tar:
        # git archive never emits absolute paths or "..", but guard anyway.
        for member in tar.getmembers():
            target = (dest / member.name).resolve()
            if target != dest.resolve() and dest.resolve() not in target.parents:
                raise SystemExit(f"ref {ref!r} escapes the export dir: {member.name}")
        tar.extractall(path=dest, filter="data")
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="git repository (default: cwd)")
    parser.add_argument(
        "--from-ref", default=None, help="previous release ref (default: newest v* tag)"
    )
    parser.add_argument(
        "--out-dir", default=None, help="export dir (default: fresh temp dir, path printed)"
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo)
    ref = resolve_from_ref(repo, args.from_ref)
    if ref is None:
        print("no previous release to upgrade from")
        return 0
    dest = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="upgrade-from-"))
    export_ref_to_dir(repo, ref, dest)
    print(f"exported {ref} -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
