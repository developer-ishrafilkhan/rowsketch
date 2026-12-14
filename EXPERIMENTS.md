# Experiments

Reproduce everything with:

```sh
python3 -m unittest discover -s tests     # 39 tests, ~6 s
python3 bench/run_bench.py                # E1–E4, ~15 min (use --quick for ~1 min)
python3 bench/false_fallback.py           # E5, ~2 min
```

Machine for the numbers below: Apple Silicon Mac (arm64, macOS 14), CPython
3.15.2, single thread. Raw output: `bench/results/results.json`,
`bench/results/false_fallback.json`. Generated tables: `bench/results/RESULTS.md`.

## Setup and threats to validity
- **Data:** synthetic, seeded (`rowsketch/synth.py`): 7 columns, ~70 bytes per
  row of CSV, integer keys. Real tables have other value distributions.
  Row-level hashing makes the *sketch* insensitive to content, but the
  row-payload and gzip numbers depend on it.
- **Link:** 1 Mbit/s, 100 ms RTT, simulated by replaying the protocol's actual
  frame sequence through a FIFO serialisation-plus-latency model
  (`session.simulate`). TCP effects (slow start, loss) are not modelled. rsync
  time is *estimated* as bytes/bandwidth + 2 RTT. Its bytes are real
  (`rsync --no-whole-file -z --stats`, rsync 2.6.9).
- **Bisection baseline** is *favoured*: no SQL or driver overhead, and every
  level costs exactly one round trip. Defaults follow data-diff (factor 32,
  threshold 16,384); a tuned threshold of 64 is also shown.
- **CPU time is excluded from link times** and reported separately. In pure
  Python it is the dominant cost for large tables (E4).
- Salts are fixed in benchmarks for determinism. With random salts (real use)
  byte counts vary by a few percent run to run.

## E1: communication overhead of the code (hypothesis (c))
Coded symbols needed to decode a random difference of size d (1,000 common
elements). Every trial is asserted to recover the exact difference.

| d | trials | mean cells/d | p95 |
|---|---|---|---|
| 1 | 40 | 1.00 | 1.00 |
| 5 | 40 | 1.96 | 3.80 |
| 10 | 40 | 1.79 | 2.60 |
| 50 | 40 | 1.48 | 1.76 |
| 100 | 40 | 1.46 | 1.63 |
| 500 | 10 | 1.37 | 1.45 |
| 1,000 | 10 | 1.36 | 1.41 |
| 5,000 | 4 | 1.37 | 1.39 |

**Result: supported.** Overhead converges to ≈1.37, matching the published
≈1.35 asymptote. Below d≈20 the per-element overhead is higher, but in absolute
terms it is only a few cells. (Criterion was ≤1.6 for d ≥ 50: met.)

## E2: stateless windowed vs incremental encoder (hypotheses (a), (b))
Produce the first 4,096 coded symbols from a *streamed* source (the data itself
is not held in memory). Peak Python heap via `tracemalloc`. Outputs are asserted
identical cell by cell.

| rows | windowed peak | windowed time | incremental peak | incremental time | ratio |
|---|---|---|---|---|---|
| 10,000 | 0.41 MiB | 0.9 s | 2.87 MiB | 0.9 s | 7× |
| 100,000 | 0.42 MiB | 9.1 s | 22.97 MiB | 10.9 s | 55× |
| 300,000 | 0.43 MiB | 28.2 s | 68.13 MiB | 44.5 s | 159× |

**Result: supported.** Outputs are bit-identical (also covered by a unit test
with growth=2 windows crossing several re-scans). Windowed memory is flat in N;
incremental grows linearly (~230 B per row in CPython). The windowed encoder is
also not slower here. The price is *re-scans* when the difference outgrows the
window: 1 + ⌈log₄(1.4·d / 4096)⌉ scans per side.

## E3: end-to-end against baselines (hypothesis (d))
100,000 rows (6.7 MB CSV). Bytes in both directions / simulated link time.
Every rowsketch run is verified against the server digest after patching.

