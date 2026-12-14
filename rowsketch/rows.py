"""Row sources (CSV, JSON Lines, SQLite) and keyed row fingerprints.

A row is a ``dict[str, str | None]`` after normalisation.  Its symbol is::

    key_hash(key columns) << 64 | row_hash(all columns)

both 64-bit keyed BLAKE2b digests.  Column *order* never matters (columns are
canonicalised by name), so re-exports with shuffled columns or rows produce
identical symbol sets.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from typing import Iterator, Sequence

Row = dict


def _norm(v) -> str | None:
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "b64:" + base64.b64encode(bytes(v)).decode()
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _enc(parts: Sequence[str | None]) -> bytes:
    out = bytearray()
    for p in parts:
        if p is None:
            out += b"\xff\xff\xff\xff"
        else:
            b = p.encode("utf-8")
            out += len(b).to_bytes(4, "big")
            out += b
    return bytes(out)


class Fingerprinter:
    """Maps a normalised row to its 128-bit symbol under a session salt."""

    def __init__(self, key_cols: Sequence[str], salt: bytes):
        if not key_cols:
            raise ValueError("at least one key column is required")
        if not 16 <= len(salt) <= 64:
            raise ValueError("salt must be 16..64 bytes")
        self.key_cols = tuple(key_cols)
        self._k = hashlib.blake2b(digest_size=8, key=salt, person=b"rowsketch-key")
        self._r = hashlib.blake2b(digest_size=8, key=salt, person=b"rowsketch-row")

    def key_bytes(self, row: Row) -> bytes:
        try:
            return _enc([row[c] for c in self.key_cols])
        except KeyError as e:
            raise KeyError(f"key column {e.args[0]!r} missing from row") from None

    def symbol(self, row: Row) -> int:
        k = self._k.copy()
        k.update(self.key_bytes(row))
        r = self._r.copy()
        names = sorted(row)
        r.update(_enc(names))
        r.update(_enc([row[n] for n in names]))
        return int.from_bytes(k.digest() + r.digest(), "big")


@dataclass
class Source:
    """A re-scannable table.  ``rows()`` starts a fresh sequential pass."""
    path: str
    fmt: str                  # csv | jsonl | sqlite
    table: str | None = None  # sqlite only

    @classmethod
    def open(cls, spec: str, table: str | None = None) -> "Source":
        if spec.endswith((".db", ".sqlite", ".sqlite3")) or "::" in spec:
            path, _, t = spec.partition("::")
            return cls(path, "sqlite", t or table)
        fmt = "jsonl" if spec.endswith((".jsonl", ".ndjson")) else "csv"
        if not os.path.exists(spec):
            raise FileNotFoundError(spec)
        return cls(spec, fmt)

    def columns(self) -> list[str]:
        for row in self.rows():
            return sorted(row)
        if self.fmt == "csv":
            with open(self.path, newline="", encoding="utf-8") as f:
                return sorted(next(csv.reader(f), []))
        return []

    def size_bytes(self) -> int:
        return os.path.getsize(self.path)

    def rows(self) -> Iterator[Row]:
        if self.fmt == "csv":
            with open(self.path, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if None in r:
                        raise ValueError(f"{self.path}: row has more fields than the header")
                    yield r
        elif self.fmt == "jsonl":
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        obj = json.loads(line)
                        yield {k: _norm(v) for k, v in obj.items()}
        elif self.fmt == "sqlite":
            if not self.table or not self.table.replace("_", "").isalnum():
                raise ValueError("sqlite source needs a plain table name: file.db::table")
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
            try:
                cur = con.execute(f'SELECT * FROM "{self.table}"')
                names = [d[0] for d in cur.description]
                for tup in cur:
                    yield {n: _norm(v) for n, v in zip(names, tup)}
            finally:
                con.close()
        else:
            raise ValueError(self.fmt)


def symbols(source: Source, fp: Fingerprinter) -> Iterator[int]:
    for row in source.rows():
        yield fp.symbol(row)


def write_rows(path: str, rows: Iterator[Row], columns: Sequence[str]) -> int:
    """Write rows as CSV or JSONL (by extension).  Returns the row count."""
    n = 0
    if path.endswith((".jsonl", ".ndjson")):
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
                n += 1
        return n
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(columns), extrasaction="raise")
        w.writeheader()
        for r in rows:
            w.writerow(r)
            n += 1
    return n
