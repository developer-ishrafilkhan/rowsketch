# Research log

Status labels used below: **[verified]**: checked against a primary source this
session (link in PRIOR_ART.md). **[background]**: from prior knowledge, not
re-verified this session. **[hypothesis]**: not yet tested. **[measured]**:
measured in this repository (see EXPERIMENTS.md).

## 1. Problem survey

I looked for problems that are (a) important to many people, (b) still painful
with current tools, and (c) open to a *mechanism-level* improvement that one
session can build and test.

| Problem | Who suffers | Why existing tools fall short |
|---|---|---|
| Keeping two copies of a table in sync over a slow or metered link | Field researchers, NGOs, clinics, rural offices, edge/IoT sites, data teams moving data between clouds | rsync is byte-oriented and breaks when rows are reordered or re-exported. Database replication needs both ends to run the same engine plus a change log. Shipping whole files costs O(size). |
| Verifying that a replica, backup or migrated table matches its source | Data engineers, auditors | Checksum bisection (data-diff/reladiff) needs O(log n) round trips and downloads whole segments [verified]. Full-table hashes say *that* tables differ, not *where*. |
| Low-bandwidth dataset updates for offline-first apps | Mobile and humanitarian apps | CRDT and changelog systems must instrument every write [background]. |
| Flaky tests, dependency-upgrade impact, build-cache waste | Developers | Crowded fields with mature tools [background]. Hard to show a mechanism-level gain in one session. |

## 2. Candidate concepts (10)

Scores are 1–5 (5 = best). "Feasible" means it can be built and tested *in this
session* with stdlib-level dependencies.

