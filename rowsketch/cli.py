"""Command line interface:  python -m rowsketch <command> ..."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading

from . import __version__, wire
from .riblt import Decoder, WindowedEncoder, encode_window
from .rows import Fingerprinter, Source, symbols, write_rows
from .session import Client, Pacing, Server, simulate

SKETCH_MAGIC = b"RSK1"


def _key(s: str) -> list[str]:
    return [k for k in s.split(",") if k]


def _report(client: Client, limit: int = 20) -> dict:
    res = client.result
    kc = client.key_cols

    def keys(rows):
        return [{k: r.get(k) for k in kc} for r in rows[:limit]]
    return {**res.summary(),
            "examples": {"inserted": keys(res.inserted),
                         "updated": keys([new or old for old, new in res.updated]),
                         "deleted": keys(res.deleted)}}


def _finish(client: Client, args) -> int:
    rep = _report(client)
    if getattr(args, "out", None):
        rows = list(client.patched_rows())
        ok = client.verify(rows)
        write_rows(args.out, iter(rows), client.columns or Source.open(args.local).columns())
        rep["patched_file"] = args.out
        rep["verified_against_server_digest"] = ok
        if not ok:
            print(json.dumps(rep, indent=2))
            print("error: patched rows do not match the server digest", file=sys.stderr)
            return 2
    print(json.dumps(rep, indent=2))
    return 0


def cmd_serve(args) -> int:
    from .net import make_tcp_server
    src = Source.open(args.source)
    srv = make_tcp_server(src, args.host, args.port, threaded=not args.once,
                          first_window=args.window)
    print(f"rowsketch {__version__} serving {args.source} on {args.host}:{srv.server_address[1]}",
          file=sys.stderr)
    try:
        if args.once:
            srv.handle_request()
        else:
            srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def cmd_pull(args) -> int:
    from .net import run_client
    host, _, port = args.remote.rpartition(":")
    client = Client(Source.open(args.local), _key(args.key),
                    pacing=Pacing(mode="paced" if args.paced else "stream"),
                    first_window=args.window, max_cells=args.max_cells)
    net = run_client(client, host or "127.0.0.1", int(port))
    print(json.dumps({"network": net}), file=sys.stderr)
    return _finish(client, args)


def cmd_diff(args) -> int:
    """Diff two local sources through the real protocol on a simulated link."""
    client = Client(Source.open(args.local), _key(args.key), first_window=args.window,
                    pacing=Pacing(mode="paced" if args.paced else "stream"))
    server = Server(Source.open(args.remote), first_window=args.window)
    st = simulate(client, server, rtt=args.rtt, bandwidth_bps=args.bandwidth)
    print(json.dumps({"simulated_link": {
        "bytes_total": st.total_bytes, "bytes_server_to_client": st.bytes_s2c,
        "bytes_client_to_server": st.bytes_c2s, "seconds": round(st.finish_time, 3),
        "rtt": args.rtt, "bandwidth_bps": args.bandwidth}}), file=sys.stderr)
    return _finish(client, args)


def cmd_sketch(args) -> int:
    """Write a fixed-size sketch file for offline (sneakernet/email) checks."""
    salt = bytes.fromhex(args.salt) if args.salt else os.urandom(32)
    fp = Fingerprinter(_key(args.key), salt)
    w = encode_window(symbols(Source.open(args.source), fp), 0, args.cells)
    cells = list(zip(w.sums, w.chks, w.cnts))
    hdr = wire.enc_json({"key": _key(args.key), "salt": salt.hex(), "cells": len(cells)})
    with open(args.output, "wb") as f:
        f.write(SKETCH_MAGIC + len(hdr).to_bytes(4, "big") + hdr + wire.enc_cells(0, cells))
    print(json.dumps({"sketch": args.output, "cells": len(cells),
                      "bytes": os.path.getsize(args.output), "rows": w.cnts[0]}))
    return 0


def cmd_check(args) -> int:
    """Decode a sketch file against a local source: which local rows differ?"""
    with open(args.sketch, "rb") as f:
        data = f.read()
    if data[:4] != SKETCH_MAGIC:
        print("error: not a rowsketch sketch file", file=sys.stderr)
        return 2
    n = int.from_bytes(data[4:8], "big")
    hdr = wire.dec_json(data[8:8 + n])
    _, cells = wire.dec_cells(data[8 + n:])
    fp = Fingerprinter(hdr["key"], bytes.fromhex(hdr["salt"]))
    src = Source.open(args.local)
    enc = WindowedEncoder(lambda: symbols(src, fp), first=len(cells))
    dec = Decoder()
    for i, c in enumerate(cells):
        if dec.add(c, enc.cell(i)):
            break
    out = {"decoded": dec.decoded, "cells_used": len(dec), "cells_available": len(cells)}
    if dec.decoded:
        kmask = ((1 << 64) - 1) << 64
        rk = {s & kmask for s in dec.remote_only}
        lo = set(dec.local_only)
        changed, extra = [], []
        for r in src.rows():
            s = fp.symbol(r)
            if s in lo:
                (changed if s & kmask in rk else extra).append({k: r[k] for k in hdr["key"]})
        out.update({"identical": not rk and not lo,
                    "rows_changed_locally": changed[:50], "rows_only_local": extra[:50],
                    "rows_missing_locally": len(rk) - len(changed)})
    else:
        out["hint"] = "difference larger than the sketch; regenerate with more --cells"
    print(json.dumps(out, indent=2))
    return 0 if dec.decoded else 1


def cmd_demo(args) -> int:
    from .net import make_tcp_server, run_client
    from .synth import make_table, mutate, write_csv
    d = tempfile.mkdtemp(prefix="rowsketch-demo-")
    a, b = os.path.join(d, "hq.csv"), os.path.join(d, "field.csv")
    base = make_table(args.rows, seed=7)
    write_csv(a, base)
    write_csv(b, mutate(base, updates=25, inserts=10, deletes=15, shuffle=True, seed=8))
    print(f"demo data in {d}: hq.csv (server, {args.rows} rows) and field.csv "
          f"(client: 25 edits, 10 extra rows, 15 missing rows, rows shuffled)")
    srv = make_tcp_server(Source.open(a), "127.0.0.1", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.handle_request, daemon=True).start()
    client = Client(Source.open(b), ["id"])
    net = run_client(client, "127.0.0.1", port)
    srv.server_close()
    out = os.path.join(d, "field.synced.csv")
    rows = list(client.patched_rows())
    write_rows(out, iter(rows), client.columns)
    full = os.path.getsize(a)
    print(json.dumps({"result": client.result.summary(), "network": net,
                      "server_file_bytes": full,
                      "verified_against_server_digest": client.verify(rows),
                      "patched_file": out}, indent=2))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="rowsketch", description=(
        "Reconcile two copies of a table (CSV / JSONL / SQLite) by sending data "
        "proportional to their difference, not their size."))
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, window=True):
        sp.add_argument("--key", required=True, help="comma-separated key column(s)")
        if window:
            sp.add_argument("--window", type=int, default=4096,
                            help="coded symbols computed per scan (memory bound)")

    sp = sub.add_parser("serve", help="serve a source to pulling clients over TCP")
    sp.add_argument("source")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=7878)
    sp.add_argument("--window", type=int, default=4096)
    sp.add_argument("--once", action="store_true", help="exit after one session")
    sp.set_defaults(fn=cmd_serve)

    sp = sub.add_parser("pull", help="diff (and optionally patch) a local copy against a server")
    sp.add_argument("remote", help="host:port")
    sp.add_argument("local")
    common(sp)
    sp.add_argument("--out", help="write the server's version of the table here")
    sp.add_argument("--paced", action="store_true", help="minimise bytes rather than time")
    sp.add_argument("--max-cells", type=int, help="give up and fetch everything beyond this")
    sp.set_defaults(fn=cmd_pull)

    sp = sub.add_parser("diff", help="diff two local sources via a simulated link")
    sp.add_argument("remote", help="the authoritative copy")
    sp.add_argument("local")
    common(sp)
    sp.add_argument("--out")
    sp.add_argument("--paced", action="store_true")
    sp.add_argument("--rtt", type=float, default=0.1)
    sp.add_argument("--bandwidth", type=float, default=1e6, help="bits per second")
    sp.set_defaults(fn=cmd_diff)

    sp = sub.add_parser("sketch", help="write an offline sketch file")
    sp.add_argument("source")
    common(sp, window=False)
    sp.add_argument("--cells", type=int, default=2048)
    sp.add_argument("--salt", help="hex salt (default: random, stored in the file)")
    sp.add_argument("-o", "--output", required=True)
    sp.set_defaults(fn=cmd_sketch)

    sp = sub.add_parser("check", help="check a local source against a sketch file")
    sp.add_argument("sketch")
    sp.add_argument("local")
    sp.set_defaults(fn=cmd_check)

    sp = sub.add_parser("demo", help="self-contained demo over localhost TCP")
    sp.add_argument("--rows", type=int, default=20000)
    sp.set_defaults(fn=cmd_demo)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