| scenario | rowsketch stream | rowsketch paced | gzip full | rsync -z | bisection t=16384 | bisection t=64 |
|---|---|---|---|---|---|---|
| 10 edits, same order | 15.7 KB / 0.23 s | **2.3 KB** / 0.31 s | 2.05 MB / 17.3 s | 23.9 KB / 0.4 s | 702 KB / 6.1 s, 3 rnd | 15.9 KB / 0.63 s, 5 rnd |
| 100 mixed, same order | 23.6 KB / 0.28 s | **14.3 KB** / 0.67 s | 2.05 MB / 17.3 s | 77.9 KB / 0.84 s | 2.28 MB / 19.4 s | 81.5 KB / 1.17 s |
| 100 mixed, shuffled | 23.6 KB / 0.28 s | **14.3 KB** / 0.67 s | 2.05 MB / 17.3 s | 2.07 MB / 17.6 s | 2.28 MB / 19.4 s | 81.5 KB / 1.17 s |
| 1,000 mixed, shuffled | 110 KB / 0.91 s | **93.5 KB** / 1.5 s | 2.05 MB / 17.3 s | 2.07 MB / 17.6 s | 2.43 MB / 20.7 s | 448 KB / 4.2 s |
| identical, shuffled | 13.4 KB / 0.21 s | **0.7 KB** / 0.2 s | 2.05 MB / 17.3 s | 2.07 MB / 17.6 s | 0.9 KB / 0.21 s | 0.9 KB / 0.21 s |
| 10% edited | 1.22 MB / 9.1 s | **1.06 MB** / 12.0 s | 2.05 MB / 17.3 s | 2.03 MB / 17.3 s | 2.43 MB / 20.7 s | 1.61 MB / 14.0 s |
| 50% edited | 2.45 MB / 20.6 s (fallback) | 2.44 MB / 20.8 s (fallback) | **2.05 MB / 17.3 s** | 2.07 MB / 17.6 s | 2.43 MB / 20.7 s | 3.28 MB / 28.0 s |

**Result: supported for small-to-moderate drift; bounded loss in the worst case.**
- Reordering is the decisive case. rsync and default bisection re-send ~the
  whole table, while rowsketch's cost is unchanged by order.
- rsync is competitive when row order is unchanged (23.9 KB vs 2.3 KB for 10
  edits; similar time). Tuned bisection (threshold 64) is the strongest
  baseline, at 5–6× rowsketch's bytes and more round trips.
- `stream` minimises time; `paced` minimises bytes (stream overshoots by
  ≈ one bandwidth-delay product, 12.5 KB here).
- Worst case: 1.19× gzip (criterion ≤1.3×: met). Before the estimator-driven
  early exit it was 2.3× (see Failed attempts).
- **CPU caveat:** the full run took 6.4 s of CPU at 100k rows (both sides,
  16 µs/row/scan). For this table, gzip end to end wins on links faster than
  ≈5 Mbit/s unless bytes are metered.

## E4: bytes vs table size at fixed difference
Shuffled copy with 100 changes (50 updates, 25 inserts, 25 deletes).

| rows | CSV | rowsketch paced | gzip full | rsync -z | CPU (both sides) | µs/row/scan |
|---|---|---|---|---|---|---|
| 10,000 | 677 KB | 14.1 KB | 211 KB | 216 KB | 0.6 s | 15.7 |
| 30,000 | 2.00 MB | 14.3 KB | 631 KB | 640 KB | 1.9 s | 15.8 |
| 100,000 | 6.71 MB | 14.3 KB | 2.05 MB | 2.07 MB | 6.4 s | 16.1 |
| 300,000 | 20.3 MB | 14.3 KB | 6.18 MB | 6.21 MB | 19.1 s | 15.9 |

**Result:** communication is flat in table size (14.1 → 14.3 KB over 30× more
rows); CPU is linear in table size.

## E5: does the early-exit estimator abandon sessions that would succeed?
10,000-row table; cell budget 8,899 (≈ raw size / 78 B). 12 random-salt
trials per row.

| updates | symbol difference | ≈cells needed | fallback rate |
|---|---|---|---|
| 250–2,500 | 500–5,000 | 700–7,000 (≤79% of budget) | 0.00 |
| 3,000 | 6,000 | 8,400 (94%) | 0.58 |
| 4,000 | 8,000 | 11,200 (126%) | 1.00 |

**Result:** no false fallbacks below 80% of budget. Near the boundary it is a
coin flip, but there both choices cost about the same as a full transfer.

## Failed or revised attempts
1. **Fallback rule v1** (hard budget only): the 50%-changed scenario cost
   **2.3×** gzip, because the sketch spent its whole budget and then
   transferred everything anyway. **v2** (in-band estimate, stop if estimated
   cost > 2× budget) never triggered at 4,000 rows because it was too
   conservative (test failure). **v3** (> 1× budget) brought the worst case to
   ~1.2× gzip with no false fallbacks below 80% of budget (E5).
2. **Estimator v1** (`Σc² − D²Σp²`) was unusable for one-sided differences
   (estimate 0 for 10,000 inserts in some trials). Replaced by the
   residual-variance form `Σ(c − D·p)² / Σp(1−p)`, which stays within ~3× in
   every tested case.
3. **`serve --once` bug:** the threaded server returned from `handle_request`
   immediately and the process exited mid-session (connection reset). The
   in-process tests could not catch it. Fixed (serve on the calling thread)
   with a subprocess regression test.
4. **Empty client copy** fell back to a full transfer, which was correct, but
   the diff report was empty. Fallback now derives the full insert/update/delete
   report from the shipped rows.
