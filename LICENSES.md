# License and dependency review

**Proposed project license: Apache-2.0** (see `LICENSE`, `NOTICE`).
Why: it is permissive, widely accepted by companies and public-sector users, and its
explicit patent grant from contributors matters in a field where related patents
exist (see below).

## Runtime dependencies
| Dependency | License | Notes |
|---|---|---|
| CPython standard library (hashlib, csv, json, sqlite3, zlib, socket, …) | PSF-2.0 | No third-party runtime packages. |

## Development / benchmark-only
| Tool | License | How it is used |
|---|---|---|
| `rsync` binary | GPL-3.0 (2.6.9 on macOS: GPL-2.0) | Invoked as an external process by `bench/` only; not linked or distributed. |
| `gzip` (Python `gzip` module) | PSF-2.0 | Baseline size. |

## Algorithms and third-party ideas
| Source | License / status | Use |
|---|---|---|
| riblt (Yang, Gilad, Alizadeh) | Paper; reference code MIT | Mapping algorithm re-implemented; credited in NOTICE. |
| data-diff / reladiff | MIT | Bisection algorithm re-implemented as a *baseline* from public docs; no code copied. |
| In-band difference estimation (Wu et al. 2026) | Paper (arXiv) | Idea credited in code docstring and PRIOR_ART.md. |

## Open item: patents (needs review by a qualified person)
A search surfaced USPTO document 12670128, "Method for transferring an IBLT data
structure and user terminal". Its claims were **not** reviewed. Before any
release that companies are encouraged to depend on, someone qualified should
check whether it (or other IBLT/set-reconciliation patents) reads on this
design. This is not legal advice.
