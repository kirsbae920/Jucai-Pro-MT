#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate and benchmark 100k/1M/10M CSV rows without a GUI."""

from __future__ import annotations
import threading, argparse, csv, os, random, tempfile, time, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.scale_engine import ScaleImportEngine


def rss_mb():
    try:
        import psutil

        return psutil.Process().memory_info().rss / 1024 / 1024
    except Exception:
        try:
            import resource

            value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return value / 1024 if os.name != "nt" else value / (1024 * 1024)
        except Exception:
            return float("nan")


def generate(path: Path, rows: int, flush_every=100_000):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["record_id", "name", "state", "zipcode", "phone", "occupation"])
        for i in range(1, rows + 1):
            w.writerow(
                [
                    f"ID{i}",
                    f"Test Person {i}",
                    ("CA", "NY", "TX", "WA")[i % 4],
                    f"{90000 + i % 9999:05d}",
                    f"555{i % 10000000:07d}",
                    "Test",
                ]
            )
            if i % flush_every == 0:
                f.flush()
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--rows", type=int, choices=[100_000, 1_000_000, 10_000_000], default=100_000
    )
    ap.add_argument("--batch-size", type=int, default=5000)
    ap.add_argument("--workdir", type=Path, default=Path("./benchmark_output"))
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    args.workdir.mkdir(parents=True, exist_ok=True)
    source = args.workdir / f"benchmark_{args.rows}.csv"
    db = args.workdir / f"benchmark_{args.rows}.db"
    if db.exists() or source.exists():
        raise SystemExit("目标路径已存在，请使用新的 --workdir")
    stop = threading.Event()
    peak = [rss_mb()]

    def sample():
        while not stop.wait(0.05):
            peak[0] = max(peak[0], rss_mb())

    threading.Thread(target=sample, daemon=True).start()
    print(f"Generating {args.rows:,} rows...")
    t = time.perf_counter()
    generate(source, args.rows)
    print(
        f"Generated {source.stat().st_size / 1024 / 1024:.1f} MiB in {time.perf_counter() - t:.1f}s"
    )
    engine = ScaleImportEngine(
        db,
        args.batch_size,
        progress_callback=lambda st, off, total: (
            print(
                f"read={st.read:,} inserted={st.inserted:,} duplicate={st.duplicate:,} "
                f"rate={st.rows_per_second:,.0f}/s rss={rss_mb():.1f}MB",
                flush=True,
            )
            if st.phase != "写入"
            else None
        ),
    )
    t = time.perf_counter()
    stats = engine.import_csv(source)
    elapsed = time.perf_counter() - t
    print(
        f"IMPORT: {stats.inserted:,} rows in {elapsed:.1f}s ({stats.inserted / max(elapsed, 0.001):,.0f}/s)"
    )
    print(
        f"DB size: {engine.database_size() / 1024 / 1024:.1f} MiB; peak sampled RSS: {peak[0]:.1f} MiB"
    )
    assert stats.inserted == engine.count() == args.rows
    for cursor in (0, args.rows // 2, args.rows - 200):
        t = time.perf_counter()
        page = engine.page_after(cursor, 200)
        assert (
            len(page) == 200
            and page[0][0] == cursor + 1
            and page[-1][0] == cursor + 200
        )
        print(
            f"KEYSET after {cursor:,} (200 rows): {(time.perf_counter() - t) * 1000:.3f}ms"
        )
    stop.set()
    if not args.keep:
        source.unlink(missing_ok=True)
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
