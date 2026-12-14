# Roadmap

Ordered by value to users ÷ effort. Nothing here is promised.

## v0.2: make it safe to run between real sites
- [ ] TLS + pre-shared-key authentication for `serve`/`pull`
- [ ] `--sort-by-key` and in-place SQLite patching (`UPDATE/INSERT/DELETE` in one transaction)
- [ ] Head-to-head benchmark against the self-sizing IBLT artifact (arXiv:2608.26537)
- [ ] Real-world datasets in the benchmark (e.g. public open-data CSVs with two published versions)

## v0.3: speed
- [ ] Optional compiled core (Rust/C via ctypes) for `encode_window` and the decoder; target ≥20× (unmeasured)
- [ ] SQLite/DuckDB UDF that computes a coded-symbol window inside the engine
- [ ] Parallel scans over file ranges (the windows add up: cells are XOR-linear)

## v0.4: more shapes of the problem
- [ ] Hub-and-spoke: one server, many clients, reusing computed windows
- [ ] Two-way reconciliation with an explicit conflict policy
- [ ] Parquet / Arrow sources
- [ ] Estimator probe inside HELLO_S to save a round trip on large differences

## Research questions
See RESEARCH.md §4.
