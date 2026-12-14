"""Sans-IO protocol state machines and a discrete-event link simulator.

Flow (client = the side that wants to learn/apply the difference):

  C -> S  HELLO_C  {key columns, client salt, pacing}
  S -> C  HELLO_S  {server salt, columns, size}   followed by CELLS ...
  C -> S  ACK      (paced mode only, one per CELLS frame)
  C -> S  STOP     {symbols wanted}   as soon as the peeling decoder finishes
  S -> C  ROWS     rows whose symbol was wanted (one extra scan on the server)

The session salt is BLAKE2b(client_salt || server_salt), so neither side alone
chooses the hash key.  Coded symbol 0 contains every row, so it doubles as an
order-independent digest used to verify a patched result.
"""
from __future__ import annotations

import hashlib
import heapq
import os
import time
from dataclasses import dataclass, field

from . import wire
from .riblt import Decoder, WindowedEncoder, estimate_difference, set_digest
from .rows import Fingerprinter, Source, symbols

PROTOCOL_VERSION = 1
CELL_WIRE_BYTES = 26      # ~16 sum + 8 checksum + ~2 varint count


def cell_cap(n_rows: int) -> int:
    """Hard limit on coded symbols per session (both sides agree on it)."""
    return 4 * n_rows + 1024


def session_salt(client_salt: bytes, server_salt: bytes) -> bytes:
    return hashlib.blake2b(client_salt + server_salt, digest_size=32,
                           person=b"rowsketch-salt").digest()


