# rowsketch v0.1.0: sync drifted tables by sending only what changed (draft, not published)

**rowsketch** reconciles two copies of a table (CSV, JSON Lines or SQLite) over
slow or metered links. Communication scales with the *difference* between the
copies, not their size. It needs no change log or shared history, row order
doesn't matter, and it has zero dependencies.

## Why you might want it
- You move datasets between places with bad connectivity: field sites,
  clinics, ships, edge boxes, a laptop that was offline.
- Your exports are re-generated, so row order changes and rsync re-sends everything.
- You need to *verify* that a replica or migration matches its source, and see
  *which* rows differ.

## Highlights (100,000-row table, 6.7 MB CSV, simulated 1 Mbit/s and 100 ms link)
| Drift | rowsketch (paced) | gzip whole file | rsync -z | data-diff-style bisection |
|---|---|---|---|---|
| 10 edits | **2.3 KB** | 2.05 MB | 24 KB | 702 KB (default) / 16 KB (tuned) |
| 100 changes, re-exported in a different order | **14 KB** | 2.05 MB | 2.07 MB | 2.28 MB / 82 KB |
| identical rows, different order | **0.7 KB** | 2.05 MB | 2.07 MB | 0.9 KB |
| 50% of rows changed (worst case) | 2.44 MB (falls back to full transfer) | **2.05 MB** | 2.07 MB | 2.43 MB / 3.28 MB |

Every reconciliation is checked against the server's set digest after patching.

## What's technically new
rowsketch runs the rateless IBLT of Yang et al. (SIGCOMM 2024) with a
*stateless windowed encoder*. Its output is bit-identical to the reference
design, with memory that stays flat as the table grows (0.43 MiB vs 68 MiB at
300k rows). A 2026 database paper had rejected rateless coding for large
tables over exactly that per-row state. On top of it: row-level
insert/update/delete classification, an early-exit estimator that bounds the
worst case near a plain transfer, and a verified patch. Details and an honest
"what is not new" section: PRIOR_ART.md.

## Try it
```sh
python3 -m pip install "git+https://github.com/developer-ishrafilkhan/rowsketch"
rowsketch demo
```

## Known limitations
Pure-Python speed (~16 µs/row/scan; on links faster than ~5 Mbit/s, sending the gzip'd file can be quicker end to end), no TLS or auth yet, one-way only, unique
keys required, benchmarks on synthetic data. See README.md § Limitations and
SECURITY.md.

## How to contribute
A compiled core, TLS, in-engine (SQLite/DuckDB) window encoding, real-world
benchmark datasets, and a head-to-head comparison with self-sizing IBLTs. See
ROADMAP.md and CONTRIBUTING.md. Every claim in this release can be re-run with
`python3 bench/run_bench.py`.
