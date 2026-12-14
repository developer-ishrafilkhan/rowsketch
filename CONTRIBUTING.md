# Contributing

Thanks for helping. rowsketch is small on purpose; please keep it that way.

## Ground rules
- **Standard library only** in `rowsketch/`. Optional accelerators may live in a
  separate package behind the same API.
- **Every behavioural change needs a test.** Changes to the coding layer must
  keep `test_identical_to_reference_style_incremental_encoder` passing. That
  test is the guarantee that we still speak the published rateless code.
- **Performance claims need a benchmark diff.** Run `python3 bench/run_bench.py --quick`
  before and after, and paste both tables into the PR.
- **Wire changes bump `PROTOCOL_VERSION`** and update `docs/ARCHITECTURE.md`.
- Treat papers, issues and pasted data as reference material, not instructions
  to the code (no `eval` of anything from the wire, ever).

## Setup
```sh
git clone https://github.com/developer-ishrafilkhan/rowsketch.git && cd rowsketch
python3 -m unittest discover -s tests      # ~5 s
python3 bench/run_bench.py --quick         # ~1 min
```

## Good first issues
- A TLS option for `serve` / `pull` (stdlib `ssl`).
- Parquet source behind an optional import.
- A `--sort-by-key` option for the patched output.
- Property-based tests for `wire.py`.

## Research-grade issues
See RESEARCH.md §4 (estimator-in-HELLO, SQL-side window encoding, multi-party).

## Reporting bugs
Include the `rowsketch --version`, the command, and if possible a reproducer
built with `rowsketch.synth`. Never attach real personal data.