@dataclass
class Pacing:
    """How the server meters coded symbols.

    ``stream``: send continuously; the client's STOP ends it.  Minimises
    completion time; overshoot is about one bandwidth-delay product.
    ``paced``: at most ``window`` unacknowledged frames, frame size grows
    with what has been sent.  Minimises bytes; costs more round trips.
    """
    mode: str = "stream"
    window: int = 2
    min_chunk: int = 8
    max_chunk: int = 256

    def chunk(self, sent: int) -> int:
        if self.mode == "stream":
            return self.min_chunk * 4
        return max(self.min_chunk, min(self.max_chunk, sent // 2))


class ProtocolError(Exception):
    pass


class Server:
    def __init__(self, source: Source, first_window: int = 4096, growth: int = 4,
                 salt: bytes | None = None):
        self.source = source
        self.first_window = first_window
        self.growth = growth
        self._salt = salt or os.urandom(16)
        self.enc: WindowedEncoder | None = None
        self.fp: Fingerprinter | None = None
        self.pacing = Pacing()
        self.sent_cells = 0
        self.frames_sent = 0
        self.acks = 0
        self.cap = 0
        self.stopped = False
        self.done = False
        self.scans = 0

    # proactive sending (CELLS) -------------------------------------------
    def wants_to_send(self) -> bool:
        if self.enc is None or self.stopped or self.sent_cells >= self.cap:
            return False
        if self.pacing.mode == "stream":
            return True
        return self.frames_sent - self.acks < self.pacing.window

    def pump(self) -> bytes | None:
        if not self.wants_to_send():
            return None
        start = self.sent_cells
        if start == 0:
            # cell 0 holds every row, so its count is n: never send beyond ~4n
            self.cap = cell_cap(self.enc.cell(0)[2])
        n = min(self.pacing.chunk(start), self.cap - start)
        cells = [self.enc.cell(i) for i in range(start, start + n)]
        self.sent_cells += n
        self.frames_sent += 1
        return wire.frame(wire.CELLS, wire.enc_cells(start, cells))

    # reactive ---------------------------------------------------------------
    def handle(self, buf: bytes) -> list[bytes]:
        mtype, payload = wire.unframe(buf)
        if mtype == wire.HELLO_C:
            h = wire.dec_json(payload)
            if h.get("v") != PROTOCOL_VERSION:
                return [wire.frame(wire.ERR, b"protocol version mismatch")]
            csalt = bytes.fromhex(h["salt"])
            if len(csalt) != 16:
                return [wire.frame(wire.ERR, b"bad salt")]
            self.fp = Fingerprinter(h["key"], session_salt(csalt, self._salt))
            p = h.get("pacing", {})
            self.pacing = Pacing(mode=p.get("mode", "stream"),
                                 window=max(1, int(p.get("window", 2))))
            self.enc = WindowedEncoder(lambda: symbols(self.source, self.fp),
                                       self.first_window, self.growth)
            self.cap = 1        # real cap is set from cell 0 on the first pump
            return [wire.frame(wire.HELLO_S, wire.enc_json({
                "v": PROTOCOL_VERSION, "salt": self._salt.hex(),
                "columns": self.source.columns(), "size": self.source.size_bytes()}))]
        if mtype == wire.ACK:
            self.acks += 1
            return []
        if mtype == wire.STOP:
            if self.fp is None:
                raise ProtocolError("STOP before HELLO")
            self.stopped = True
            want, full = wire.dec_stop(payload)
            want_set = set(want)
            rows = []
            if full or want_set:            # nothing wanted: skip the scan
                self.scans += 1
                for r in self.source.rows():
                    if full or self.fp.symbol(r) in want_set:
                        rows.append(r)
            self.done = True
            return [wire.frame(wire.ROWS, wire.enc_rows(rows))]
        if mtype == wire.ERR:
            raise ProtocolError(payload.decode(errors="replace"))
        raise ProtocolError(f"unexpected {wire.NAMES.get(mtype, mtype)}")

    @property
    def total_scans(self) -> int:
        return (self.enc.scans if self.enc else 0) + self.scans


@dataclass
class DiffResult:
    inserted: list[dict] = field(default_factory=list)   # rows only on server
    updated: list[tuple[dict, dict]] = field(default_factory=list)  # (local, server)
    deleted: list[dict] = field(default_factory=list)    # rows only on client
    fallback_full: bool = False
    cells_used: int = 0
    server_rows: int = 0
    server_columns: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {"inserted": len(self.inserted), "updated": len(self.updated),
                "deleted": len(self.deleted), "fallback_full": self.fallback_full,
                "cells_used": self.cells_used, "server_rows": self.server_rows}


class Client:
    def __init__(self, source: Source, key_cols: list[str], pacing: Pacing | None = None,
                 first_window: int = 4096, growth: int = 4,
                 max_cells: int | None = None, fetch_rows: bool = True,
                 salt: bytes | None = None):
        self.source = source
        self.key_cols = list(key_cols)
        self.pacing = pacing or Pacing()
        self.first_window = first_window
        self.growth = growth
        self.max_cells = max_cells
        self.fetch_rows = fetch_rows
        self._salt = salt or os.urandom(16)
        self.fp: Fingerprinter | None = None
        self.enc: WindowedEncoder | None = None
        self.dec = Decoder()
        self.server_cell0: tuple[int, int, int] | None = None
        self.stop_sent = False
        self.done = False
        self.result = DiffResult()
        self.cells_received = 0
        self.scans = 0
        self.columns: list[str] = []
        self._server_size = 0
        self._limit: int | None = None
        self._raw_counts: list[int] = []
        self.estimated_difference: float | None = None

    def start(self) -> list[bytes]:
        return [wire.frame(wire.HELLO_C, wire.enc_json({
            "v": PROTOCOL_VERSION, "key": self.key_cols, "salt": self._salt.hex(),
            "pacing": {"mode": self.pacing.mode, "window": self.pacing.window}}))]

    def handle(self, buf: bytes) -> list[bytes]:
        mtype, payload = wire.unframe(buf)
        if mtype == wire.HELLO_S:
            h = wire.dec_json(payload)
            ssalt = bytes.fromhex(h["salt"])
            if len(ssalt) != 16:
                raise ProtocolError("bad server salt")
            self.fp = Fingerprinter(self.key_cols, session_salt(self._salt, ssalt))
            self.columns = h["columns"]
            self._server_size = int(h.get("size", 0))
            self.enc = WindowedEncoder(lambda: symbols(self.source, self.fp),
                                       self.first_window, self.growth)
            return []
        if mtype == wire.CELLS:
            if self.enc is None:
                raise ProtocolError("CELLS before HELLO")
            start, cells = wire.dec_cells(payload)
            self.cells_received += len(cells)
            if self.stop_sent:
                return []                       # overshoot already in flight
            if start != len(self.dec):
                raise ProtocolError("CELLS out of order")
            for cell in cells:
                if self.server_cell0 is None:
                    self.server_cell0 = cell
                    self.result.server_rows = cell[2]
                    # Give up on reconciliation once the sketch alone would cost
                    # about as much as shipping the (compressed) table.
                    auto = max(256, self._server_size // (3 * CELL_WIRE_BYTES))
                    self._limit = min(cell_cap(cell[2]), auto,
                                      self.max_cells if self.max_cells else 1 << 62)
                local = self.enc.cell(len(self.dec))
                self._raw_counts.append(cell[2] - local[2])
                if self.dec.add(cell, local):
                    return [self._stop(full=False)]
                k = len(self.dec)
                if k >= self._limit:
                    return [self._stop(full=True)]
                if k >= 64 and k & (k - 1) == 0:
                    # Early exit: if the difference looks far beyond budget,
                    # stop paying for coded symbols and fetch everything.
                    self.estimated_difference = estimate_difference(self._raw_counts)
                    if 1.4 * self.estimated_difference > self._limit:
                        return [self._stop(full=True)]
            return [wire.frame(wire.ACK)] if self.pacing.mode == "paced" else []
        if mtype == wire.ROWS:
            self._finish(wire.dec_rows(payload))
            return []
        if mtype == wire.ERR:
            raise ProtocolError(payload.decode(errors="replace"))
        raise ProtocolError(f"unexpected {wire.NAMES.get(mtype, mtype)}")

    def _stop(self, full: bool) -> bytes:
        self.stop_sent = True
        self.result.cells_used = len(self.dec)
        self.result.fallback_full = full
        want = [] if full or not self.fetch_rows else list(self.dec.remote_only)
        return wire.frame(wire.STOP, wire.enc_stop(want, full))

    def _finish(self, server_rows: list[dict]) -> None:
        res = self.result
        res.server_columns = self.columns
        kmask = ((1 << 64) - 1) << 64
        if res.fallback_full:
            # Every server row was shipped: derive the difference directly.
            self._full_rows = server_rows
            server_syms = {self.fp.symbol(r): r for r in server_rows}
            local_syms = {self.fp.symbol(r) for r in self.source.rows()}
            self.scans += 1
            self.dec.remote_only = [s for s in server_syms if s not in local_syms]
            self.dec.local_only = [s for s in local_syms if s not in server_syms]
            server_rows = [server_syms[s] for s in self.dec.remote_only]
        remote_by_key = {}
        for r in server_rows:
            remote_by_key[self.fp.symbol(r) & kmask] = r
        local_only = set(self.dec.local_only)
        remote_keys = {s & kmask for s in self.dec.remote_only}
        if local_only:                      # only scan if some local row is stale
            self.scans += 1
            for r in self.source.rows():
                s = self.fp.symbol(r)
                if s in local_only:
                    k = s & kmask
                    if k in remote_keys:
                        res.updated.append((r, remote_by_key.get(k)))
                    else:
                        res.deleted.append(r)
        local_keys = {s & kmask for s in local_only}
        res.inserted = [r for k, r in remote_by_key.items() if k not in local_keys]
        self.done = True

    # applying -----------------------------------------------------------
    def patched_rows(self):
        """Yield the server's row set: local rows minus stale ones, plus fetched rows."""
        if not self.done:
            raise ProtocolError("session not finished")
        if self.result.fallback_full:
            yield from self._full_rows
            return
        if not self.fetch_rows:
            raise ProtocolError("rows were not fetched (fetch_rows=False)")
        drop = set(self.dec.local_only)
        self.scans += 1
        for r in self.source.rows():
            if self.fp.symbol(r) not in drop:
                yield r
        yield from self.result.inserted
        for _, new in self.result.updated:
            yield new

    def verify(self, rows) -> bool:
        """True iff ``rows`` hash to exactly the server's set digest (cell 0)."""
        return set_digest(self.fp.symbol(r) for r in rows) == self.server_cell0

    @property
    def total_scans(self) -> int:
        return (self.enc.scans if self.enc else 0) + self.scans


# ---------------------------------------------------------------------------
@dataclass
class LinkStats:
    bytes_c2s: int = 0
    bytes_s2c: int = 0
    frames_c2s: int = 0
    frames_s2c: int = 0
    finish_time: float = 0.0   # simulated seconds until the client is done
    cpu_seconds: float = 0.0

    @property
    def total_bytes(self) -> int:
        return self.bytes_c2s + self.bytes_s2c


def simulate(client: Client, server: Server, rtt: float = 0.1,
             bandwidth_bps: float = 1e6) -> LinkStats:
    """Run a session in-process over a simulated full-duplex link.

    Each direction is a FIFO pipe with serialisation delay len*8/bandwidth
    and one-way latency rtt/2.  CPU time is measured but not added to the
    simulated clock, so ``finish_time`` isolates network cost.
    """
    st = LinkStats()
    events: list = []
    seq = 0
    link_free = {"c2s": 0.0, "s2c": 0.0}
    wake_pending = False
    t0 = time.perf_counter()

    def send(now: float, direction: str, buf: bytes) -> None:
        nonlocal seq
        start = max(now, link_free[direction])
        link_free[direction] = start + len(buf) * 8 / bandwidth_bps
        if direction == "c2s":
            st.bytes_c2s += len(buf)
            st.frames_c2s += 1
        else:
            st.bytes_s2c += len(buf)
            st.frames_s2c += 1
        seq += 1
        heapq.heappush(events, (link_free[direction] + rtt / 2, seq, direction, buf))

    def maybe_wake(now: float) -> None:
        nonlocal seq, wake_pending
        if not wake_pending and server.wants_to_send():
            wake_pending = True
            seq += 1
            heapq.heappush(events, (max(now, link_free["s2c"]), seq, "wake", None))

    for m in client.start():
        send(0.0, "c2s", m)
    while events and not client.done:
        now, _, kind, buf = heapq.heappop(events)
        if kind == "wake":
            wake_pending = False
            m = server.pump()
            if m is not None:
                send(now, "s2c", m)
        elif kind == "c2s":
            for m in server.handle(buf):
                send(now, "s2c", m)
        else:
            for m in client.handle(buf):
                send(now, "c2s", m)
        maybe_wake(now)
        st.finish_time = now
    if not client.done:
        raise ProtocolError("session ended before completion")
    st.cpu_seconds = time.perf_counter() - t0
    return st
