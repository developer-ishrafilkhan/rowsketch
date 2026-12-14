"""Rateless IBLT coding with a *stateless, windowed* encoder.

The coded-symbol mapping follows Yang, Gilad & Alizadeh, "Practical Rateless
Set Reconciliation" (SIGCOMM 2024) and their MIT-licensed Go reference
(github.com/yangl1996/riblt): source symbol ``s`` lands in coded symbol ``i``
with probability ~ 1/(1 + i/2), and the index sequence of ``s`` depends only
on a seed derived from ``s``.

What is different here (and the point of this project) is *how the encoder is
driven*.  The reference encoder is incremental: it keeps a priority queue with
mapping state for every source symbol, so memory is O(N) in the number of
rows.  Because a symbol's index sequence is a pure function of the symbol,
any window ``[lo, hi)`` of coded symbols can instead be produced by one
sequential pass over the data that keeps **no per-row state**: memory is
O(hi - lo) and the per-row cost is the number of indices below ``hi``
(about 2 ln(hi) PRNG steps).  The rateless prefix property is preserved, so
the sender can compute a generous window in one scan and transmit only the
prefix the receiver needs.

Symbols are 128-bit Python ints: ``key_hash << 64 | row_hash``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

MASK64 = (1 << 64) - 1
_MULT = 0xDA942042E4DD58B5          # PRNG multiplier from the riblt reference
_TWO32 = 4294967296.0
_GOLDEN = 0x9E3779B97F4A7C15


def _mix64(x: int) -> int:
    """splitmix64 finaliser: a bijective 64-bit avalanche mix."""
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & MASK64
    return x ^ (x >> 31)


def checksum(sym: int) -> int:
    """64-bit checksum of a 128-bit symbol (purity test + mapping seed).

    The symbol halves are already keyed BLAKE2b outputs, so an unkeyed
    mix is enough here: an attacker who does not know the session salt
    cannot choose symbol values.
    """
    return _mix64((sym & MASK64) ^ _mix64(((sym >> 64) ^ _GOLDEN) & MASK64))


def _step(idx: int, prng: int) -> tuple[int, int]:
    """Advance the index generator.  Returns (next_idx, next_prng)."""
    prng = (prng * _MULT) & MASK64
    gap = math.ceil((idx + 1.5) * (_TWO32 / math.sqrt(prng + 1.0) - 1.0))
    # Hardening vs. the reference: when float(prng)+1 rounds to 2**64 the gap
    # is 0 (probability ~2**-54 per step), which would map a symbol to the same
    # cell twice and silently cancel it under XOR.
    return idx + (gap if gap > 0 else 1), prng


def indices_below(sym: int, hi: int) -> list[int]:
    """All coded-symbol indices < hi that ``sym`` maps to (for tests/tools)."""
    out = []
    prng = checksum(sym)
    idx = 0
    while idx < hi:
        out.append(idx)
        idx, prng = _step(idx, prng)
    return out


@dataclass
class Window:
    """Coded symbols ``lo .. lo+len-1``: XOR of symbols, XOR of checksums, count."""
    lo: int
    sums: list[int]
    chks: list[int]
    cnts: list[int]

    @property
    def hi(self) -> int:
        return self.lo + len(self.sums)

    def __len__(self) -> int:
        return len(self.sums)


def encode_window(symbols: Iterable[int], lo: int, hi: int) -> Window:
    """One streaming pass, O(hi-lo) memory, no per-symbol state retained."""
    if not 0 <= lo < hi:
        raise ValueError("need 0 <= lo < hi")
    width = hi - lo
    sums = [0] * width
    chks = [0] * width
    cnts = [0] * width
    sqrt = math.sqrt
    ceil = math.ceil
    for s in symbols:
        c = checksum(s)
        prng = c
        idx = 0
        while idx < hi:
            if idx >= lo:
                j = idx - lo
                sums[j] ^= s
                chks[j] ^= c
                cnts[j] += 1
            prng = (prng * _MULT) & MASK64
            gap = ceil((idx + 1.5) * (_TWO32 / sqrt(prng + 1.0) - 1.0))
            idx += gap if gap > 0 else 1
    return Window(lo, sums, chks, cnts)


class WindowedEncoder:
    """Serves coded symbol ``i`` on demand, rescanning in geometric windows.

    ``scan`` is a zero-argument callable returning a fresh iterator of
    symbols (one call == one sequential pass over the data).  The first
    window is ``[0, first)``, then each window is ``growth`` times larger.
    ``scans`` counts the passes made, which is the cost that matters for
    large tables.
    """

    def __init__(self, scan, first: int = 4096, growth: int = 4):
        if first < 1 or growth < 2:
            raise ValueError("first >= 1 and growth >= 2 required")
        self._scan = scan
        self._first = first
        self._growth = growth
        self._win: Window | None = None
        self.scans = 0

    def _window_for(self, i: int) -> tuple[int, int]:
        lo, hi = 0, self._first
        while i >= hi:
            lo, hi = hi, hi * self._growth
        return lo, hi

    def cell(self, i: int) -> tuple[int, int, int]:
        w = self._win
        if w is None or not (w.lo <= i < w.hi):
            lo, hi = self._window_for(i)
            self.scans += 1
            w = self._win = encode_window(self._scan(), lo, hi)
        j = i - w.lo
        return w.sums[j], w.chks[j], w.cnts[j]


@dataclass
class Decoder:
    """Incremental peeling decoder for the difference ``remote - local``.

    Feed coded symbols in index order with :meth:`add`.  ``remote_only`` holds
    symbols the sender has and the receiver lacks; ``local_only`` the reverse.
    """
    sums: list[int] = field(default_factory=list)
    chks: list[int] = field(default_factory=list)
    cnts: list[int] = field(default_factory=list)
    remote_only: list[int] = field(default_factory=list)
    local_only: list[int] = field(default_factory=list)
    _pending: dict = field(default_factory=dict)   # index -> [(sym, chk, sign, idx, prng)]
    _queue: list = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.sums)

    @property
    def decoded(self) -> bool:
        return bool(self.sums) and self.cnts[0] == 0 and self.sums[0] == 0 and self.chks[0] == 0

    def _maybe_pure(self, i: int) -> None:
        n = self.cnts[i]
        if (n == 1 or n == -1) and self.chks[i] == checksum(self.sums[i]):
            self._queue.append(i)

    def add(self, remote: tuple[int, int, int], local: tuple[int, int, int]) -> bool:
        i = len(self.sums)
        self.sums.append(remote[0] ^ local[0])
        self.chks.append(remote[1] ^ local[1])
        self.cnts.append(remote[2] - local[2])
        for sym, chk, sign, idx, prng in self._pending.pop(i, ()):
            self._apply(i, sym, chk, sign)
            self._defer(sym, chk, sign, *_step(idx, prng))
        self._maybe_pure(i)
        self._peel()
        return self.decoded

    def _apply(self, i: int, sym: int, chk: int, sign: int) -> None:
        self.sums[i] ^= sym
        self.chks[i] ^= chk
        self.cnts[i] -= sign

    def _defer(self, sym, chk, sign, idx, prng) -> None:
        self._pending.setdefault(idx, []).append((sym, chk, sign, idx, prng))

    def _peel(self) -> None:
        q = self._queue
        n_cells = len(self.sums)
        while q:
            i = q.pop()
            sign = self.cnts[i]
            if sign not in (1, -1):
                continue
            sym = self.sums[i]
            chk = self.chks[i]
            if chk != checksum(sym):
                continue
            (self.remote_only if sign == 1 else self.local_only).append(sym)
            prng = chk
            idx = 0
            while idx < n_cells:
                self._apply(idx, sym, chk, sign)
                if idx != i:
                    self._maybe_pure(idx)
                idx, prng = _step(idx, prng)
            self._defer(sym, chk, sign, idx, prng)


def set_digest(symbols: Iterable[int]) -> tuple[int, int, int]:
    """Coded symbol 0 (every symbol maps there): an order-free digest of a set."""
    s = c = n = 0
    for x in symbols:
        s ^= x
        c ^= checksum(x)
        n += 1
    return s, c, n


def estimate_difference(raw_counts: list[int]) -> float:
    """Estimate |A xor B| from the first k *unpeeled* difference counts.

    Each differing element adds +1 (remote) or -1 (local) to cell i with
    probability p_i = 1/(1+i/2).  Cell 0 holds the net D = r - l exactly, so
    E[c_i] = D p_i and Var[c_i] = (r + l) p_i (1 - p_i).  The residual
    variance over cells 1..k-1 therefore estimates d = r + l.  The idea that
    IBLT count fields carry an in-band estimate of d comes from Wu et al.,
    "IBLTs Measure Before They Decode" (arXiv:2608.26537); this is the
    residual-variance form for the rateless mapping.
    """
    if not raw_counts:
        return 0.0
    net = raw_counts[0]
    num = den = 0.0
    for i in range(1, len(raw_counts)):
        p = 1.0 / (1.0 + i / 2.0)
        num += (raw_counts[i] - net * p) ** 2
        den += p * (1.0 - p)
    return max(float(abs(net)), num / den if den else 0.0)
