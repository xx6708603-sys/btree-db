"""Randomized operations checked against a dict model."""

import random
import unittest

from helpers import TempDBMixin


class TestRandomModel(TempDBMixin, unittest.TestCase):
    def _run_random(self, seed: int, ops: int, keyspace: int) -> dict:
        rng = random.Random(seed)
        model: dict[str, str] = {}
        for step in range(ops):
            key = f"k{rng.randrange(keyspace):04d}"
            action = rng.random()
            if action < 0.55:
                value = f"v{rng.randrange(10**6)}"
                self.db.put(key, value)
                model[key] = value
            elif action < 0.85:
                existed = key in model
                self.assertEqual(self.db.delete(key), existed, f"step {step}")
                model.pop(key, None)
            else:
                self.assertEqual(self.db.get(key), model.get(key), f"step {step}")
            if step % 200 == 199:
                self.assertModelEqual(model)
        self.assertModelEqual(model)
        return model

    def test_random_ops_small_keyspace(self):
        # Small keyspace => frequent updates, borrows, and merges.
        self._run_random(seed=42, ops=3000, keyspace=120)

    def test_random_ops_large_keyspace(self):
        self._run_random(seed=7, ops=3000, keyspace=5000)

    def test_random_ops_survive_reopen(self):
        model = self._run_random(seed=1234, ops=1500, keyspace=300)
        self.reopen()
        self.assertModelEqual(model)

    def test_random_range_scans_match_model(self):
        rng = random.Random(99)
        model: dict[str, str] = {}
        for _ in range(500):
            key = f"k{rng.randrange(400):04d}"
            value = str(rng.randrange(1000))
            self.db.put(key, value)
            model[key] = value
        for _ in range(50):
            lo = f"k{rng.randrange(400):04d}"
            hi = f"k{rng.randrange(400):04d}"
            if lo > hi:
                lo, hi = hi, lo
            expected = [(k, model[k]) for k in sorted(model) if lo <= k <= hi]
            self.assertEqual(list(self.db.range_scan(lo, hi)), expected)

    def test_random_transactional_batches(self):
        rng = random.Random(2024)
        model: dict[str, str] = {}
        for batch in range(30):
            keys = [f"b{batch}-{i:02d}" for i in range(20)]
            commit = rng.random() < 0.7
            try:
                with self.db.transaction():
                    for key in keys:
                        self.db.put(key, key.upper())
                    if not commit:
                        raise RuntimeError("abort batch")
            except RuntimeError:
                pass
            if commit:
                for key in keys:
                    model[key] = key.upper()
            self.assertModelEqual(model)


if __name__ == "__main__":
    unittest.main()
