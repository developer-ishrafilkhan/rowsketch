# Status (2026-12-14)

## Done
- [x] Problem survey, 10 concepts, selection with evidence (RESEARCH.md)
- [x] Prior-art map with citations, including the closest 2026 work (PRIOR_ART.md)
- [x] Core: stateless windowed rateless-IBLT encoder and incremental peeling decoder
- [x] Row layer: CSV, JSONL and SQLite sources, canonical encoding, keyed fingerprints
- [x] Protocol: sans-IO client/server, stream and paced modes, early-exit
  fallback, row fetch, verified patch
- [x] TCP transport, CLI (`serve`, `pull`, `diff`, `sketch`, `check`, `demo`), pip-installable
- [x] 39 tests (coding equivalence with the reference design, exact recovery,
  fuzzed wire decoding, protocol, TCP, subprocess CLI)
- [x] Benchmarks E1–E5 with baselines (rsync, gzip, bisection, incremental encoder)
- [x] Docs: README, ARCHITECTURE, SECURITY, LICENSES (Apache-2.0 proposed),
  CONTRIBUTING, ROADMAP, RELEASE_DRAFT

## Not done / next actions (in order)
1. **Owner review before any publication.** Committed locally (initial commit on
   `main`). Nothing has been pushed or published.
2. Patent check of USPTO 12670128 and related IBLT patents (LICENSES.md).
3. TLS + pre-shared-key auth (SECURITY.md); needed before use across the internet.
4. Real-world datasets in benchmarks (two published versions of an open-data CSV).
5. Head-to-head with github.com/whitewum/self-sizing on equal hardware.
6. Compiled core for `encode_window` and `Decoder` (pure Python is the bottleneck: E4).

## How to resume
```sh
cd rowsketch
python3 -m unittest discover -s tests
python3 bench/run_bench.py --quick
```
Then read DECISIONS.md and pick from "next actions" above.
