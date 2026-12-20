"""Benchmark CLI — ``uv run python -m bench.run``.

Examples::

    # everything, JSON + terminal summary
    uv run python -m bench.run --json bench_results/run1.json

    # pure-Python suites only (no DB/Redis needed)
    uv run python -m bench.run --suite matcher,batch,eval

    # DB + cache suites need the dev services (Postgres + Redis)
    DB_NAME=matchhire_bench uv run python -m bench.run --suite db,cache

Environment metadata (OS, CPU, RAM, Python + dependency versions,
Django settings, DB engine/version, cache backend) is captured into
every report. Raw JSON is machine-specific — do not commit it; the
committed summary lives in docs/PERFORMANCE_NOTES.md.
"""

import argparse
import datetime as dt
import json
import os
import platform
import socket
import sys
from pathlib import Path

from bench.runner import run_benchmark

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _ensure_django() -> None:
    """Initialize Django for db/cache suites (matcher/batch/eval are pure)."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()


def _ram_bytes() -> int | None:
    """Total physical RAM; None when not determinable."""
    if sys.platform == "win32":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(stat)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(stat.ullTotalPhys)
        return None
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        return None


def _package_version(name: str) -> str | None:
    try:
        import importlib.metadata as md

        return md.version(name)
    except md.PackageNotFoundError:
        return None


def collect_environment() -> dict:
    """Machine + dependency metadata recorded alongside every result."""
    env = {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "cpu_identifier": os.environ.get("PROCESSOR_IDENTIFIER")
        or platform.processor()
        or "unknown",
        "cpu_count_logical": os.cpu_count(),
        "ram_bytes": _ram_bytes(),
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "django_settings_module": os.environ.get(
            "DJANGO_SETTINGS_MODULE", "config.settings.development (default)"
        ),
        "packages": {
            name: _package_version(name)
            for name in (
                "django",
                "numpy",
                "scikit-learn",
                "hypothesis",
                "redis",
                "psycopg2-binary",
            )
        },
    }
    # DB + cache backend details when Django is configured.
    try:
        from django.conf import settings

        env["cache_backend"] = settings.CACHES["default"]["BACKEND"]
        env["cache_location"] = settings.CACHES["default"].get("LOCATION", "")
        from django.db import connection

        env["db_engine"] = connection.vendor
        env["db_name"] = connection.settings_dict.get("NAME", "")
        env["db_host"] = connection.settings_dict.get("HOST", "")
        if connection.vendor == "postgresql":
            with connection.cursor() as cur:
                cur.execute("SELECT version()")
                env["db_version"] = cur.fetchone()[0]
    except Exception as exc:  # noqa: BLE001 - metadata is best-effort
        env["django_error"] = str(exc)
    return env


def _print_summary(results: list[dict]) -> None:
    print("\n=== Benchmark summary ===")
    for r in results:
        if r.get("status") == "skipped":
            print(f"SKIP  {r['name']}: {r['reason']}")
            continue
        lat = r["latency_ms"]

        def fmt(v):
            return f"{v:.3f}" if isinstance(v, (int, float)) else "  n/a "

        print(
            f"{r['name']:<48} n={lat['count']:>4} "
            f"p50={fmt(lat['p50_ms']):>9}ms "
            f"p95={fmt(lat['p95_ms']):>9}ms "
            f"p99={fmt(lat['p99_ms']):>9}ms "
            f"mean={lat['mean_ms']:>9.3f}ms "
            f"thr={r['throughput']:.1f} {r['throughput_unit']}"
        )
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="MatchHire Gate-6 benchmarks")
    parser.add_argument(
        "--suite",
        default="all",
        help="comma list: matcher,batch,eval,embeddings,db,cache or 'all'",
    )
    parser.add_argument("--json", metavar="PATH", help="write JSON report")
    parser.add_argument("--quiet", action="store_true", help="no terminal summary")
    args = parser.parse_args()

    suites = (
        ["matcher", "batch", "eval", "db", "cache"]
        if args.suite == "all"
        else [s.strip() for s in args.suite.split(",")]
    )

    all_results: list[dict] = []
    started = dt.datetime.now(dt.UTC)

    if "matcher" in suites:
        from bench.matcher import matcher_benchmarks

        for bench in matcher_benchmarks():
            res = run_benchmark(bench)
            all_results.append(res.to_dict())
            print(f"done {res.benchmark.name}", file=sys.stderr)

    if "batch" in suites or "eval" in suites:
        from bench.batch import batch_benchmarks, eval_benchmarks

        benches = []
        if "batch" in suites:
            benches.extend(batch_benchmarks())
        if "eval" in suites:
            benches.extend(eval_benchmarks())
        for bench in benches:
            res = run_benchmark(bench)
            all_results.append(res.to_dict())
            print(f"done {res.benchmark.name}", file=sys.stderr)

    if "embeddings" in suites:
        try:
            from bench.embeddings import embeddings_benchmarks

            for bench in embeddings_benchmarks():
                res = run_benchmark(bench)
                all_results.append(res.to_dict())
                print(f"done {res.benchmark.name}", file=sys.stderr)
        except ImportError as exc:
            from bench.runner import skipped_result

            all_results.append(
                skipped_result(
                    "embeddings.*",
                    "embeddings",
                    f"sentence-transformers not importable: {exc}",
                )
            )

    if "db" in suites:
        _ensure_django()
        from bench.db import db_benchmarks

        for item in db_benchmarks():
            all_results.append(item)
            print(f"done {item['name']}", file=sys.stderr)

    if "cache" in suites:
        _ensure_django()
        from bench.cache import cache_benchmarks

        for item in cache_benchmarks():
            all_results.append(item)
            print(f"done {item['name']}", file=sys.stderr)

    report = {
        "meta": {
            "generated_at_utc": started.isoformat(),
            "finished_at_utc": dt.datetime.now(dt.UTC).isoformat(),
            "suites": suites,
            "environment": collect_environment(),
            "methodology": {
                "timer": "time.perf_counter()",
                "percentile_method": "nearest-rank",
                "p95_min_samples": 20,
                "p99_min_samples": 100,
                "warmup_excluded_from_samples": True,
            },
        },
        "benchmarks": all_results,
    }

    json_text = json.dumps(report, indent=2, default=str)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json_text, encoding="utf-8")
        print(f"wrote {out}", file=sys.stderr)
    else:
        RESULTS_DIR.mkdir(exist_ok=True)
        stamp = started.strftime("%Y%m%dT%H%M%SZ")
        out = RESULTS_DIR / f"bench_{stamp}.json"
        out.write_text(json_text, encoding="utf-8")
        print(f"wrote {out}", file=sys.stderr)

    if not args.quiet:
        _print_summary(all_results)


if __name__ == "__main__":
    main()
