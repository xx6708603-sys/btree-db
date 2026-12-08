"""File persistence, reopen, and corruption handling."""

import os
import unittest

from btree_db import BTreeDB, CorruptFileError
from helpers import TempDBMixin


class TestPersistence(TempDBMixin, unittest.TestCase):
    def test_reopen_preserves_data(self):
        model = {}
        for i in range(100):
            key = f"k{i:03d}"
            self.db.put(key, f"v{i}")
            model[key] = f"v{i}"
        self.reopen()
        self.assertModelEqual(model)

    def test_reopen_preserves_deletions_and_updates(self):
        for i in range(50):
            self.db.put(f"k{i:02d}", str(i))
        self.db.put("k10", "updated")
        self.db.delete("k20")
        self.reopen()
        self.assertEqual(self.db.get("k10"), "updated")
        self.assertIsNone(self.db.get("k20"))
        self.assertEqual(len(self.db), 49)
        self.db.validate()

    def test_multiple_reopen_cycles(self):
        for cycle in range(5):
            self.db.put(f"cycle{cycle}", str(cycle))
            self.reopen()
            self.assertEqual(self.db.get(f"cycle{cycle}"), str(cycle))
        self.assertEqual(len(self.db), 5)

    def test_header_parameters_win_on_reopen(self):
        self.db.put("a", "1")
        self.db.close()
        self.db = BTreeDB(self.db_path)  # no params: read from header
        stats = self.db.stats()
        self.assertEqual(stats["page_size"], 512)
        self.assertEqual(stats["max_keys"], 4)

    def test_parameter_mismatch_rejected(self):
        self.db.put("a", "1")
        self.db.close()
        with self.assertRaises(ValueError):
            BTreeDB(self.db_path, page_size=1024)
        with self.assertRaises(ValueError):
            BTreeDB(self.db_path, max_keys=8)
        self.db = BTreeDB(self.db_path)  # matching reopen still works

    def test_file_size_is_page_multiple(self):
        for i in range(100):
            self.db.put(f"k{i:03d}", str(i))
        self.db.flush()
        size = os.path.getsize(self.db_path)
        self.assertEqual(size % 512, 0)
        self.assertGreater(size, 512)

    def test_context_manager_closes_and_flushes(self):
        path = os.path.join(self._tmpdir, "ctx.db")
        with BTreeDB(path, page_size=512, max_keys=4) as db:
            db.put("a", "1")
        with BTreeDB(path) as db:
            self.assertEqual(db.get("a"), "1")

    def test_operations_after_close_raise(self):
        self.db.close()
        with self.assertRaises(ValueError):
            self.db.put("a", "1")
        with self.assertRaises(ValueError):
            self.db.get("a")
        self.db.close()  # close is idempotent
        self.db = BTreeDB(self.db_path)  # for tearDown

    def test_invalid_creation_parameters(self):
        path = os.path.join(self._tmpdir, "bad.db")
        with self.assertRaises(ValueError):
            BTreeDB(path, page_size=64)
        with self.assertRaises(ValueError):
            BTreeDB(path, max_keys=2)


class TestCorruption(unittest.TestCase):
    def _write(self, data: bytes) -> str:
        import tempfile

        path = os.path.join(tempfile.mkdtemp(), "c.db")
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_garbage_file_rejected(self):
        path = self._write(b"not a database at all" * 10)
        with self.assertRaises(CorruptFileError):
            BTreeDB(path)

    def test_truncated_file_rejected(self):
        import tempfile

        path = os.path.join(tempfile.mkdtemp(), "t.db")
        db = BTreeDB(path, page_size=512, max_keys=4)
        for i in range(50):
            db.put(f"k{i:02d}", str(i))
        db.close()
        with open(path, "r+b") as fh:
            fh.truncate(600)  # keep header, cut data pages
        with self.assertRaises(CorruptFileError):
            BTreeDB(path)

    def test_empty_file_is_created_fresh(self):
        path = self._write(b"")
        db = BTreeDB(path, page_size=512, max_keys=4)
        db.put("a", "1")
        self.assertEqual(db.get("a"), "1")
        db.close()


if __name__ == "__main__":
    unittest.main()
