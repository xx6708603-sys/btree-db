"""Transactional insert/delete: commit, rollback, savepoints, autocommit."""

import os
import unittest

from btree_db import BTreeDB, TransactionError
from helpers import TempDBMixin


class TestTransactions(TempDBMixin, unittest.TestCase):
    def test_transaction_commits(self):
        with self.db.transaction():
            self.db.put("a", "1")
            self.db.put("b", "2")
        self.assertEqual(self.db.get("a"), "1")
        self.reopen()
        self.assertModelEqual({"a": "1", "b": "2"})

    def test_transaction_rolls_back_on_exception(self):
        self.db.put("keep", "0")
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                self.db.put("temp", "x")
                self.db.delete("keep")
                raise RuntimeError("boom")
        self.assertModelEqual({"keep": "0"})
        self.reopen()
        self.assertModelEqual({"keep": "0"})

    def test_explicit_begin_rollback(self):
        self.db.put("a", "1")
        self.db.begin()
        self.db.put("b", "2")
        self.db.put("a", "changed")
        self.db.rollback()
        self.assertModelEqual({"a": "1"})

    def test_explicit_begin_commit(self):
        self.db.begin()
        self.db.put("a", "1")
        self.db.commit()
        self.reopen()
        self.assertModelEqual({"a": "1"})

    def test_nested_savepoint_rollback(self):
        self.db.put("base", "0")
        with self.db.transaction():
            self.db.put("outer", "1")
            with self.assertRaises(RuntimeError):
                with self.db.transaction():
                    self.db.put("inner", "2")
                    raise RuntimeError("inner fails")
            # Inner rollback must not undo the outer write.
            self.assertIsNone(self.db.get("inner"))
            self.assertEqual(self.db.get("outer"), "1")
        self.assertModelEqual({"base": "0", "outer": "1"})

    def test_rollback_restores_splits_and_merges(self):
        for i in range(50):
            self.db.put(f"k{i:02d}", str(i))
        height_before = self.db.stats()["height"]
        self.db.begin()
        for i in range(50, 150):  # force many splits
            self.db.put(f"k{i:03d}", str(i))
        for i in range(40):  # force merges
            self.db.delete(f"k{i:02d}")
        self.db.rollback()
        self.assertEqual(self.db.stats()["height"], height_before)
        self.assertModelEqual({f"k{i:02d}": str(i) for i in range(50)})
        self.reopen()
        self.assertModelEqual({f"k{i:02d}": str(i) for i in range(50)})

    def test_commit_without_begin_raises(self):
        with self.assertRaises(TransactionError):
            self.db.commit()

    def test_rollback_without_begin_raises(self):
        with self.assertRaises(TransactionError):
            self.db.rollback()

    def test_close_rolls_back_open_transaction(self):
        self.db.put("a", "1")
        self.db.begin()
        self.db.put("b", "2")
        self.db.close()  # open transaction is rolled back, not committed
        self.db = BTreeDB(self.db_path)
        self.assertModelEqual({"a": "1"})


class TestAutocommitModes(unittest.TestCase):
    def test_autocommit_off_defers_until_flush(self):
        import tempfile

        path = os.path.join(tempfile.mkdtemp(), "m.db")
        db = BTreeDB(path, page_size=512, max_keys=4, autocommit=False)
        db.put("a", "1")
        # A second handle reads only what is on disk: nothing flushed yet
        # beyond creation, so "a" is not visible there.
        other = BTreeDB(path)
        self.assertIsNone(other.get("a"))
        other.close()
        db.flush()
        other = BTreeDB(path)
        self.assertEqual(other.get("a"), "1")
        other.close()
        db.close()

    def test_autocommit_on_persists_each_write(self):
        import tempfile

        path = os.path.join(tempfile.mkdtemp(), "m.db")
        db = BTreeDB(path, page_size=512, max_keys=4)
        db.put("a", "1")
        other = BTreeDB(path)
        self.assertEqual(other.get("a"), "1")
        other.close()
        db.close()


if __name__ == "__main__":
    unittest.main()
