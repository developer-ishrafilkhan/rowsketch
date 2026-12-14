"""Baselines rowsketch is measured against.

* ``bisection_diff`` -- the checksum-bisection algorithm of data-diff /
  reladiff (key-range segments, recurse into mismatching ones, download
  segments below a threshold).  It is modelled *generously*: SQL/driver
  overhead is not counted and every level is assumed to run fully in
  parallel, so one level costs exactly one round trip.
* ``IncrementalEncoder`` -- the encoder design of the riblt reference
  implementation: a priority queue holding mapping state for every source
  symbol, producing coded symbols one at a time.
* ``full_transfer_bytes`` / ``rsync_bytes`` -- ship everything (gzip), or
  run the real rsync binary in delta mode.
"""
from __future__ import annotations

import gzip
import heapq
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

from . import wire
from .riblt import MASK64, _step, checksum


# -- data-diff style bisection ------------------------------------------------
@dataclass
class BisectionStats:
    rounds: int = 0
    bytes_c2s: int = 0
    bytes_s2c: int = 0
    rows_downloaded: int = 0
    finish_time: float = 0.0

    @property
    def total_bytes(self) -> int:
        return self.bytes_c2s + self.bytes_s2c


def _seg_stats(sorted_items, lo, hi):
    """(count, xor-of-rowhash) for keys in [lo, hi) -- what a DB would compute."""
    import bisect
    keys = sorted_items[0]
    a = bisect.bisect_left(keys, lo)
    b = bisect.bisect_left(keys, hi)
    h = 0
    for x in sorted_items[1][a:b]:
        h ^= x
    return b - a, h, a, b


def bisection_diff(server_rows: list[dict], client_rows: list[dict], key: str,
                   row_hash, factor: int = 32, threshold: int = 16384,
                   rtt: float = 0.1, bandwidth_bps: float = 1e6) -> tuple[BisectionStats, set]:
    """Returns stats and the set of keys found to differ.

    ``row_hash(row) -> int``; keys must be integers (as data-diff requires
    for numeric key-range splitting).  Defaults mirror data-diff
    (bisection_factor=32, bisection_threshold=16384).
    """
    def prep(rows):
        items = sorted((int(r[key]), row_hash(r), r) for r in rows)
        return [k for k, _, _ in items], [h for _, h, _ in items], [r for _, _, r in items]

    S, C = prep(server_rows), prep(client_rows)
    st = BisectionStats()
    t = 0.0

    def round_trip(c2s: int, s2c: int) -> None:
        nonlocal t
        st.rounds += 1
        st.bytes_c2s += c2s
        st.bytes_s2c += s2c
        t += rtt + (c2s + s2c) * 8 / bandwidth_bps

    # round 1: min/max/count of the key on the server
    round_trip(64, 64)
    lo = min(S[0][:1] + C[0][:1], default=0)
    hi = max(S[0][-1:] + C[0][-1:], default=0) + 1
    frontier = [(lo, hi)]
    diff_keys: set = set()
    while frontier:
        req = resp = 0
        downloads = []
        nxt = []
        for a, b in frontier:
            step = max(1, -(-(b - a) // factor))
            segs = [(x, min(x + step, b)) for x in range(a, b, step)]
            req += 8 * (len(segs) + 1) + 32          # boundaries + query text
            resp += 16 * len(segs)                   # count + checksum each
            for sa, sb in segs:
                sc, sh, si, sj = _seg_stats(S, sa, sb)
                cc, ch, ci, cj = _seg_stats(C, sa, sb)
                if (sc, sh) == (cc, ch):
                    continue
                if max(sc, cc) <= threshold or sb - sa <= 1:
                    downloads.append((si, sj, ci, cj))
                else:
                    nxt.append((sa, sb))
        round_trip(req, resp)
        if downloads:
            rows = []
            for si, sj, ci, cj in downloads:
                rows.extend(S[2][si:sj])
                srv = {(k, h) for k, h in zip(S[0][si:sj], S[1][si:sj])}
                cli = {(k, h) for k, h in zip(C[0][ci:cj], C[1][ci:cj])}
                diff_keys |= {k for k, _ in srv ^ cli}
            st.rows_downloaded += len(rows)
            round_trip(16 * len(downloads) + 32, len(wire.enc_rows(rows)))
        frontier = nxt
    st.finish_time = t
    return st, diff_keys


# -- reference-style incremental encoder ---------------------------------------
class IncrementalEncoder:
    """riblt-reference design: O(N) mapping state in a heap, cells on demand."""

    def __init__(self, symbols):
        self.heap = []
        for s in symbols:
            c = checksum(s)
            self.heap.append((0, s, c, c))
        heapq.heapify(self.heap)
        self.next = 0

    def produce(self) -> tuple[int, int, int]:
        i = self.next
        s_acc = c_acc = n = 0
        heap = self.heap
        while heap and heap[0][0] == i:
            _, s, c, prng = heap[0]
            s_acc ^= s
            c_acc ^= c
            n += 1
            nidx, nprng = _step(i, prng)
            heapq.heapreplace(heap, (nidx, s, c, nprng))
        self.next += 1
        return s_acc, c_acc & MASK64, n


# -- whole-file baselines -------------------------------------------------------
def full_transfer_bytes(path: str) -> int:
    with open(path, "rb") as f:
        return len(gzip.compress(f.read(), 6))


def rsync_bytes(server_path: str, client_path: str, compress: bool = True) -> dict | None:
    """Run real rsync in delta mode (client copy -> server copy).  None if absent."""
    exe = shutil.which("rsync")
    if not exe:
        return None
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "src")
        dst = os.path.join(d, "dst")
        os.mkdir(src)
        os.mkdir(dst)
        shutil.copyfile(server_path, os.path.join(src, "t.csv"))
        shutil.copyfile(client_path, os.path.join(dst, "t.csv"))
        args = [exe, "--no-whole-file", "--stats", "-I"] + (["-z"] if compress else [])
        out = subprocess.run(args + [os.path.join(src, "t.csv"), os.path.join(dst, "t.csv")],
                             capture_output=True, text=True, check=True).stdout

        def grab(label):
            m = re.search(label + r":\s*([\d,]+)", out)
            return int(m.group(1).replace(",", "")) if m else 0
        return {"sent": grab("Total bytes sent"), "received": grab("Total bytes received"),
                "literal": grab("Literal data"), "matched": grab("Matched data")}