| # | Concept | Closest existing work | Specific technical difference | Useful | Original | Feasible | Testable | Adoption |
|---|---|---|---|---|---|---|---|---|
| 1 | **Stateless, scan-friendly rateless reconciliation for tables** (rowsketch) | Rateless IBLT (Yang et al., SIGCOMM'24) [verified]; data-diff/reladiff bisection [verified]; self-sizing IBLTs (Wu et al., 2026) [verified] | Windowed encoder with no per-row state, so it works for large tables (the 2026 work rejects rateless IBLT for exactly this reason). Row-level key/value symbols classify insert/update/delete. Early-exit estimator. One-round fetch. Verified patching. | 5 | 3 | 5 | 5 | 4 |
| 2 | Content-defined chunking for CSV sync | casync, restic, FastCDC [background] | Chunk boundaries at row breaks | 3 | 1 | 5 | 5 | 2 |
| 3 | Prolly-tree versioned tables | Dolt / Noms [background] | None material; needs both sides to adopt a storage engine | 4 | 1 | 2 | 3 | 2 |
| 4 | Order-free multiset hash for dataset reproducibility | LtHash / MSet hashes, DVC md5 [background] | Detects *that* data differs, not *where* | 3 | 1 | 5 | 5 | 2 |
| 5 | Offline-first SQLite sync for phones | cr-sqlite, ElectricSQL [background] | These require write instrumentation (CRDT columns); a stateless differ does not | 4 | 2 | 2 | 3 | 3 |
| 6 | Privacy-preserving replica audit (reconcile without revealing rows) | Private set intersection/reconciliation literature [background] | Would need cryptographic protocols to evaluate properly; risk of an unsound demo | 4 | 3 | 1 | 2 | 2 |
| 7 | Rateless reconciliation for package mirrors / container layers | riblt Ethereum case study [verified]; Erlay/minisketch [verified] | Mostly an application of existing work | 3 | 2 | 3 | 3 | 3 |
| 8 | Delta updates of offline map/geo extracts | OSM replication diffs, osmium [background] | Needs history; a sketch would not, but OSM already ships diffs | 3 | 2 | 3 | 3 | 2 |
| 9 | Flaky-test root cause from differential traces | DeFlaker, iDFlakies, FlakeFlagger [background] | Crowded field; hard to beat strong baselines quickly | 4 | 2 | 2 | 2 | 3 |
| 10 | Dependency-upgrade blast-radius narrowing | Test impact analysis, api-extractor, griffe [background] | Crowded field; the difference would mostly be integration | 4 | 1 | 3 | 3 | 3 |

**Eliminated as branding, UI or API-combination only:** 2, 3, 4, 7, 10.
**Eliminated as infeasible to validate honestly here:** 6, 9. **Kept for later:** 5,
which could build on 1 (see ROADMAP).

## 3. Selection: concept 1

**Problem.** Two parties hold copies of the same table (CSV, JSON Lines or SQLite) that
have drifted apart. They need to know exactly which rows differ, and usually to
make one copy equal to the other. The link between them is slow, high-latency or
metered, and they share no change log.

**Why existing approaches fall short.**
- *rsync* matches byte blocks. A re-export that reorders rows (common: `SELECT`
  without `ORDER BY`, a different sort, parallel exports) destroys block matches.
  [measured: identical rows shuffled → rsync 221 KB vs rowsketch 0.7 KB at 10k rows]
- *Checksum bisection* (data-diff, reladiff) needs ~log_f(n) sequential round
  trips. With its default threshold it downloads whole 16k-row segments around
  each change. [measured]
- *Fixed-size IBLT / PinSketch* need the difference size in advance or an
  extra estimation round [verified].
- *Rateless IBLT* removes the sizing problem. But its reference encoder keeps
  mapping state for every row, and the 2026 self-sizing paper reports
  "~48× slower and peaks at ~93 GiB memory" on a 609M-row snapshot. It
  concludes the approach is "prohibitive" for databases [verified quote,
  arXiv:2608.26537].

**Central technical hypothesis.** The O(N) state is an artifact of the
*incremental* encoder design, not of rateless coding. Because a symbol's
coded-symbol indices are a pure function of the symbol, any window of coded
symbols can be produced by one sequential scan with O(window) memory and no
per-row state. That keeps the ≈1.35–1.5·d communication of rateless coding,
needs one scan per side in the common case, and makes the scheme fit large
tables.

**Proposed original contribution** (to be judged against PRIOR_ART.md):
1. Windowed, stateless rateless-IBLT encoder with geometric re-scan, proven
   bit-identical to the reference incremental design (test + benchmark).
2. Row-level symbol layout `H_k(key) ‖ H_k(row)` so that peeled symbols classify
   inserts, updates and deletes without shipping keys, plus a one-round fetch of
   exactly the needed rows.
3. An end-to-end protocol: contributory session salt, stream or paced
   metering, early exit to full transfer driven by a residual-variance
   difference estimator, and verification of the patched result against the
   sender's set digest (coded symbol 0).
4. A reproducible comparison against rsync, gzip full transfer and
   data-diff-style bisection on one link model.

**Minimum experiment that could disprove it.**
- (a) Windowed and incremental encoders produce different coded symbols → the
  equivalence claim is false.
- (b) Windowed encoder memory grows with N → the "stateless" claim is false.
- (c) Coded symbols needed per difference element are ≫ 1.5 at moderate d → the
  communication claim is false.
- (d) On realistic drift scenarios, bytes or completion time are not better
  than the best baseline → the usefulness claim is false.

**Success criteria and baselines.**
- (a) Identical outputs on every tested input.
- (b) Peak encoder memory roughly independent of N; ≥10× lower than incremental at 100k rows.
- (c) Mean cells/d ≤ 1.6 for d ≥ 50.
- (d) For small d, bytes within 2× of (cells + changed-row payload) and far
  below gzip, rsync (on reordered data) and bisection. In the worst case
  (everything changed), at most ~1.3× gzip full transfer.

Results: see EXPERIMENTS.md.

## 4. Open research questions
- Can the estimator decide *before* any coded symbols are sent? For example,
  ship a 64-cell probe inside HELLO_S to remove a round trip when d is large.
- Push the windowed encoder into SQL. Per-row index generation is a short
  loop, so a SQLite/DuckDB UDF could compute a window inside the engine and
  avoid moving rows to the client.
- Multi-party reconciliation (one hub, many field copies) by reusing the hub's
  coded-symbol windows. Encoding is per-salt today, so a shared-salt mode would
  be needed, with its privacy cost analysed.
- A formal decode-failure bound for the windowed variant. It is identical to
  the reference by construction, so the reference analysis applies; the
  early-exit rule adds a decision error that we only measured empirically.
- Duplicate keys and multiset semantics (currently a documented precondition).
