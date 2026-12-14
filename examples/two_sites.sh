#!/bin/sh
# Reproducible demo: an HQ copy and a field copy of a 20k-row table that drifted
# apart (edits, inserts, deletes, and a re-export that shuffled row order).
# Runs a real TCP session on localhost and verifies the patched result.
set -e
cd "$(dirname "$0")/.."
python3 -m rowsketch demo --rows 20000
