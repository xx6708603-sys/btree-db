"""Basic CRUD, mapping protocol, and range-scan behaviour."""

import unittest

from btree_db import PageOverflowError
from helpers import TempDBMixin


class TestBasic(TempDBMixin, unittest.TestCase):
    def test_empty_database(self):
        self.assertEqual(len(self.db), 0)
        self.assertIsNone(self.db.get("nope"))
        self.assertEqual(self.db.get("nope", "fallback"), "fallback")
        self.assertEqual(list(self.db.items()), [])
        self.assertEqual(list(self.db.range_scan()), [])
        self.assertNotIn("nope", self.db)
        self.assertFalse(self.db.delete("nope"))
        self.db.validate()

    def test_put_get_update(self):
        self.db.put("a", "1")
        self.assertEqual(self.db.get("a"), "1")
        self.db.put("a", "2")  # update in place
        self.assertEqual(self.db.get("a"), "2")
        self.assertEqual(len(self.db), 1)
        self.assertIn("a", self.db)

    def test_mapping_protocol(self):
        self.db["x"] = "10"
        self.assertEqual(self.db["x"], "10")
        del self.db["x"]
        self.assertNotIn("x", self.db)
        with self.assertRaises(KeyError):
            _ = self.db["x"]
        with self.assertRaises(KeyError):
            del self.db["x"]

    def test_delete_existing_and_missing(self):
        for i in range(20):
            self.db.put(f"k{i:02d}", str(i))
        self.assertTrue(self.db.delete("k07"))
        self.assertFalse(self.db.delete("k07"))
        self.assertIsNone(self.db.get("k07"))
        self.assertModelEqual({f"k{i:02d}": str(i) for i in range(20) if i != 7})

    def test_type_errors(self):
        with self.assertRaises(TypeError):
            self.db.put(1, "v")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            self.db.put("k", 2)  # type: ignore[arg-type]

    def test_unicode_keys_and_values(self):
        self.db.put("键", "值✓")
        self.db.put("emoji", "🚀")
        self.assertEqual(self.db.get("键"), "值✓")
        self.assertEqual(self.db.get("emoji"), "🚀")
        self.reopen()
        self.assertEqual(self.db.get("键"), "值✓")

    def test_empty_string_key_and_value(self):
        self.db.put("", "empty key")
        self.db.put("k", "")
        self.assertEqual(self.db.get(""), "empty key")
        self.assertEqual(self.db.get("k"), "")
        self.assertIn("k", self.db)  # empty value still counts as present
        self.db.validate()

    def test_oversized_value_rejected_atomically(self):
        self.db.put("ok", "v")
        with self.assertRaises(PageOverflowError):
            self.db.put("big", "x" * 5000)
        # The failed put must leave the tree untouched.
        self.assertModelEqual({"ok": "v"})
        self.reopen()
        self.assertModelEqual({"ok": "v"})


class TestRangeScan(TempDBMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for i in range(30):
            self.db.put(f"k{i:02d}", str(i))

    def test_full_scan_is_sorted(self):
        keys = list(self.db.keys())
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(keys), 30)

    def test_bounded_scan_inclusive(self):
        got = [k for k, _ in self.db.range_scan("k05", "k09")]
        self.assertEqual(got, [f"k{i:02d}" for i in range(5, 10)])

    def test_unbounded_sides(self):
        self.assertEqual(
            [k for k, _ in self.db.range_scan(end="k02")], ["k00", "k01", "k02"]
        )
        self.assertEqual(
            [k for k, _ in self.db.range_scan(start="k28")], ["k28", "k29"]
        )

    def test_scan_bounds_between_keys(self):
        got = [k for k, _ in self.db.range_scan("k055", "k085")]
        self.assertEqual(got, ["k06", "k07", "k08"])

    def test_empty_ranges(self):
        self.assertEqual(list(self.db.range_scan("k10", "k05")), [])
        self.assertEqual(list(self.db.range_scan("zzz")), [])
        self.assertEqual(list(self.db.range_scan(end="a")), [])

    def test_scan_values_match(self):
        for key, value in self.db.range_scan("k10", "k12"):
            self.assertEqual(value, str(int(key[1:])))

    def test_prefix_scan(self):
        self.db.put("user:1", "a")
        self.db.put("user:2", "b")
        self.db.put("admin:1", "c")
        got = list(self.db.prefix_scan("user:"))
        self.assertEqual(got, [("user:1", "a"), ("user:2", "b")])
        self.assertEqual(list(self.db.prefix_scan("nope:")), [])

    def test_scan_after_deletions_keeps_order(self):
        for i in range(0, 30, 2):
            self.db.delete(f"k{i:02d}")
        keys = list(self.db.keys())
        self.assertEqual(keys, [f"k{i:02d}" for i in range(1, 30, 2)])
        self.db.validate()


if __name__ == "__main__":
    unittest.main()
