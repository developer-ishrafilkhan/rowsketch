# Security, privacy and misuse analysis

rowsketch is a **prototype**. Do not expose `rowsketch serve` to untrusted networks.

## Threat model
Two parties reconcile copies of a table. Each party is assumed to be authorised
to read the *other's* copy: pulling a table gives you that table. The protocol
does not try to hide data from the peer.

## Known properties and risks

| Area | Status |
|---|---|
| **No authentication or encryption.** | `serve` hands its table to anyone who can connect, and the default bind is `127.0.0.1`. Use an SSH tunnel, WireGuard or a TLS-terminating proxy. *Roadmap:* built-in TLS plus a pre-shared key. |
| **Adversarial collisions.** | Row and key hashes are BLAKE2b keyed with a session salt that both sides contribute, so a third party who plants rows in one copy cannot precompute colliding symbols. A malicious *peer* knows the salt, but it already controls its own data. |
| **Checksum false positives.** | A coded symbol wrongly treated as pure needs a 64-bit checksum collision (~2^-64 per test). Any corruption would show up as a failed `verify()`, never as a silent wrong patch. |
| **Resource exhaustion.** | Frames are capped at 256 MiB, ROWS decompression is bounded, coded symbols per session are capped at 4n+1024, the client has a byte budget, and peers have socket timeouts. Not hardened: the server holds one window (default 4,096 cells, about 1 MB) per connection with unlimited connections, and ROWS for a full fallback is held in memory. |
| **Parsing.** | All wire decoders raise `ValueError` on malformed input (fuzzed in tests). SQLite sources open read-only (`mode=ro`), and table names are restricted to `[A-Za-z0-9_]`. |
| **Information leakage in offline sketches.** | A `.rsk` file contains its salt. Anyone holding it can test guesses ("is a row with these exact values in the table?") against decoded differences. Low-entropy rows such as `id, yes/no` can be brute-forced. Treat sketch files as sensitive as the table itself. |
| **Key-hash collisions.** | A within-table 64-bit key-hash collision (~n²/2^65) can mislabel an update as an insert plus a delete. The patched set remains correct. |

## Misuse considerations
- It could be used to quietly exfiltrate the deltas of a table, but this is
  no more capable than copying the table, which access already permits.
- Diff reports can contain personal data (keys of changed rows). The CLI
  prints up to 20 example keys; redact before sharing reports.

## Reporting
Open a private security advisory on the repository once it is published.
