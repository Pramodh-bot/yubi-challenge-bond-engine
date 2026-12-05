"""Benchmark: latency percentiles and throughput, exact (Decimal) vs fast (float64), 1 vs N cores.

Usage:  python bench/bench.py [--max-n 100000] [--workers N] [--out bench/RESULTS.txt]

Data is generated with a fixed seed. Every number printed is measured in this run; the
environment block records where it ran.
"""

from __future__ import annotations

import argparse
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from bondengine import __version__
from bondengine.batch import Job, price_job, result_digest, run_exact, run_fast
from bondengine.models import BondInput, load_bonds
from bondengine.sample import generate
from bondengine.schedule import generate_schedule

SEED = 20261205


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def ram_gb() -> str:
    try:
        return f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30:.1f} GiB"
    except (ValueError, OSError, AttributeError):
        return "unknown"


def pct(xs: list[float], p: float) -> float:
    return float(np.percentile(np.asarray(xs), p))


class Tee:
    def __init__(self, path: Path | None) -> None:
        self.lines: list[str] = []
        self.path = path

    def __call__(self, s: str = "") -> None:
        print(s, flush=True)
        self.lines.append(s)

    def save(self) -> None:
        if self.path:
            self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def latency(items: list[BondInput], log: Tee) -> None:
    """Per-bond wall time on the exact path, single thread, cold schedule cache."""
    generate_schedule.cache_clear()
    for it in items[:50]:  # warm-up imports / code paths (different bonds than measured)
        price_job(Job(it))
    generate_schedule.cache_clear()
    sample = items[50:2050]
    ts = []
    for it in sample:
        t0 = time.perf_counter_ns()
        price_job(Job(it))
        ts.append((time.perf_counter_ns() - t0) / 1e3)
    log(f"exact path, per bond (n={len(ts)}, cold schedule cache, 1 thread):")
    log(f"  p50 {pct(ts, 50):9.1f} us   p95 {pct(ts, 95):9.1f} us   p99 {pct(ts, 99):9.1f} us"
        f"   mean {statistics.fmean(ts):9.1f} us")
    # Warm cache: same bonds again (models repeated quotes on known term sheets).
    ts2 = []
    for it in sample:
        t0 = time.perf_counter_ns()
        price_job(Job(it))
        ts2.append((time.perf_counter_ns() - t0) / 1e3)
    log("exact path, per bond (same bonds again, warm schedule cache):")
    log(f"  p50 {pct(ts2, 50):9.1f} us   p95 {pct(ts2, 95):9.1f} us   p99 {pct(ts2, 99):9.1f} us"
        f"   mean {statistics.fmean(ts2):9.1f} us")
    # Fast path, single bond calls (latency of the vectorised path at batch size 1).
    ts3 = []
    for it in sample[:500]:
        t0 = time.perf_counter_ns()
        run_fast([it])
        ts3.append((time.perf_counter_ns() - t0) / 1e3)
    log("fast path, batch of 1 (n=500, warm cache):")
    log(f"  p50 {pct(ts3, 50):9.1f} us   p95 {pct(ts3, 95):9.1f} us   p99 {pct(ts3, 99):9.1f} us")


def throughput(items: list[BondInput], sizes: list[int], workers: list[int], log: Tee) -> None:
    log(f"{'path':<6}{'n':>8}{'workers':>9}{'seconds':>10}{'bonds/s':>11}  sha256 (first 16)")
    digests: dict[tuple[str, int], set[str]] = {}
    for n in sizes:
        sub = items[:n]
        for path in ("exact", "fast"):
            for w in workers:
                generate_schedule.cache_clear()
                t0 = time.perf_counter()
                rows = run_exact(sub, workers=w) if path == "exact" else run_fast(sub, workers=w)
                dt = time.perf_counter() - t0
                d = result_digest(rows)
                digests.setdefault((path, n), set()).add(d)
                log(f"{path:<6}{n:>8}{w:>9}{dt:>10.2f}{n / dt:>11,.0f}  {d[:16]}")
    same = all(len(v) == 1 for v in digests.values())
    log(f"identical output across worker counts for every (path, n): {same}")


def repeated_isins(items: list[BondInput], n: int, distinct: int, workers: int, log: Tee) -> None:
    """n quotes spread over `distinct` term sheets: the schedule cache is hit (n - distinct) times."""
    base = items[:distinct]
    rows = []
    for i in range(n):
        b = base[i % distinct]
        rows.append(b.model_copy(update={"id": f"{b.id}_{i}"}))
    for path in ("exact", "fast"):
        generate_schedule.cache_clear()
        t0 = time.perf_counter()
        out = run_exact(rows, workers=workers) if path == "exact" else run_fast(rows, workers=workers)
        dt = time.perf_counter() - t0
        log(f"{path:<6}{n:>8} quotes on {distinct} bonds, {workers} workers: {dt:7.2f}s  {n / dt:>9,.0f} bonds/s"
            f"  ({sum(r['status'] == 'ok' for r in out)} ok)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-n", type=int, default=100_000)
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--out", type=Path, default=Path("bench/RESULTS.txt"))
    args = ap.parse_args()
    log = Tee(args.out)
    log("# bondengine benchmark")
    log(f"engine    {__version__}")
    log(f"python    {platform.python_version()} ({platform.python_implementation()})")
    log(f"numpy     {np.__version__}")
    log(f"os        {platform.platform()}")
    log(f"cpu       {cpu_model()}  ({os.cpu_count()} logical cores)")
    log(f"ram       {ram_gb()}")
    log(f"data      synthetic, seed {SEED}, mixed fixed/zero/FRN/amortizing/callable, all day counts")
    log(f"started   {time.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    t_all = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        paths = generate(tmp, args.max_n, SEED)
        items = load_bonds(paths["bonds_json"])
    log()
    log("## Latency")
    latency(items, log)
    log()
    log("## Throughput (distinct term sheets, cold schedule cache)")
    sizes = [n for n in (1_000, 10_000, 100_000) if n <= args.max_n]
    workers = sorted({1, args.workers})
    throughput(items, sizes, workers, log)
    log()
    log("## Throughput with repeated term sheets (schedule cache hits)")
    repeated_isins(items, min(100_000, args.max_n), 2_000, args.workers, log)
    log()
    log(f"total benchmark time {time.perf_counter() - t_all:.1f}s")
    log.save()


if __name__ == "__main__":
    sys.exit(main())
