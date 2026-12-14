"""Wire format.  Frame = type (1 byte) | payload length (4 bytes, BE) | payload."""
from __future__ import annotations

import json
import struct
import zlib

HELLO_C, HELLO_S, CELLS, ACK, STOP, ROWS, ERR = range(1, 8)
NAMES = {HELLO_C: "HELLO_C", HELLO_S: "HELLO_S", CELLS: "CELLS", ACK: "ACK",
         STOP: "STOP", ROWS: "ROWS", ERR: "ERR"}
MAX_FRAME = 256 << 20
HEADER = struct.Struct(">BI")


def frame(mtype: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_FRAME:
        raise ValueError("frame too large")
    return HEADER.pack(mtype, len(payload)) + payload


def unframe(buf: bytes) -> tuple[int, bytes]:
    mtype, n = HEADER.unpack_from(buf)
    if n != len(buf) - HEADER.size:
        raise ValueError("bad frame length")
    return mtype, buf[HEADER.size:]


# -- varints ---------------------------------------------------------------
def put_uvarint(out: bytearray, x: int) -> None:
    while x >= 0x80:
        out.append((x & 0x7F) | 0x80)
        x >>= 7
    out.append(x)


def get_uvarint(buf: bytes, pos: int) -> tuple[int, int]:
    x = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("truncated varint")
        b = buf[pos]
        pos += 1
        x |= (b & 0x7F) << shift
        if b < 0x80:
            return x, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def _zz(n: int) -> int:
    return n * 2 if n >= 0 else -n * 2 - 1


def _unzz(z: int) -> int:
    return z >> 1 if not z & 1 else -((z + 1) >> 1)


# -- payloads --------------------------------------------------------------
def enc_json(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()


def dec_json(b: bytes):
    return json.loads(b.decode())


def enc_cells(start: int, cells: list[tuple[int, int, int]]) -> bytes:
    out = bytearray()
    put_uvarint(out, start)
    put_uvarint(out, len(cells))
    for s, c, n in cells:
        out += s.to_bytes(16, "big")
        out += c.to_bytes(8, "big")
        put_uvarint(out, _zz(n))
    return bytes(out)


def dec_cells(b: bytes) -> tuple[int, list[tuple[int, int, int]]]:
    start, pos = get_uvarint(b, 0)
    count, pos = get_uvarint(b, pos)
    if count > len(b):
        raise ValueError("cell count exceeds payload")
    cells = []
    for _ in range(count):
        if pos + 24 > len(b):
            raise ValueError("truncated cell")
        s = int.from_bytes(b[pos:pos + 16], "big")
        c = int.from_bytes(b[pos + 16:pos + 24], "big")
        z, pos = get_uvarint(b, pos + 24)
        cells.append((s, c, _unzz(z)))
    if pos != len(b):
        raise ValueError("trailing bytes in CELLS")
    return start, cells


def enc_stop(want: list[int], full: bool) -> bytes:
    out = bytearray([1 if full else 0])
    put_uvarint(out, len(want))
    for w in want:
        out += w.to_bytes(16, "big")
    return bytes(out)


def dec_stop(b: bytes) -> tuple[list[int], bool]:
    if not b:
        raise ValueError("empty STOP")
    full = bool(b[0])
    n, pos = get_uvarint(b, 1)
    if pos + 16 * n != len(b):
        raise ValueError("bad STOP length")
    return [int.from_bytes(b[pos + 16 * i:pos + 16 * i + 16], "big") for i in range(n)], full


def enc_rows(rows: list[dict]) -> bytes:
    raw = "\n".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False) for r in rows)
    return zlib.compress(raw.encode("utf-8"), 6)


def dec_rows(b: bytes, limit: int = MAX_FRAME * 8) -> list[dict]:
    d = zlib.decompressobj()
    raw = d.decompress(b, limit)
    if d.unconsumed_tail:
        raise ValueError("ROWS payload decompresses beyond limit")
    if not raw:
        return []
    return [json.loads(line) for line in raw.decode("utf-8").split("\n")]
