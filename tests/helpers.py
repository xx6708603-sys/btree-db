"""Shared test helpers (not a test module)."""

import os
import tempfile

from btree_db import BTreeDB


class TempDBMixin:
    """Provides self.db (max_keys=4, page_size=512) and self.db_path."""

    def setUp(self):
        self._tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self._tmpdir, "test.db")
        self.db = BTreeDB(self.db_path, page_size=512, max_keys=4)

    def tearDown(self):
        self.db.close()

    def reopen(self):
        self.db.close()
        self.db = BTreeDB(self.db_path)
        return self.db

    def assertModelEqual(self, model):
        self.assertEqual(dict(self.db.items()), model)
        self.assertEqual(len(self.db), len(model))
        self.db.validate()
