"""Check Python and npm dependency licenses against license-policy.toml.

Run from the repo root inside the uv environment so every Python dependency is importable:

    uv run --all-packages --all-groups python tools/license-check/check_licenses.py

Exits non-zero when a dependency's license is not allowed and has no exception.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Trove classifiers and free-text License fields mapped to SPDX ids.
ALIASES = {
    "mit license": "MIT",
    "mit": "MIT",
    "apache software license": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "bsd license": "BSD-3-Clause",
    "bsd": "BSD-3-Clause",
    "isc license (iscl)": "ISC",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "gnu general public license v2 (gplv2)": "GPL-2.0-only",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only",
    "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only",
    "the unlicense (unlicense)": "Unlicense",
}


@dataclass(frozen=True)
class Dependency:
    """One third-party dependency and its declared license."""

    ecosystem: str
    name: str
    license: str


def normalize(term: str) -> str:
    """Map a classifier name first (some contain parentheses), then strip SPDX grouping parens."""
    term = term.strip()
    if term.lower() in ALIASES:
        return ALIASES[term.lower()]
    term = term.strip("() ")
    return ALIASES.get(term.lower(), term)


def is_allowed(expression: str, allowed: set[str]) -> bool:
    """SPDX-ish evaluation: any OR branch passes if all of its AND terms are allowed."""
    for branch in re.split(r"\s+OR\s+|;", expression):
        terms = [normalize(t) for t in re.split(r"\s+AND\s+", branch) if t.strip()]
        if terms and all(t in allowed for t in terms):
            return True
    return False


def python_dependencies() -> list[Dependency]:
    """Installed Python dependencies with their licenses."""
    deps = []
    for dist in distributions():
        meta = dist.metadata
        lic = meta.get("License-Expression") or ""
        if not lic:
            classifiers = [
                c.split("::")[-1].strip()
                for c in meta.get_all("Classifier") or []
                if c.startswith("License ::") and c.split("::")[-1].strip() != "OSI Approved"
            ]
            lic = "; ".join(classifiers) or (meta.get("License") or "UNKNOWN").splitlines()[0]
        deps.append(Dependency("python", meta["Name"], lic))
    return deps


def npm_dependencies() -> list[Dependency]:
    """Installed npm dependencies with their licenses."""
    out = subprocess.run(
        ["pnpm", "licenses", "list", "--json"],  # noqa: S607 developer tool resolved from PATH like every other CI step
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [
        Dependency("npm", pkg["name"], lic)
        for lic, packages in json.loads(out).items()
        for pkg in packages
    ]


def main() -> int:
    """Check every dependency license against the policy; return the exit code."""
    policy = tomllib.loads((ROOT / "license-policy.toml").read_text())
    allowed = set(policy["allowed"])
    forbidden = set(policy["forbidden"])
    ignored = set(policy["ignore_packages"])
    exceptions = {(e["package"], e["license"]) for e in policy.get("exceptions", [])}

    violations = []
    deps = python_dependencies() + npm_dependencies()
    for dep in deps:
        if dep.name in ignored or is_allowed(dep.license, allowed):
            continue
        if (dep.name, dep.license) in exceptions and dep.license not in forbidden:
            continue
        violations.append(dep)

    for dep in sorted(violations, key=lambda d: (d.ecosystem, d.name)):
        print(f"NOT ALLOWED  {dep.ecosystem:6} {dep.name}: {dep.license}")
    print(f"{len(deps)} dependencies checked, {len(violations)} violation(s).")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
