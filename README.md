# rowsketch

**Sync two copies of a table over a slow link by sending data proportional to
what changed, not to how big the table is. Row order, history and the database
engine don't matter.**

```
$ rowsketch serve hq.csv                                   # at headquarters
$ rowsketch pull hq.example.org:7878 field.csv --key id --out field.synced.csv
{ "inserted": 15, "updated": 25, "deleted": 10, "verified_against_server_digest": true, ... }
```

rowsketch works on CSV, JSON Lines and SQLite tables. It finds exactly which rows were
inserted, updated or deleted, fetches only those rows, writes the reconciled
table, and checks the result against a digest of the source. It is pure Python
with no dependencies.

> **Status: research prototype (v0.1).** The algorithm and protocol are tested
> and benchmarked. There is no authentication or encryption yet (see
> [SECURITY.md](SECURITY.md)), and it is slow per row (~16 µs/row/scan in
> CPython).

## Why

Many people keep copies of the same table in places joined by bad links:
field teams and headquarters, clinics and ministries, edge sites and the cloud,
a laptop that was offline for a week. Today they typically:

| Approach | What goes wrong |
|---|---|
| Send the whole file | Cost grows with table size, every time. |
| rsync | Matches *bytes*. A re-export that changes row order (any `SELECT` without `ORDER BY`, a different sort, a parallel dump) destroys the match, and rsync re-sends almost everything. |
| Checksum bisection (data-diff, reladiff) | Needs ~log(n) sequential round trips, sortable keys, and downloads whole segments around each change. |
| DB replication / CRDT sync | Needs the same engine on both sides, change logs or write instrumentation set up *before* the copies drifted. |

rowsketch needs none of that. Each side reads its own copy, and they exchange a
**rateless sketch** of their rows until the difference can be decoded.
Typically about 1.4 coded symbols (26 bytes each) suffice per changed row
version.

## What is new

rowsketch builds on the rateless IBLT of Yang, Gilad & Alizadeh (SIGCOMM 2024).
A recent database paper rejected that code for large tables because its
reference encoder keeps state for every row (reported: ~93 GiB peak, ~48×
slower on 609M rows). rowsketch shows that state is unnecessary. A **windowed,
stateless encoder** produces bit-identical coded symbols in one sequential scan
with memory proportional to the window, not the table. On top of that it adds:

- a row-level symbol layout that classifies inserts, updates and deletes
  without shipping keys;
- an end-to-end protocol: contributory session salt, stream or paced
  metering, a one-round fetch of changed rows, and verification of the patched
  result;
- an **early exit** that switches to a plain full transfer when the in-band
  estimate says the difference is too large. The worst case is about 1.2× a
  gzip transfer (measured), not unbounded.

The full comparison and citations are in [PRIOR_ART.md](PRIOR_ART.md); what is
*not* new is listed there too.

## Results (summary)

100,000-row table (6.7 MB CSV). Link: 1 Mbit/s, 100 ms RTT (simulated). KB/MB are binary.

| Drift between the copies | rowsketch `--paced` | gzip whole file | rsync -z | bisection (data-diff defaults / tuned) |
|---|---|---|---|---|
| 10 edits | **2.3 KB** · 0.3 s | 2.05 MB · 17 s | 23.9 KB · 0.4 s | 702 KB / 15.9 KB |
| 100 changes, same order | **14.3 KB** · 0.7 s | 2.05 MB · 17 s | 77.9 KB · 0.8 s | 2.28 MB / 81.5 KB |
| 100 changes, re-exported in another order | **14.3 KB** · 0.7 s | 2.05 MB · 17 s | 2.07 MB · 18 s | 2.28 MB / 81.5 KB |
| identical rows, another order | **0.7 KB** · 0.2 s | 2.05 MB · 17 s | 2.07 MB · 18 s | 0.9 KB / 0.9 KB |
| 10% of rows edited | **1.06 MB** · 12 s | 2.05 MB · 17 s | 2.03 MB · 17 s | 2.43 MB / 1.61 MB |
| 50% of rows edited (worst case) | 2.44 MB · 21 s (auto fallback) | **2.05 MB** · 17 s | 2.07 MB · 18 s | 2.43 MB / 3.28 MB |

- Bytes stay at ~14 KB for 100 changes whether the table has 10k or 300k rows (E4).
- The windowed encoder's output is bit-identical to the reference design.
  Its memory stays at 0.43 MiB from 10k to 300k rows, while the reference
  design grows to 68 MiB (159×) (E2).
