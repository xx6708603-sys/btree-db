"""Page split/merge correctness and delete rebalancing."""

import unittest

from helpers import TempDBMixin


class TestSplits(TempDBMixin, unittest.TestCase):
    def test_sequential_inserts_split_and_grow(self):
        model = {}
        for i in range(200):
            key = f"k{i:04d}"
            self.db.put(key, str(i))
            model[key] = str(i)
            if i % 25 == 0:
                self.db.validate()
        self.assertModelEqual(model)
        stats = self.db.stats()
        self.assertGreaterEqual(stats["height"], 3)
        self.assertGreater(stats["leaf_pages"], 10)

    def test_reverse_inserts(self):
        model = {}
        for i in reversed(range(200)):
            key = f"k{i:04d}"
            self.db.put(key, str(i))
            model[key] = str(i)
        self.assertModelEqual(model)

    def test_insert_into_middle_repeatedly(self):
        model = {}
        for i in range(100):
            key = f"m{i % 10}-{i:03d}"
            self.db.put(key, str(i))
            model[key] = str(i)
        self.assertModelEqual(model)

    def test_root_split_at_max_keys_plus_one(self):
        # max_keys=4: the 5th key must split the root leaf.
        for i in range(4):
            self.db.put(f"k{i}", str(i))
        self.assertEqual(self.db.stats()["height"], 1)
        self.db.put("k4", "4")
        self.assertEqual(self.db.stats()["height"], 2)
        self.db.validate()


class TestMergesAndRebalance(TempDBMixin, unittest.TestCase):
    def _fill(self, n=200):
        model = {}
        for i in range(n):
            key = f"k{i:04d}"
            self.db.put(key, str(i))
            model[key] = str(i)
        return model

    def test_delete_forward_shrinks_tree(self):
        model = self._fill()
        for i in range(200):
            key = f"k{i:04d}"
            self.assertTrue(self.db.delete(key))
            del model[key]
            if i % 20 == 0:
                self.db.validate()
        self.assertModelEqual(model)
        self.assertEqual(self.db.stats()["height"], 1)
        self.assertEqual(len(self.db), 0)

    def test_delete_reverse(self):
        model = self._fill()
        for i in reversed(range(200)):
            key = f"k{i:04d}"
            self.assertTrue(self.db.delete(key))
            del model[key]
        self.assertModelEqual(model)
        self.assertEqual(self.db.stats()["height"], 1)

    def test_delete_every_other_then_rest(self):
        model = self._fill()
        for i in range(0, 200, 2):
            self.db.delete(f"k{i:04d}")
            del model[f"k{i:04d}"]
        self.assertModelEqual(model)  # borrow/merge paths exercised here
        for i in range(1, 200, 2):
            self.db.delete(f"k{i:04d}")
            del model[f"k{i:04d}"]
        self.assertModelEqual(model)

    def test_delete_smallest_key_repeatedly(self):
        # Deleting the global minimum forces separator updates up the tree.
        model = self._fill(100)
        while model:
            smallest = min(model)
            self.assertTrue(self.db.delete(smallest))
            del model[smallest]
            self.db.validate()
        self.assertEqual(len(self.db), 0)

    def test_delete_largest_key_repeatedly(self):
        model = self._fill(100)
        while model:
            largest = max(model)
            self.assertTrue(self.db.delete(largest))
            del model[largest]
            self.db.validate()
        self.assertEqual(len(self.db), 0)

    def test_merges_free_pages_and_splits_reuse_them(self):
        self._fill(200)
        pages_when_full = self.db.stats()["pages"]
        for i in range(190):
            self.db.delete(f"k{i:04d}")
        stats = self.db.stats()
        self.assertGreater(stats["free_pages"], 0)
        # Re-inserting should reuse freed pages rather than only growing.
        for i in range(190):
            self.db.put(f"k{i:04d}", str(i))
        self.db.validate()
        self.assertLessEqual(self.db.stats()["pages"], pages_when_full + 2)

    def test_interleaved_insert_delete_keeps_invariants(self):
        model = {}
        for round_no in range(10):
            for i in range(30):
                key = f"r{round_no}-{i:02d}"
                self.db.put(key, str(i))
                model[key] = str(i)
            self.db.validate()
            for i in range(0, 30, 3):
                key = f"r{round_no}-{i:02d}"
                self.db.delete(key)
                del model[key]
            self.assertModelEqual(model)


class TestDifferentOrders(unittest.TestCase):
    def test_orders_3_to_9(self):
        import os
        import tempfile

        from btree_db import BTreeDB

        for max_keys in (3, 4, 5, 6, 7, 9):
            with self.subTest(max_keys=max_keys):
                path = os.path.join(tempfile.mkdtemp(), "t.db")
                db = BTreeDB(path, page_size=1024, max_keys=max_keys)
                model = {}
                for i in range(150):
                    key = f"k{i:03d}"
                    db.put(key, str(i))
                    model[key] = str(i)
                db.validate()
                for i in range(0, 150, 2):
                    db.delete(f"k{i:03d}")
                    del model[f"k{i:03d}"]
                db.validate()
                self.assertEqual(dict(db.items()), model)
                db.close()
                db = BTreeDB(path)
                self.assertEqual(dict(db.items()), model)
                db.validate()
                db.close()


if __name__ == "__main__":
    unittest.main()
