import json
import os
import random
import sqlite3
import tempfile
import threading
import unittest

from rowsketch import wire
from rowsketch.baselines import bisection_diff
from rowsketch.cli import main as cli_main
from rowsketch.net import make_tcp_server, run_client
from rowsketch.rows import Fingerprinter, Source
from rowsketch.session import Client, Pacing, ProtocolError, Server, simulate
from rowsketch.synth import COLUMNS, make_table, mutate, write_csv

SALT = b"s" * 32


def canon(rows):
    return sorted(json.dumps(r, sort_keys=True) for r in rows)


class Tmp(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.d = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def csv(self, name, rows):
        p = os.path.join(self.d, name)
        write_csv(p, rows)
        return p


class TestRows(Tmp):
    def test_column_and_row_order_do_not_matter(self):
        fp = Fingerprinter(["id"], SALT)
        r = {"id": "1", "a": "x", "b": None}
        self.assertEqual(fp.symbol(r), fp.symbol({"b": None, "a": "x", "id": "1"}))
        self.assertNotEqual(fp.symbol(r), fp.symbol({"id": "1", "a": "x", "b": ""}))
        self.assertNotEqual(fp.symbol(r), fp.symbol({"id": "1", "a": "xb", "b": None} | {"b": ""}))

    def test_key_hash_shared_by_versions_of_a_row(self):
        fp = Fingerprinter(["id"], SALT)
        a, b = fp.symbol({"id": "7", "v": "1"}), fp.symbol({"id": "7", "v": "2"})
        self.assertEqual(a >> 64, b >> 64)
        self.assertNotEqual(a, b)

    def test_salt_changes_everything(self):
        r = {"id": "1"}
        self.assertNotEqual(Fingerprinter(["id"], SALT).symbol(r),
                            Fingerprinter(["id"], b"t" * 32).symbol(r))

    def test_csv_jsonl_sqlite_agree(self):
        rows = make_table(50, seed=3)
        pc = self.csv("t.csv", rows)
        pj = os.path.join(self.d, "t.jsonl")
        with open(pj, "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        pdb = os.path.join(self.d, "t.db")
        con = sqlite3.connect(pdb)
        con.execute(f"CREATE TABLE t ({', '.join(c + ' TEXT' for c in COLUMNS)})")
        con.executemany(f"INSERT INTO t VALUES ({','.join('?' * len(COLUMNS))})",
                        [tuple(r[c] for c in COLUMNS) for r in rows])
        con.commit()
        con.close()
        fp = Fingerprinter(["id"], SALT)
        sets = [{fp.symbol(r) for r in Source.open(p).rows()}
                for p in (pc, pj, pdb + "::t")]
        self.assertEqual(sets[0], sets[1])
        self.assertEqual(sets[0], sets[2])

    def test_missing_key_column(self):
        with self.assertRaises(KeyError):
            Fingerprinter(["nope"], SALT).symbol({"id": "1"})

    def test_sqlite_table_name_is_not_injectable(self):
        p = os.path.join(self.d, "x.db")
        sqlite3.connect(p).close()
        with self.assertRaises(ValueError):
            list(Source.open(p + '::t" ; DROP TABLE t; --').rows())


class TestWire(unittest.TestCase):
    def test_cells_roundtrip(self):
        rng = random.Random(1)
        cells = [(rng.getrandbits(128), rng.getrandbits(64), rng.randint(-10**9, 10**9))
                 for _ in range(50)]
        self.assertEqual(wire.dec_cells(wire.enc_cells(77, cells)), (77, cells))

    def test_stop_and_rows_roundtrip(self):
        self.assertEqual(wire.dec_stop(wire.enc_stop([1, 2 << 100], True)), ([1, 2 << 100], True))
        rows = [{"a": "é", "b": None}, {"a": "\n\"x"}]
        self.assertEqual(wire.dec_rows(wire.enc_rows(rows)), rows)
        self.assertEqual(wire.dec_rows(wire.enc_rows([])), [])

    def test_malformed_input_raises_value_error(self):
        rng = random.Random(2)
        good = wire.enc_cells(0, [(1, 2, 3)] * 3)
        for _ in range(300):
            bad = bytearray(good[:rng.randint(0, len(good))])
            if bad and rng.random() < 0.5:
                bad[rng.randrange(len(bad))] ^= 0xFF
            try:
                wire.dec_cells(bytes(bad))
            except ValueError:
                pass
        with self.assertRaises(ValueError):
            wire.unframe(wire.frame(wire.ACK, b"xx")[:-1])
        with self.assertRaises(ValueError):
            wire.dec_stop(b"\x00\x05")

    def test_decompression_bomb_is_bounded(self):
        import zlib
        bomb = zlib.compress(b"0" * 5_000_000)
        with self.assertRaises(ValueError):
            wire.dec_rows(bomb, limit=1_000_000)


class TestSession(Tmp):
    def run_case(self, server_rows, client_rows, pacing="stream", **kw):
        a = self.csv("a.csv", server_rows)
        b = self.csv("b.csv", client_rows)
        c = Client(Source.open(b), ["id"], pacing=Pacing(mode=pacing), **kw)
        s = Server(Source.open(a))
        st = simulate(c, s)
        return c, s, st

    def check_truth(self, c, server_rows, client_rows):
        S = {r["id"]: r for r in server_rows}
        C = {r["id"]: r for r in client_rows}
        res = c.result
        self.assertEqual({r["id"] for r in res.inserted}, S.keys() - C.keys())
        self.assertEqual({r["id"] for r in res.deleted}, C.keys() - S.keys())
        self.assertEqual({o["id"] for o, _ in res.updated},
                         {k for k in S.keys() & C.keys() if S[k] != C[k]})
        rows = list(c.patched_rows())
        self.assertEqual(canon(rows), canon(server_rows))
        self.assertTrue(c.verify(rows))

    def test_mixed_changes_both_pacings(self):
        base = make_table(3000, seed=1)
        other = mutate(base, updates=40, inserts=25, deletes=30, shuffle=True)
        for pacing in ("stream", "paced"):
            c, s, st = self.run_case(base, other, pacing)
            self.check_truth(c, base, other)
            self.assertFalse(c.result.fallback_full)
            self.assertLessEqual(s.total_scans, 2)

    def test_identical_and_reordered(self):
        base = make_table(2000, seed=2)
        c, s, st = self.run_case(base, list(reversed(base)), "paced")
        self.assertEqual(c.result.summary()["updated"], 0)
        self.assertEqual(c.result.cells_used, 1)
        self.check_truth(c, base, list(reversed(base)))

    def test_identical_copies_cost_one_scan_per_side(self):
        base = make_table(1000, seed=15)
        c, s, _ = self.run_case(base, list(reversed(base)), "paced")
        self.assertEqual((s.total_scans, c.total_scans), (1, 1))

    def test_empty_sides(self):
        base = make_table(300, seed=3)
        c, _, _ = self.run_case(base, [])
        self.check_truth(c, base, [])
        c, _, _ = self.run_case([], base)
        self.check_truth(c, [], base)

    def test_fallback_to_full_transfer_when_difference_is_huge(self):
        base = make_table(2000, seed=4)
        other = make_table(2000, seed=99)        # every row differs
        c, _, st = self.run_case(base, other)
        self.assertTrue(c.result.fallback_full)
        self.assertEqual(canon(c.patched_rows()), canon(base))
        self.assertTrue(c.verify(list(c.patched_rows())))

    def test_early_fallback_keeps_worst_case_near_full_transfer(self):
        from rowsketch.baselines import full_transfer_bytes
        base = make_table(4000, seed=12)
        other = mutate(base, updates=2000, seed=13)        # half the rows changed
        c, _, st = self.run_case(base, other, "paced")
        self.assertTrue(c.result.fallback_full)
        self.assertLess(len(c.dec), 300)                   # gave up early
        full = full_transfer_bytes(os.path.join(self.d, "a.csv"))
        self.assertLess(st.total_bytes, 1.3 * full)
        self.check_truth(c, base, other)

    def test_user_cell_limit_forces_fallback(self):
        base = make_table(1000, seed=5)
        other = mutate(base, updates=200)
        c, _, _ = self.run_case(base, other, max_cells=50)
        self.assertTrue(c.result.fallback_full)
        self.assertEqual(canon(c.patched_rows()), canon(base))

    def test_duplicate_keys_terminate(self):
        base = make_table(500, seed=6)
        dup = base + [dict(base[0])]               # identical duplicate row
        c, _, _ = self.run_case(dup, base)
        # Must terminate (decoded or full fallback) and never corrupt silently.
        rows = list(c.patched_rows())
        self.assertEqual(c.verify(rows), canon(rows) == canon(dup))

    def test_bytes_scale_with_difference_not_size(self):
        small = make_table(1000, seed=7)
        big = make_table(20000, seed=7)
        _, _, st_small = self.run_case(small, mutate(small, updates=10), "paced")
        _, _, st_big = self.run_case(big, mutate(big, updates=10), "paced")
        self.assertLess(st_big.total_bytes, 2 * st_small.total_bytes + 2000)

    def test_protocol_errors(self):
        s = Server(Source.open(self.csv("a.csv", make_table(5))))
        with self.assertRaises(ProtocolError):
            s.handle(wire.frame(wire.STOP, wire.enc_stop([], False)))
        out = s.handle(wire.frame(wire.HELLO_C, wire.enc_json({"v": 99})))
        self.assertEqual(wire.unframe(out[0])[0], wire.ERR)


class TestTcpAndCli(Tmp):
    def test_tcp_end_to_end(self):
        base = make_table(2000, seed=8)
        other = mutate(base, updates=5, inserts=5, deletes=5, shuffle=True)
        a, b = self.csv("a.csv", base), self.csv("b.csv", other)
        srv = make_tcp_server(Source.open(a), "127.0.0.1", 0)
        t = threading.Thread(target=srv.handle_request, daemon=True)
        t.start()
        c = Client(Source.open(b), ["id"], pacing=Pacing(mode="paced"))
        net = run_client(c, "127.0.0.1", srv.server_address[1])
        t.join(10)
        srv.server_close()
        self.assertEqual(canon(c.patched_rows()), canon(base))
        self.assertLess(net["bytes_received"], os.path.getsize(a) / 20)

    def test_cli_sketch_check_and_diff(self):
        base = make_table(1500, seed=9)
        other = mutate(base, updates=3, deletes=2)
        a, b = self.csv("a.csv", base), self.csv("b.csv", other)
        sk = os.path.join(self.d, "a.rsk")
        self.assertEqual(cli_main(["sketch", a, "--key", "id", "--cells", "64", "-o", sk]), 0)
        self.assertEqual(cli_main(["check", sk, b]), 0)
        self.assertEqual(cli_main(["check", sk, a]), 0)
        out = os.path.join(self.d, "patched.csv")
        self.assertEqual(cli_main(["diff", a, b, "--key", "id", "--out", out]), 0)
        self.assertEqual(canon(Source.open(out).rows()), canon(base))

    def test_cli_check_reports_undecodable(self):
        base = make_table(500, seed=10)
        a = self.csv("a.csv", base)
        b = self.csv("b.csv", mutate(base, updates=100))
        sk = os.path.join(self.d, "a.rsk")
        cli_main(["sketch", a, "--key", "id", "--cells", "16", "-o", sk])
        self.assertEqual(cli_main(["check", sk, b]), 1)


class TestBisectionBaseline(unittest.TestCase):
    def test_finds_same_keys(self):
        base = make_table(5000, seed=11)
        other = mutate(base, updates=20, inserts=5, deletes=5)
        fp = Fingerprinter(["id"], SALT)
        h = lambda r: fp.symbol(r) & ((1 << 64) - 1)
        for thr in (16384, 32):
            st, keys = bisection_diff(base, other, "id", h, threshold=thr)
            S = {r["id"]: r for r in base}
            C = {r["id"]: r for r in other}
            truth = {int(k) for k in S.keys() ^ C.keys()} | \
                    {int(k) for k in S.keys() & C.keys() if S[k] != C[k]}
            self.assertEqual(keys, truth)


if __name__ == "__main__":
    unittest.main()


class TestServeOnceSubprocess(Tmp):
    """Regression: `serve --once` used to exit before its session finished."""

    def test_serve_once_and_pull_as_separate_processes(self):
        import socket
        import subprocess
        import sys
        import time
        base = make_table(3000, seed=14)
        a = self.csv("a.csv", base)
        b = self.csv("b.csv", mutate(base, updates=9, shuffle=True))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, PYTHONPATH=root)
        srv = subprocess.Popen([sys.executable, "-m", "rowsketch", "serve", a, "--port", str(port),
                                "--once"], env=env, stderr=subprocess.PIPE)
        try:
            for _ in range(100):
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                    break
                except OSError:
                    time.sleep(0.05)
            # the probe connection above consumed --once; start a fresh server
            srv.wait(10)
            srv = subprocess.Popen([sys.executable, "-m", "rowsketch", "serve", a, "--port",
                                    str(port), "--once"], env=env, stderr=subprocess.PIPE)
            time.sleep(0.5)
            out = os.path.join(self.d, "synced.csv")
            r = subprocess.run([sys.executable, "-m", "rowsketch", "pull", f"127.0.0.1:{port}", b,
                                "--key", "id", "--paced", "--out", out],
                               env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(canon(Source.open(out).rows()), canon(base))
        finally:
            srv.kill()
            srv.wait()
