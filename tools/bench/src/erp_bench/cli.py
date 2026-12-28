"""``erp-bench`` command line: seed, bench, index-experiment, full (issue #14).

Everything runs against the scratch ``erp_bench`` database (see
:mod:`erp_bench.config` defaults), never the shared ``postgres`` database
and never CI. ``seed`` bulk-loads rows past the audit hook (COPY) and
no outbox rows (documented in the report); ``bench`` measures the API the
client sees, including hooks, audit and outbox on saves.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from erp_bench import bench as bench_mod
from erp_bench import index_experiment
from erp_bench import seed as seed_mod
from erp_bench.config import BenchConfig

RESULTS_DIR = Path(__file__).resolve().parent.parent.parent / "results"


def _config(args: argparse.Namespace) -> BenchConfig:
    config = BenchConfig(seed=args.seed)
    if args.total is not None:
        config = config.with_total(args.total)
    if args.repeat is not None:
        config = config.with_repeat(args.repeat)
    return config


def _write(name: str, payload: dict[str, Any]) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / name
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return path


def _cmd_seed(args: argparse.Namespace) -> int:
    config = _config(args)
    if args.cleanup:
        asyncio.run(seed_mod.cleanup(config))
        print("bench tenants and their rows removed")
        return 0
    counts = asyncio.run(seed_mod.seed_all(config, cleanup_first=args.fresh))
    total = sum(counts.values())
    print(f"seeded {total} crm.Customer rows across {len(counts)} tenants")
    for slug, rows in counts.items():
        print(f"  {slug}: {rows}")
    return 0


def _cmd_bench(args: argparse.Namespace) -> int:
    config = _config(args)
    report = asyncio.run(bench_mod.run_all(config))
    path = _write(args.out, report)
    print(f"benchmark report: {path}")
    for name, stats in report["scenarios"].items():
        print(f"  {name}: p50={stats['p50_ms']:.1f} p95={stats['p95_ms']:.1f} ms")
    print(f"  slowest list scenario: {report['explains'].get('slowest_scenario')}")
    return _check_pages(report["pages_read"])


def _check_pages(pages: dict[str, int]) -> int:
    """Print what the lists read; 1 if one of them reads too much."""
    for name, count in pages.items():
        print(f"  {name}: {count} pages")
    over = bench_mod.over_the_limit(pages)
    if over:
        print(
            f"erp-bench: more than {bench_mod.PAGE_LIMIT} pages for {', '.join(over)}:"
            " the list walks through the tenant's rows instead of reading an index",
            file=sys.stderr,
        )
    return 1 if over else 0


def _cmd_index(args: argparse.Namespace) -> int:
    config = _config(args)
    report = asyncio.run(index_experiment.run(config))
    path = _write(args.out, report)
    print(f"index experiment report: {path}")
    before, after = report["before"], report["after"]
    print(f"  before: p50={before['p50_ms']:.1f} p95={before['p95_ms']:.1f} ms")
    print(f"  after:  p50={after['p50_ms']:.1f} p95={after['p95_ms']:.1f} ms")
    return 0


def _cmd_full(args: argparse.Namespace) -> int:
    seed_args = argparse.Namespace(seed=args.seed, total=args.total, cleanup=False, fresh=True)
    if _cmd_seed(seed_args) != 0:
        return 1
    if _cmd_bench(args) != 0:
        return 1
    return _cmd_index(args)


def build_parser() -> argparse.ArgumentParser:
    """The ``erp-bench`` argument parser."""
    parser = argparse.ArgumentParser(prog="erp-bench", description=__doc__)
    parser.add_argument("--seed", type=int, default=42, help="deterministic data seed")
    parser.add_argument("--total", type=int, default=None, help="total Customer rows")
    parser.add_argument("--repeat", type=int, default=None, help="benchmark repetitions")
    sub = parser.add_subparsers(dest="command", required=True)

    seed_p = sub.add_parser("seed", help="bulk-load seeded Customer rows")
    seed_p.add_argument("--fresh", action="store_true", help="remove bench data first")
    seed_p.add_argument("--cleanup", action="store_true", help="remove bench data and exit")
    seed_p.set_defaults(func=_cmd_seed)

    bench_p = sub.add_parser("bench", help="run list/save/concurrency scenarios")
    bench_p.add_argument("--out", default="benchmark.json", help="results file name")
    bench_p.set_defaults(func=_cmd_bench)

    index_p = sub.add_parser("index-experiment", help="partial expression index before/after")
    index_p.add_argument("--out", default="index-experiment.json", help="results file name")
    index_p.set_defaults(func=_cmd_index)

    full_p = sub.add_parser("full", help="fresh seed + bench + index experiment")
    full_p.add_argument("--out", default="benchmark.json", help="benchmark results file name")
    full_p.set_defaults(func=_cmd_full)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point (``erp-bench`` script)."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except RuntimeError as exc:
        print(f"erp-bench: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
