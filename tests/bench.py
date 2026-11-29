"""Measure the read-only source import, log scans and Python allocation peak."""
import argparse
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import sys
import time
import tracemalloc

import zstandard

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import integrated as app
from sources import dsh_log


def measure(fn):
    start = time.perf_counter()
    value = fn()
    return round((time.perf_counter() - start) * 1000, 1), value


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("scratch", type=Path)
    cli.add_argument("--baseline", type=Path)
    args = cli.parse_args()
    root = args.scratch.resolve() / str(time.time_ns())
    root.mkdir(parents=True)
    app.HERE = app.APP_DIR = root
    app.DB = root / "bench.db"
    os.environ["USTC_TOKEN_CACHE"] = str(root / "bench-cache.json")
    app.init()

    if Path(app.USTC_DB).is_file():
        with closing(app.read_only(app.USTC_DB)) as c:
            print("USTC source rows", c.execute("select count(*) from requests").fetchone()[0])
        table = dsh_log.price_table()
        print("USTC ms/writes", [measure(lambda: app.sync_ustc(table=table)) for _ in range(5)])
    elapsed, events = measure(dsh_log.load_events)
    print("DSH cold ms/events", elapsed, len(events))
    print("DSH cached ms", [measure(dsh_log.load_events)[0] for _ in range(5)])
    elapsed, (writes, _) = measure(app.sync_codex)
    print("Codex first ms/writes", elapsed, writes)
    print("Codex cached ms", [measure(app.sync_codex)[0] for _ in range(5)])
    print("Overview ms", [measure(app.overview)[0] for _ in range(5)])

    line = b'{"type":"ignored","body":"' + b'x' * 8000 + b'"}\n'
    chunk = line * (2**20 // len(line))
    compressed = zstandard.ZstdCompressor().compress(chunk)
    sample = root / "sample.zstd"
    sample.write_bytes(compressed * 121)
    versions = [("current", dsh_log)]
    if args.baseline:
        spec = importlib.util.spec_from_file_location("baseline", args.baseline)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        versions.insert(0, ("baseline", old))
    for label, module in versions:
        tracemalloc.start()
        try:
            elapsed, (_, _, ok) = measure(lambda: module._parse_file(sample))
            peak = round(tracemalloc.get_traced_memory()[1] / 2**20, 2)
        finally:
            tracemalloc.stop()
        print(label, "synthetic bytes/ms/Python peak MiB/valid", len(chunk) * 121, elapsed, peak, ok)


if __name__ == "__main__":
    main()
