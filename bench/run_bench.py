"""Reproducible benchmarks for rowsketch.

    python3 bench/run_bench.py            # full run (~10 min on a laptop)
    python3 bench/run_bench.py --quick    # smaller sizes, ~1 min

Writes bench/results/results.json and bench/results/RESULTS.md.
All data is synthetic and seeded; see rowsketch/synth.py.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import statistics
import sys
import tempfile
import time
import tracemalloc

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rowsketch.baselines import (IncrementalEncoder, bisection_diff, full_transfer_bytes,
                                 rsync_bytes)
from rowsketch.riblt import Decoder, WindowedEncoder, encode_window
from rowsketch.rows import Fingerprinter, Source
from rowsketch.session import Client, Pacing, Server, simulate
from rowsketch.synth import make_table, mutate, write_csv

RTT = 0.1          # 100 ms: rural broadband / satellite / congested mobile
BW = 1e6           # 1 Mbit/s


def link_time(nbytes: int, rounds: int) -> float:
    return rounds * RTT + nbytes * 8 / BW


# --------------------------------------------------------------------------
def exp_overhead(quick: bool) -> list[dict]:
    """E1: coded symbols needed per difference element."""
    rng = random.Random(42)
    out = []
    ds = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000] + ([] if quick else [2000, 5000])
    for d in ds:
        trials = 40 if d <= 100 else (10 if d <= 1000 else 4)
        if quick:
            trials = max(3, trials // 4)
        ratios = []
        for _ in range(trials):
            common = [rng.getrandbits(128) for _ in range(1000)]
            a = [rng.getrandbits(128) for _ in range(d // 2)]
            b = [rng.getrandbits(128) for _ in range(d - d // 2)]
            ea = WindowedEncoder(lambda: iter(common + a), first=max(64, 2 * d))
            eb = WindowedEncoder(lambda: iter(common + b), first=max(64, 2 * d))
            dec = Decoder()
            i = 0
            while not dec.add(ea.cell(i), eb.cell(i)):
                i += 1
            assert set(dec.remote_only) == set(a) and set(dec.local_only) == set(b)
            ratios.append((i + 1) / d)
        ratios.sort()
        out.append({"d": d, "trials": trials, "mean_cells_per_diff": round(statistics.mean(ratios), 3),
                    "p95": round(ratios[min(len(ratios) - 1, int(0.95 * len(ratios)))], 3)})
        print(f"  E1 d={d}: {out[-1]}", flush=True)
    return out


# --------------------------------------------------------------------------
def _sym_stream(n: int, seed: int):
    rng = random.Random(seed)
    for _ in range(n):
        yield rng.getrandbits(128)


def exp_encoder_memory(quick: bool) -> list[dict]:
    """E2: windowed (stateless) vs incremental (reference design) encoder."""
    cells = 4096
    out = []
    for n in ([10_000, 50_000] if quick else [10_000, 100_000, 300_000]):
        tracemalloc.start()
        t = time.perf_counter()
        w = encode_window(_sym_stream(n, 1), 0, cells)
        tw = time.perf_counter() - t
        _, peak_w = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        tracemalloc.start()
        t = time.perf_counter()
        inc = IncrementalEncoder(_sym_stream(n, 1))
        got = [inc.produce() for _ in range(cells)]
        ti = time.perf_counter() - t
        _, peak_i = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert got == list(zip(w.sums, w.chks, w.cnts)), "encoders disagree"
        out.append({"rows": n, "cells": cells,
                    "windowed_peak_MiB": round(peak_w / 2**20, 2), "windowed_s": round(tw, 2),
                    "incremental_peak_MiB": round(peak_i / 2**20, 2), "incremental_s": round(ti, 2),
                    "memory_ratio": round(peak_i / peak_w, 1), "outputs_identical": True})
        print(f"  E2 {out[-1]}", flush=True)
    return out


# --------------------------------------------------------------------------
SCENARIOS = [
    ("10 edits, same order", dict(updates=10)),
    ("100 mixed changes, same order", dict(updates=50, inserts=25, deletes=25)),
    ("100 mixed changes, re-exported (shuffled)", dict(updates=50, inserts=25, deletes=25, shuffle=True)),
    ("1,000 mixed changes, shuffled", dict(updates=500, inserts=250, deletes=250, shuffle=True)),
    ("identical rows, shuffled", dict(shuffle=True)),
    ("10% of rows edited", dict(updates_frac=0.10)),
    ("50% of rows edited (failure regime)", dict(updates_frac=0.50)),
]


def exp_end_to_end(n: int) -> list[dict]:
    """E3: bytes and simulated completion time across methods."""
    out = []
    base = make_table(n, seed=11)
    with tempfile.TemporaryDirectory() as d:
        a = os.path.join(d, "server.csv")
        write_csv(a, base)
        full = full_transfer_bytes(a)
        for name, spec in SCENARIOS:
            spec = dict(spec)
            if "updates_frac" in spec:
                spec["updates"] = int(spec.pop("updates_frac") * n)
            other = mutate(base, seed=12, **spec)
            b = os.path.join(d, "client.csv")
            write_csv(b, other)
            row = {"scenario": name, "rows": n, "server_csv_bytes": os.path.getsize(a)}
            row["gzip_full"] = {"bytes": full, "seconds": round(link_time(full, 1), 2)}
            rs = rsync_bytes(a, b)
            if rs:
                tot = rs["sent"] + rs["received"]
                row["rsync_z"] = {"bytes": tot, "seconds_est": round(link_time(tot, 2), 2)}
            for mode in ("stream", "paced"):
                c = Client(Source.open(b), ["id"], pacing=Pacing(mode=mode), salt=b"c" * 16)
                s = Server(Source.open(a), salt=b"s" * 16)
                st = simulate(c, s, rtt=RTT, bandwidth_bps=BW)
                rows = list(c.patched_rows())
                assert c.verify(rows), "patched result does not match server"
                row[f"rowsketch_{mode}"] = {
                    "bytes": st.total_bytes, "seconds": round(st.finish_time, 2),
                    "cells_used": c.result.cells_used, "fallback_full": c.result.fallback_full,
                    "server_scans": s.total_scans, "client_scans": c.total_scans,
                    "cpu_s": round(st.cpu_seconds, 1), "verified": True}
            fp = Fingerprinter(["id"], b"k" * 32)
            h = lambda r: fp.symbol(r) & ((1 << 64) - 1)
            for thr in (16384, 64):
                bst, _ = bisection_diff(base, other, "id", h, factor=32, threshold=thr,
                                        rtt=RTT, bandwidth_bps=BW)
                row[f"bisection_t{thr}"] = {"bytes": bst.total_bytes, "seconds": round(bst.finish_time, 2),
                                            "rounds": bst.rounds, "rows_downloaded": bst.rows_downloaded}
            out.append(row)
            print(f"  E3 {name}: rs-stream {row['rowsketch_stream']['bytes']}B "
                  f"rs-paced {row['rowsketch_paced']['bytes']}B gzip {full}B "
                  f"rsync {row.get('rsync_z', {}).get('bytes')}B "
                  f"bis16k {row['bisection_t16384']['bytes']}B bis64 {row['bisection_t64']['bytes']}B",
                  flush=True)
    return out


def exp_scaling(quick: bool) -> list[dict]:
    """E4: bytes at a fixed difference (100 changes) as the table grows."""
    out = []
    for n in ([5_000, 20_000] if quick else [10_000, 30_000, 100_000, 300_000]):
        base = make_table(n, seed=21)
        other = mutate(base, updates=50, inserts=25, deletes=25, shuffle=True, seed=22)
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.csv"), os.path.join(d, "b.csv")
            write_csv(a, base)
            write_csv(b, other)
            c = Client(Source.open(b), ["id"], pacing=Pacing(mode="paced"), salt=b"c" * 16)
            s = Server(Source.open(a), salt=b"s" * 16)
            st = simulate(c, s, rtt=RTT, bandwidth_bps=BW)
            rs = rsync_bytes(a, b) or {}
            out.append({"rows": n, "csv_bytes": os.path.getsize(a),
                        "rowsketch_paced_bytes": st.total_bytes,
                        "gzip_full_bytes": full_transfer_bytes(a),
                        "rsync_z_bytes": rs.get("sent", 0) + rs.get("received", 0),
                        "cpu_s": round(st.cpu_seconds, 1),
                        "us_per_row_per_scan": round(1e6 * st.cpu_seconds /
                                                     (n * (s.total_scans + c.total_scans)), 1)})
            print(f"  E4 {out[-1]}", flush=True)
    return out


# --------------------------------------------------------------------------
def fmt_kb(b):
    return f"{b / 1024:,.1f} KB" if b < 2**20 else f"{b / 2**20:,.2f} MB"


def write_markdown(res: dict, path: str) -> None:
    L = [f"# rowsketch benchmark results\n",
         f"Generated by `bench/run_bench.py{' --quick' if res['quick'] else ''}` on "
         f"{res['env']['platform']}, Python {res['env']['python']}, {res['env']['date']}.\n",
         f"Link model for times: {int(BW / 1e6)} Mbit/s, {int(RTT * 1000)} ms RTT. "
         "rowsketch and bisection times come from a discrete-event simulation of the "
         "actual message sequence; rsync time is an estimate (bytes/bandwidth + 2 RTT); "
         "gzip time is bytes/bandwidth + 1 RTT. CPU time is excluded from link times "
         "and reported separately.\n",
         "## E1: coded symbols needed per differing element\n",
         "| d | trials | mean cells/d | p95 cells/d |", "|---|---|---|---|"]
    L += [f"| {r['d']} | {r['trials']} | {r['mean_cells_per_diff']} | {r['p95']} |" for r in res["E1"]]
    L += ["\n## E2: encoder memory, windowed (this project) vs incremental (reference design)\n",
          "Producing the first 4,096 coded symbols from a streamed source. Outputs are asserted identical.\n",
          "| rows | windowed peak | windowed time | incremental peak | incremental time | memory ratio |",
          "|---|---|---|---|---|---|"]
    L += [f"| {r['rows']:,} | {r['windowed_peak_MiB']} MiB | {r['windowed_s']} s | "
          f"{r['incremental_peak_MiB']} MiB | {r['incremental_s']} s | {r['memory_ratio']}x |"
          for r in res["E2"]]
    L += ["\n## E3: end-to-end reconciliation, " + f"{res['E3'][0]['rows']:,} rows "
          f"({fmt_kb(res['E3'][0]['server_csv_bytes'])} CSV)\n",
          "Bytes on the wire (both directions) / link time. rowsketch results are verified "
          "against the server digest after patching.\n",
          "| scenario | rowsketch stream | rowsketch paced | gzip full | rsync -z | bisection t=16384 | bisection t=64 |",
          "|---|---|---|---|---|---|---|"]
    for r in res["E3"]:
        def cell(k, tkey="seconds"):
            v = r.get(k)
            if not v:
                return "n/a"
            extra = " (fallback)" if v.get("fallback_full") else ""
            extra += f", {v['rounds']} rnd" if "rounds" in v else ""
            return f"{fmt_kb(v['bytes'])} / {v.get(tkey, v.get('seconds_est'))} s{extra}"
        L.append(f"| {r['scenario']} | {cell('rowsketch_stream')} | {cell('rowsketch_paced')} | "
                 f"{cell('gzip_full')} | {cell('rsync_z', 'seconds_est')} | {cell('bisection_t16384')} | "
                 f"{cell('bisection_t64')} |")
    L += ["\nScans per side (rowsketch paced): " + ", ".join(
        f"{r['scenario']}: server {r['rowsketch_paced']['server_scans']}, client "
        f"{r['rowsketch_paced']['client_scans']}" for r in res["E3"]) + ".\n",
          "## E4: bytes at a fixed difference (100 changes, shuffled) as the table grows\n",
          "| rows | CSV size | rowsketch paced | gzip full | rsync -z | CPU (both sides) | µs/row/scan |",
          "|---|---|---|---|---|---|---|"]
    L += [f"| {r['rows']:,} | {fmt_kb(r['csv_bytes'])} | {fmt_kb(r['rowsketch_paced_bytes'])} | "
          f"{fmt_kb(r['gzip_full_bytes'])} | {fmt_kb(r['rsync_z_bytes'])} | {r['cpu_s']} s | "
          f"{r['us_per_row_per_scan']} |" for r in res["E4"]]
    with open(path, "w") as f:
        f.write("\n".join(L) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--rows", type=int, help="rows for E3 (default 100k, quick 10k)")
    args = ap.parse_args()
    res = {"quick": args.quick,
           "env": {"platform": platform.platform(), "python": platform.python_version(),
                   "machine": platform.machine(), "date": time.strftime("%Y-%m-%d")},
           "link": {"rtt_s": RTT, "bandwidth_bps": BW}}
    print("E1 overhead"); res["E1"] = exp_overhead(args.quick)
    print("E2 encoder memory"); res["E2"] = exp_encoder_memory(args.quick)
    print("E3 end-to-end"); res["E3"] = exp_end_to_end(args.rows or (10_000 if args.quick else 100_000))
    print("E4 scaling"); res["E4"] = exp_scaling(args.quick)
    os.makedirs(os.path.join(os.path.dirname(__file__), "results"), exist_ok=True)
    base = os.path.join(os.path.dirname(__file__), "results")
    with open(os.path.join(base, "results.json"), "w") as f:
        json.dump(res, f, indent=1)
    write_markdown(res, os.path.join(base, "RESULTS.md"))
    print("wrote bench/results/RESULTS.md")


if __name__ == "__main__":
    main()
