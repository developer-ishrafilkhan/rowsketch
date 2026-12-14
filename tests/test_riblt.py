import random
import unittest

from rowsketch import riblt
from rowsketch.baselines import IncrementalEncoder
from rowsketch.riblt import (Decoder, WindowedEncoder, encode_window, estimate_difference,
                             indices_below, set_digest)


def rand_syms(rng, n):
    return [rng.getrandbits(128) for _ in range(n)]


def reconcile(remote, local, first=64):
    er = WindowedEncoder(lambda: iter(remote), first=first)
    el = WindowedEncoder(lambda: iter(local), first=first)
    dec = Decoder()
    i = 0
    while not dec.add(er.cell(i), el.cell(i)):
        i += 1
        if i > 10 * (len(remote) + len(local)) + 100:
            raise AssertionError("did not decode")
    return dec


class TestMapping(unittest.TestCase):
    def test_every_symbol_maps_to_cell_zero_and_indices_increase(self):
        rng = random.Random(0)
        for s in rand_syms(rng, 200):
            idx = indices_below(s, 10_000)
            self.assertEqual(idx[0], 0)
            self.assertTrue(all(b > a for a, b in zip(idx, idx[1:])))

    def test_mapping_density_matches_1_over_1_plus_i_half(self):
        rng = random.Random(1)
        syms = rand_syms(rng, 4000)
        hits = [0] * 64
        for s in syms:
            for i in indices_below(s, 64):
                hits[i] += 1
        for i in (1, 2, 8, 32, 63):
            expected = 1 / (1 + i / 2)
            self.assertAlmostEqual(hits[i] / len(syms), expected, delta=0.04)

    def test_step_never_stalls(self):
        # prng values whose float rounds to 2**64 would give gap 0 in the reference
        for prng in ((1 << 64) - 1, (1 << 64) - 2):
            for idx in (0, 5, 1000):
                nxt, _ = riblt._step(idx, (prng * pow(riblt._MULT, -1, 1 << 64)) % (1 << 64))
                self.assertGreater(nxt, idx)


class TestWindowedEncoder(unittest.TestCase):
    def test_windows_are_slices_of_the_same_stream(self):
        rng = random.Random(2)
        syms = rand_syms(rng, 500)
        whole = encode_window(iter(syms), 0, 300)
        part = encode_window(iter(syms), 100, 250)
        self.assertEqual(part.sums, whole.sums[100:250])
        self.assertEqual(part.chks, whole.chks[100:250])
        self.assertEqual(part.cnts, whole.cnts[100:250])

    def test_identical_to_reference_style_incremental_encoder(self):
        rng = random.Random(3)
        syms = rand_syms(rng, 1000)
        inc = IncrementalEncoder(iter(syms))
        win = WindowedEncoder(lambda: iter(syms), first=16, growth=2)
        for i in range(700):
            self.assertEqual(inc.produce(), win.cell(i), f"cell {i}")
        self.assertGreater(win.scans, 1)

    def test_order_independent(self):
        rng = random.Random(4)
        syms = rand_syms(rng, 300)
        shuffled = syms[:]
        rng.shuffle(shuffled)
        a = encode_window(iter(syms), 0, 100)
        b = encode_window(iter(shuffled), 0, 100)
        self.assertEqual((a.sums, a.chks, a.cnts), (b.sums, b.chks, b.cnts))

    def test_rejects_bad_ranges(self):
        with self.assertRaises(ValueError):
            encode_window(iter([]), 5, 5)
        with self.assertRaises(ValueError):
            WindowedEncoder(lambda: iter([]), first=0)


class TestDecoder(unittest.TestCase):
    def test_exact_recovery_across_difference_sizes(self):
        rng = random.Random(5)
        common = rand_syms(rng, 3000)
        for d in (0, 1, 2, 3, 7, 40, 300, 1500):
            a = rand_syms(rng, d // 2)
            b = rand_syms(rng, d - d // 2)
            dec = reconcile(common + a, common + b)
            self.assertEqual(set(dec.remote_only), set(a), d)
            self.assertEqual(set(dec.local_only), set(b), d)

    def test_one_sided_and_disjoint(self):
        rng = random.Random(6)
        x = rand_syms(rng, 200)
        dec = reconcile(x, [])
        self.assertEqual(set(dec.remote_only), set(x))
        dec = reconcile([], x)
        self.assertEqual(set(dec.local_only), set(x))
        y = rand_syms(rng, 150)
        dec = reconcile(x, y)
        self.assertEqual((set(dec.remote_only), set(dec.local_only)), (set(x), set(y)))

    def test_identical_sets_decode_at_first_cell(self):
        rng = random.Random(7)
        x = rand_syms(rng, 1000)
        self.assertEqual(len(reconcile(x, list(reversed(x)))), 1)

    def test_many_trials_never_wrong(self):
        rng = random.Random(8)
        for _ in range(60):
            common = rand_syms(rng, rng.randint(0, 400))
            a = rand_syms(rng, rng.randint(0, 30))
            b = rand_syms(rng, rng.randint(0, 30))
            dec = reconcile(common + a, common + b, first=rng.choice([1, 4, 64]))
            self.assertEqual(set(dec.remote_only), set(a))
            self.assertEqual(set(dec.local_only), set(b))

    def test_set_digest_equals_cell_zero(self):
        rng = random.Random(9)
        x = rand_syms(rng, 100)
        w = encode_window(iter(x), 0, 1)
        self.assertEqual(set_digest(x), (w.sums[0], w.chks[0], w.cnts[0]))


class TestEstimator(unittest.TestCase):
    def test_estimate_within_factor_three(self):
        rng = random.Random(10)
        for d, balanced in ((50, True), (2000, True), (2000, False), (20000, True)):
            common = rand_syms(rng, 500)
            a = rand_syms(rng, d // 2 if balanced else d)
            b = rand_syms(rng, d // 2 if balanced else 0)
            wa = encode_window(iter(common + a), 0, 128)
            wb = encode_window(iter(common + b), 0, 128)
            est = estimate_difference([x - y for x, y in zip(wa.cnts, wb.cnts)])
            self.assertTrue(d / 3 <= est <= 3 * d, (d, balanced, est))

    def test_estimate_zero_for_identical(self):
        self.assertEqual(estimate_difference([0] * 64), 0.0)
        self.assertEqual(estimate_difference([]), 0.0)


if __name__ == "__main__":
    unittest.main()
