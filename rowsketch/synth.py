"""Deterministic synthetic tables for tests, demos and benchmarks.

The schema imitates a field-survey / inventory table: an integer id, a
free-text name, a site code, a timestamp, two numeric measurements and a
status.  Mutations model what happens between two copies of a dataset:
in-place edits, inserts, deletes, and full re-ordering (a re-export).
"""
from __future__ import annotations

import csv
import random

COLUMNS = ["id", "name", "site", "updated_at", "value", "qty", "status"]
_WORDS = ("amber basil cedar delta ember fjord grove harbor iris jade kelp lotus "
          "maple nectar onyx pine quartz river sage tundra umber violet willow").split()
_STATUS = ("ok", "pending", "flagged", "retired")


def make_row(rng: random.Random, i: int) -> dict:
    return {
        "id": str(i),
        "name": " ".join(rng.choice(_WORDS) for _ in range(rng.randint(2, 4))),
        "site": f"S{rng.randint(1, 400):03d}",
        "updated_at": f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}T"
                      f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00Z",
        "value": f"{rng.uniform(0, 1000):.3f}",
        "qty": str(rng.randint(0, 5000)),
        "status": rng.choice(_STATUS),
    }


def make_table(n: int, seed: int = 0) -> list[dict]:
    rng = random.Random(seed)
    return [make_row(rng, i) for i in range(n)]


def mutate(rows: list[dict], updates: int = 0, inserts: int = 0, deletes: int = 0,
           shuffle: bool = False, seed: int = 1) -> list[dict]:
    """Return a modified copy.  Total symmetric difference = 2u + i + d."""
    rng = random.Random(seed)
    out = [dict(r) for r in rows]
    idx = rng.sample(range(len(out)), updates + deletes)
    for j in idx[:updates]:
        out[j]["value"] = f"{rng.uniform(0, 1000):.3f}"
        out[j]["status"] = rng.choice(_STATUS)
    for j in sorted(idx[updates:], reverse=True):
        del out[j]
    next_id = max((int(r["id"]) for r in rows), default=-1) + 1
    for k in range(inserts):
        out.append(make_row(rng, next_id + k))
    if shuffle:
        rng.shuffle(out)
    return out


def write_csv(path: str, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
