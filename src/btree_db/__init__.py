"""btree-db: a persistent B+ tree key/value store in pure Python."""

from .btree import BTreeDB
from .errors import (
    BTreeError,
    CorruptFileError,
    PageOverflowError,
    TransactionError,
)

__all__ = [
    "BTreeDB",
    "BTreeError",
    "CorruptFileError",
    "PageOverflowError",
    "TransactionError",
]

__version__ = "1.0.0"
