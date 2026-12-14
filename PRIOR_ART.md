# Prior art and how rowsketch differs

Sources marked **[verified]** were read (at least the abstract or documentation)
during this work. **[background]** marks well-known work cited from prior
knowledge. Web pages and papers were treated as reference material only.

## Set reconciliation

| Work | What it does | Relation to rowsketch |
|---|---|---|
| Goodrich & Mitzenmacher, *Invertible Bloom Lookup Tables* (2011). [arXiv:1101.2245](https://arxiv.org/abs/1101.2245) [verified] | Hash-table sketch whose cell-wise subtraction yields the symmetric difference, decoded by peeling. Must be sized for the difference in advance. | Foundation. rowsketch uses the rateless variant instead, so nothing needs sizing in advance. |
| Eppstein, Goodrich, Uyeda, Varghese, *What's the Difference?* (SIGCOMM 2011) [background] | IBLT reconciliation plus a strata estimator for the difference size (an extra round). | rowsketch needs no separate estimation round. Its estimator only decides *early exit*. |
| Yang, Gilad, Alizadeh, *Practical Rateless Set Reconciliation* (SIGCOMM 2024). [arXiv:2402.02668](https://arxiv.org/abs/2402.02668) [verified]; Go code [github.com/yangl1996/riblt](https://github.com/yangl1996/riblt) (MIT) [verified] | Rateless IBLT: an unbounded stream of coded symbols; ≈1.35·d symbols suffice asymptotically; no parameters. Reference encoder is incremental (priority queue over all source symbols). | **rowsketch reuses this code construction unchanged** (same mapping, same PRNG constant; test `test_identical_to_reference_style_incremental_encoder`). Its contribution is *how the encoder is run* (stateless windows), the row/table layer and the protocol, not the code itself. |
| Wuille et al., *minisketch* / PinSketch, used by Bitcoin Erlay [verified] | BCH-based sketches with fixed capacity; optimal size; decoding cost superlinear in capacity. | Fixed capacity needs an estimate. Fine for small d, as in transaction relay; less suited to unknown, possibly large table drift. |
| Wu, Qi, Ye, Luo, Lu, Wei, *IBLTs Measure Before They Decode: Self-Sizing Set Reconciliation for Database Consistency Verification* (2026). [arXiv:2608.26537](https://arxiv.org/abs/2608.26537), code [github.com/whitewum/self-sizing](https://github.com/whitewum/self-sizing) [verified, partially read] | Database consistency checks; the IBLT count array gives an in-band estimate of d; at most two rounds; production deployment. States that the rateless encoder's "O(N) per-row mapping state" makes it "prohibitive" (~48× slower, ~93 GiB peak on 609M rows). | **Closest prior work.** (1) rowsketch argues and measures that the O(N) state is avoidable: the windowed encoder is bit-identical with O(window) memory. (2) rowsketch borrows the in-band estimation idea for its early exit, with credit, in a residual-variance form for the rateless mapping. (3) rowsketch goes beyond detection: it classifies insert/update/delete, fetches rows and verifies the patched result. **Not compared head to head yet** (their code is in another stack; see ROADMAP). |
| Wu, *Random-Sign IBLTs* (2026). [arXiv:2610.41211](https://arxiv.org/abs/2610.41211) [verified, partially read] | Calibration-free sizing after decode failure using random signs. | Orthogonal; applies to fixed-size IBLTs. |
| USPTO document 12670128, "Method for transferring an IBLT data structure and user terminal" [found in search, **claims not reviewed**] | Unknown scope. | **Open legal question.** See LICENSES.md. Needs review before any commercial use. |

## Table and file diff/sync tools

| Work | What it does | Relation |
|---|---|---|
| Tridgell & Mackerras, *rsync* (1996) [background] | Rolling-checksum block matching; sends literal bytes for unmatched blocks. | Byte-oriented. Reordered or re-serialised rows defeat block matching (measured in E3). No row semantics. |
| Datafold **data-diff** (archived) and its fork **reladiff**. [docs](https://reladiff.readthedocs.io/en/latest/technical-explanation.html) [verified] | Cross-database diff by key-range checksum bisection: factor 32, below 16,384 rows download and compare locally. | Needs O(log n) sequential rounds, sortable keys, and downloads of whole segments around changes. It does push checksums into SQL (no rows leave the DB except at the leaves), which rowsketch does not yet do. Modelled generously in `baselines.bisection_diff`. |
| Dolt / Noms prolly trees [background] | Versioned tables with structural sharing; diff by tree walk. | Requires both sides to use the storage engine and share history. rowsketch works on any two copies, with no history. |
| cr-sqlite, ElectricSQL (CRDT sync) [background] | Merge concurrent edits with per-column metadata. | Must instrument writes ahead of time. rowsketch is stateless and after the fact, one-way (makes B equal A), and does no conflict resolution. |
| Database-native replication (logical decoding, binlogs) [background] | Ships a change stream. | Needs the same engine family, a continuous connection or retained logs. Gives no help once copies have drifted without a log. |

## What is (and is not) new here

To the best of the sources reviewed, these points were not found elsewhere:
1. Driving a rateless IBLT with a **stateless windowed encoder** so that the
   communication-optimal rateless code fits scan-oriented, large-table settings.
   This is a simple observation. Its value is that it contradicts a recent
   published reason for rejecting the approach, and is measured here.
2. A complete, verified, row-level **diff-and-patch protocol** built on it for
   CSV, JSONL and SQLite, with early exit and bounded worst case.

**Not new:** the rateless code, IBLT peeling, keyed hashing of rows, the
in-band difference-estimation idea, and bisection or block-matching baselines.
No claim is made that "nobody has built this". Other implementations may exist
in places these searches did not reach.
