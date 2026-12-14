"""E5: how often does the early-exit estimator abandon a session that would
have decoded within budget?  (A false fallback costs one full transfer.)"""
import os, sys, tempfile, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from rowsketch.rows import Source
from rowsketch.session import Client, Pacing, Server, simulate, CELL_WIRE_BYTES
from rowsketch.synth import make_table, mutate, write_csv

n = 10_000
base = make_table(n, seed=31)
out = []
with tempfile.TemporaryDirectory() as d:
    a = os.path.join(d, "a.csv"); write_csv(a, base)
    limit = os.path.getsize(a) // (3 * CELL_WIRE_BYTES)
    for upd in (250, 500, 1000, 1500, 2000, 2500, 3000, 4000):
        fb = 0; trials = 12
        for t in range(trials):
            b = os.path.join(d, "b.csv"); write_csv(b, mutate(base, updates=upd, seed=100 + t))
            c = Client(Source.open(b), ["id"], pacing=Pacing(mode="paced"), salt=bytes([t]) * 16)
            simulate(c, Server(Source.open(a), salt=b"s" * 16))
            fb += c.result.fallback_full
        dsym = 2 * upd
        row = {"updates": upd, "symbol_difference": dsym, "cells_needed_approx": int(1.4 * dsym),
               "cell_budget": limit, "fallback_rate": round(fb / trials, 2)}
        out.append(row); print(json.dumps(row), flush=True)
os.makedirs(os.path.join(os.path.dirname(__file__), "results"), exist_ok=True)
json.dump(out, open(os.path.join(os.path.dirname(__file__), "results", "false_fallback.json"), "w"), indent=1)