- **Caveat: CPU.** These link times exclude computation. In pure Python each
  side spends ~16 µs per row per scan (100k rows ≈ 3 s per side). So rowsketch
  beats sending the gzip'd file end to end only on links slower than roughly
  5 Mbit/s for a table like this, or when bytes are metered. A compiled core
  would move that line (roadmap; not measured).

Full tables: [bench/results/RESULTS.md](bench/results/RESULTS.md). Method and
caveats: [EXPERIMENTS.md](EXPERIMENTS.md).

## Install

Requires Python 3.10 or newer. There are no other dependencies.

```sh
python3 -m pip install "git+https://github.com/developer-ishrafilkhan/rowsketch"
rowsketch demo                    # self-contained demo over localhost TCP
```

From a clone (for development):

```sh
git clone https://github.com/developer-ishrafilkhan/rowsketch.git
cd rowsketch
python3 -m pip install -e .
python3 -m unittest discover -s tests
```

Hardware: any machine that runs Python. Memory is about 1 MB per 4,096-symbol
window, plus the rows that changed. Operating cost: none beyond the link.

## Usage

```sh
# Server side: serve the authoritative copy
rowsketch serve hq.csv --host 0.0.0.0 --port 7878            # (use a tunnel/VPN; no TLS yet)
rowsketch serve inventory.db::items                           # SQLite table

# Client side: report differences, or write the server's version locally
rowsketch pull host:7878 field.csv --key id                   # report only
rowsketch pull host:7878 field.csv --key id --out synced.csv  # patch
rowsketch pull host:7878 field.csv --key site,id --paced      # composite key; fewest bytes

# Two local files, through the real protocol on a simulated link
rowsketch diff hq.csv field.csv --key id --rtt 0.3 --bandwidth 256000

# Offline: put a small sketch on a USB stick / email, check a copy elsewhere
rowsketch sketch hq.csv --key id --cells 2048 -o hq.rsk       # ~53 KB
rowsketch check hq.rsk field.csv                              # which local rows differ?
```

`--paced` minimises bytes, which suits metered links. The default `stream`
mode minimises time and overshoots by about one bandwidth-delay product.

As a library:

```python
from rowsketch.rows import Source
from rowsketch.session import Client, Server, simulate

client = Client(Source.open("field.csv"), ["id"])
server = Server(Source.open("hq.csv"))
stats = simulate(client, server, rtt=0.1, bandwidth_bps=1e6)
print(client.result.summary(), stats.total_bytes)
rows = list(client.patched_rows()); assert client.verify(rows)
```

## How it works (one paragraph)

Each row becomes a 128-bit symbol `H(key) ‖ H(row)`, keyed with a salt both
sides contribute. Coded symbol *i* is the XOR of all symbols that map to it
(each symbol hits cell *i* with probability ≈ 1/(1+i/2)), plus an XOR of
checksums and a count. The server streams coded symbols. The client subtracts
its own and peels cells that hold a single symbol, until cell 0 (which holds
every row) is empty. Symbols that share a key hash are updates; the rest are
inserts or deletes. The client then requests exactly the rows it lacks. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Limitations

- **Speed:** pure Python, ~16 µs per row per scan. Each side scans 2–3 times,
  so 1M rows takes roughly 1–1.5 minutes of CPU. A compiled core is on the
  [roadmap](ROADMAP.md).
- **One-way:** makes the client equal to the server. No merge or conflict resolution.
- **Unique keys required.** Duplicate keys make decoding fail, which falls back to a
  full transfer (correct but costly).
- **Value normalisation** is textual. `1.0` vs `1` across formats counts as a change.
- **Output order** is not preserved for patched rows (unchanged rows keep their order).
- **No authentication or encryption** yet.
- Benchmarks use **synthetic data** and a **simulated link** (rsync's time is
  estimated). See EXPERIMENTS.md for what that does and doesn't show.

## Project docs

[RESEARCH.md](RESEARCH.md) · [PRIOR_ART.md](PRIOR_ART.md) · [EXPERIMENTS.md](EXPERIMENTS.md) ·
[DECISIONS.md](DECISIONS.md) · [STATUS.md](STATUS.md) · [ROADMAP.md](ROADMAP.md) ·
[SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [LICENSES.md](LICENSES.md)

## License

Apache-2.0 (proposed; see [LICENSES.md](LICENSES.md), including an open patent-review item).
