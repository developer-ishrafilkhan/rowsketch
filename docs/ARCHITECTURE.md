# Architecture

```
            server (authoritative copy)                     client (drifted copy)
  ┌───────────────────────────────────────┐      ┌───────────────────────────────────────┐
  │ Source (CSV / JSONL / SQLite)         │      │ Source                                │
  │   │ rows() — one sequential scan      │      │   │                                   │
  │ Fingerprinter: H(key)‖H(row), salted  │      │ Fingerprinter (same session salt)     │
  │   │ 128-bit symbols                   │      │   │                                   │
  │ WindowedEncoder ── cells [lo,hi) ─────┼─────►│ Decoder ◄── local WindowedEncoder     │
  │   (no per-row state, rescans on       │CELLS │   peeling; remote_only / local_only   │
  │    window growth)                     │◄─────┤ STOP{wanted symbols}  (or full=1)     │
  │ second scan: rows with wanted symbols │ROWS  │ classify ins/upd/del, patch, verify   │
  └───────────────────────────────────────┘─────►└───────────────────────────────────────┘
```

## Modules

| Module | Responsibility |
|---|---|
| `rowsketch/riblt.py` | Coding layer: index mapping (`_step`), `encode_window` (stateless), `WindowedEncoder` (geometric re-scan), incremental peeling `Decoder`, `set_digest`, `estimate_difference`. No I/O. |
| `rowsketch/rows.py` | Sources (CSV, JSONL, SQLite read-only), value normalisation, canonical encoding (column order independent), keyed `Fingerprinter`, `write_rows`. |
| `rowsketch/wire.py` | Framing and payload codecs. All decoders raise `ValueError` on malformed input; zlib output is size-bounded. |
| `rowsketch/session.py` | Sans-IO `Server` and `Client` state machines, `Pacing`, fallback policy, `simulate()` discrete-event link model. |
| `rowsketch/net.py` | TCP transport for the same state machines. |
| `rowsketch/cli.py` | `serve`, `pull`, `diff`, `sketch`, `check`, `demo`. |
| `rowsketch/baselines.py` | Bisection (data-diff style), reference-style incremental encoder, gzip, real rsync. |
| `rowsketch/synth.py` | Seeded synthetic tables and drift mutations. |

## The coding layer

A symbol `s` is mapped to coded-symbol indices `0 = i0 < i1 < i2 < …` by a
generator seeded with `checksum(s)`:

```
prng ← prng · 0xda942042e4dd58b5  (mod 2^64)
i    ← i + max(1, ⌈(i + 1.5) · (2^32 / √(prng+1) − 1)⌉)
```

So index `i` is hit with probability ≈ `1/(1+i/2)` (Yang et al. 2024). Coded
symbol `i` stores `(XOR of symbols, XOR of checksums, count)`.

**Windowed encoding.** For a window `[lo, hi)` the encoder streams rows once.
For each symbol it walks the generator from 0 until the index reaches `hi`, and
adds the symbol to every cell inside the window. Per-row work is the number of
indices below `hi`, which is ≈ 2·ln(hi). Memory is 3·(hi − lo) integers. Nothing
about a row survives the loop. Windows follow `[0,W)`, `[W,4W)`, `[4W,16W)`, …
so the number of scans is `1 + ⌈log₄(cells_needed / W)⌉`.

**Decoding** is the peeling decoder of the reference, made incremental. A
recovered symbol is applied to all existing cells it maps to. Its generator
state is parked under its next index, and it is applied automatically when that
cell arrives. Decoding is complete when cell 0 (which contains every symbol) is
empty.

## Protocol state machines

Both sides are sans-IO: `handle(frame) -> [frames]`, plus `Server.pump()` for
proactive sending. The same objects run under `simulate()` (benchmarks) and
`net.py` (TCP), so the bytes measured are the bytes sent.

Client policy:
- `limit = min(4n + 1024, server_size / (3·26), --max-cells)` coded symbols.
  The 26 is the approximate wire size of one cell.
- At 64, 128, 256, … cells, if `1.4 · estimate_difference(...) > limit`, send
  `STOP{full}` to fall back to a full transfer.
- On decode: `STOP{remote_only symbols}`. The server rescans and returns only
  those rows.
- Patch = local rows whose symbol is not in `local_only`, plus fetched rows.
  `verify()` recomputes cell 0 over the patched rows and compares it with the
  server's cell 0.

## Complexity

| | rowsketch | reference incremental riblt | bisection (factor f) |
|---|---|---|---|
| Communication | ≈1.35–1.5·d cells (26 B) + changed rows | same | O(d·log_f n) checksums + leaf segments |
| Round trips | 1 (stream) + 1 fetch | same | log_f(n) + leaf downloads |
| Encoder memory | O(window) | O(N) | O(1) in DB |
| Scans per side | 1 + ⌈log₄(1.4·d / W)⌉ (+1 to fetch/patch) | 1 | one per level (in DB) |
