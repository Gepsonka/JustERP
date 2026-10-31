"""Verify a core-only distribution build contains no other module (issue #177).

Reads the files ``erp build`` generated for ``examples/core-only`` and fails
with a readable message when any business module leaks in: no ``crm`` (or any
non-``core`` module) code, migration, entity, route, nav entry, or sample
data may be present. Booting the stack stays a documented local check;
this script is the offline CI gate.

Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: Modules that must never appear in a core-only build (all repo modules
#: except ``core`` are discovered from the manifest, but these names are the
#: regression tripwire: the first business module and the sales/accounting
#: names from ARCHITECTURE.md §9.7).
FORBIDDEN_RE = re.compile(r"(?i)\bcrm\b|customer|sales|inventory|accounting")

#: The first extracted optional module (issue #222): a minimal boot has no
#: webhook table, route, job, entity, navigation entry or UI, so every
#: generated file is also scanned for its traces.
WEBHOOK_RE = re.compile(r"(?i)webhook|erp_webhooks|module-webhooks")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"error: cannot read {path}: {exc}") from exc


def check_build(build_dir: Path) -> list[str]:
    """Return a list of failure messages (empty when the build is core-only)."""
    failures: list[str] = []
    backend = build_dir / "Dockerfile.backend"
    web = build_dir / "Dockerfile.web"
    index = build_dir / "frontend-modules" / "index.ts"
    compose = build_dir / "docker-compose.yml"
    helm = build_dir / "helm-values.yaml"
    for path in (backend, web, index, compose, helm):
        if not path.is_file():
            failures.append(f"missing generated file: {path.name}")
    if failures:
        return failures

    backend_text = _read(backend)
    web_text = _read(web)
    index_text = _read(index)
    compose_text = _read(compose)

    # Builder stages may COPY the whole workspace (lockfile resolution needs
    # every module source; the builder is discarded). Runtime stages must
    # carry exactly the selected modules, never a wholesale COPY.
    for label, text in (("Dockerfile.backend", backend_text), ("Dockerfile.web", web_text)):
        builder, _, runtime = text.partition("AS runtime")
        if "COPY modules ./modules" not in builder:
            failures.append(f"{label} builder misses the workspace COPY")
        if "COPY modules ./modules" in runtime:
            failures.append(f"{label} runtime copies every module (COPY modules ./modules)")
    if "COPY --from=builder /src/modules/core ./modules/core" not in backend_text:
        failures.append("Dockerfile.backend runtime misses the core module COPY")
    for label, text in (
        ("Dockerfile.backend", backend_text),
        ("Dockerfile.web", web_text),
        ("frontend index", index_text),
        ("compose file", compose_text),
    ):
        match = FORBIDDEN_RE.search(text)
        if match:
            failures.append(f"{label} mentions a non-core module ({match.group(0)!r})")
        webhook = WEBHOOK_RE.search(text)
        if webhook:
            failures.append(
                f"{label} mentions webhooks ({webhook.group(0)!r}): "
                "the optional webhooks module must leave no trace in a core-only build"
            )
        for mod in re.findall(r"(?:COPY |\./|/src/)modules/([a-z0-9_]+)(?=[\s/])", text):
            if mod != "core":
                failures.append(f"{label} references non-core module dir ({mod!r})")
                break
    for imported in re.findall(r"import (\w+) from", index_text):
        # The type import is not a module; anything else must be core.
        if imported not in ("CoreModule", "FrontendModule"):
            failures.append(f"frontend index imports non-core module ({imported!r})")
            break
    if "CoreModule" not in index_text:
        failures.append("frontend index misses CoreModule")
    if "# Modules: core." not in compose_text:
        failures.append("compose file does not list exactly the core module")

    requirements = build_dir / "backend-requirements.txt"
    if requirements.is_file():
        req_text = _read(requirements)
        match = FORBIDDEN_RE.search(req_text)
        if match:
            failures.append(f"backend requirements mention {match.group(0)!r}")
        webhook = WEBHOOK_RE.search(req_text)
        if webhook:
            failures.append(
                f"backend requirements mention webhooks ({webhook.group(0)!r})"
            )
    helm_text = _read(helm)
    if FORBIDDEN_RE.search(helm_text):
        failures.append("helm values mention a non-core module")
    if WEBHOOK_RE.search(helm_text):
        failures.append("helm values mention webhooks")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", required=True, help="Directory with generated files")
    args = parser.parse_args(argv)
    failures = check_build(Path(args.build_dir))
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("core-only distribution is clean: no non-core module content found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
