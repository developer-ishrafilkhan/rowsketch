# Decisions

Each entry: decision · reason · how to revisit.

1. **Concept: stateless rateless reconciliation for tables.** Chosen from 10
   candidates (RESEARCH.md §2). It had the best mix of usefulness, a testable
   mechanism-level claim, and feasibility. *Revisit* if a head-to-head with the
   self-sizing IBLT code shows no advantage.
2. **Python 3.10+ standard library only.** Zero install friction and
   auditability matter more for the target users than speed. *Cost:* about
   16 µs per row per scan (E4), about 30× slower than a compiled implementation
   would plausibly be (not measured). *Revisit:* optional Rust/C core behind the
   same API.
3. **Exact riblt mapping (same PRNG constant and formula).** Inherits the
   published analysis, and interoperability with the reference is possible
   later. One hardening deviation: a gap of 0 is forced to 1. It occurs with
   probability ~2^-54 per step and would otherwise silently cancel a symbol.
4. **Symbol = 64-bit keyed key-hash ‖ 64-bit keyed row-hash (BLAKE2b).**
   Peeled symbols then classify insert/update/delete without shipping keys.
   *Cost:* key-hash collisions within one table are possible at ~n²/2^65 (about
   3e-4 at 10^8 rows); a collision would mislabel an update as an
   insert+delete, but the patched set would still verify. *Revisit:* 96-bit key
   hash option.
5. **Contributory salt** BLAKE2b(client_salt ‖ server_salt). Neither side alone
   chooses the hash key, so a third party who plants rows cannot pre-compute
   collisions.
6. **Window schedule 4096 × 4^k.** One scan per side for d up to ~2,900
   differing symbols; memory stays a few MB. Configurable (`--window`).
7. **Two pacing modes.** `stream` is time-optimal and overshoots by about one
   bandwidth-delay product. `paced` is byte-frugal and needs more round trips.
   The default is `stream` for interactive use; the docs recommend `paced` for
   metered links.
8. **Early exit to full transfer** when the in-band estimate says the session
   will cost more than about a third of the raw file (≈ a gzip transfer). The
   worst case is bounded at about 1.2–1.3× gzip (E3, E5). The rule was first
   "2× budget" and was tightened to "1× budget" after E5 showed 0 false
   fallbacks below 80% of budget.
9. **Benchmarks simulate the link** rather than using `tc`/netem. This is
   portable and deterministic. The simulator replays the *exact* message
   sequence of the real protocol, and the TCP path is exercised separately
   (tests + demo). rsync time is estimated from its byte count.
10. **Bisection baseline modelled generously.** No SQL or driver overhead; each
    level costs exactly one round trip. A faster real data-diff would not
    change the round-trip count.
11. **License: Apache-2.0 proposed.** Its explicit patent grant matters in an
    area with at least one related patent (PRIOR_ART.md). The riblt reference is
    MIT; no code was copied, but the PRNG constant and formula are credited in
    NOTICE.
12. **Local commit only; no push or publishing.** The owner approved a local
    commit. Publishing (GitHub, PyPI) still needs separate approval.
