"""Exception types for btree_db."""

from __future__ import annotations


class BTreeError(Exception):
    """Base class for all btree_db errors."""


class CorruptFileError(BTreeError):
    """Raised when a database file fails validation on open."""


class PageOverflowError(BTreeError):
    """Raised when a key/value pair cannot fit in a single page."""


class TransactionError(BTreeError):
    """Raised on invalid transaction usage (e.g. commit without begin)."""
