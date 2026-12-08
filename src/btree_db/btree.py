"""A persistent B+ tree key/value store backed by fixed-size pages.

Design summary
--------------
* Keys and values are strings (UTF-8 on disk). Keys are ordered by normal
  Python string ordering.
* Internal pages hold separator keys only; all records live in leaf pages.
  Separator ``keys[i]`` of an internal page equals the smallest key stored
  in the subtree of ``children[i + 1]``.
* Leaf pages form a singly linked list (``next_leaf``) in key order, which
  makes range scans a single descent followed by a linear walk.
* ``max_keys`` bounds the number of keys per page. A page that grows past
  ``max_keys`` splits; a page that shrinks below its minimum occupancy
  borrows a key from a sibling or merges with one. Pages freed by merges
  go onto a free list and are reused by later splits.
* Writes are transactional: :meth:`BTreeDB.transaction` snapshots the
  in-memory page cache; commit writes back only dirty pages plus the
  header, rollback discards the snapshot. Single operations outside an
  explicit transaction run in an implicit transaction (autocommit), so a
  failed operation never leaves a half-updated tree behind.
* Durability: :meth:`flush` writes dirty pages, then the header, then
  ``fsync``\\ s the file. A crash mid-flush can still corrupt the file —
  this is a teaching-grade store, not a crash-proof engine — but a clean
  :meth:`close` always leaves a consistent file that reopens exactly.

The store is single-process: do not open the same file from two
``BTreeDB`` instances at once.
"""

from __future__ import annotations

import bisect
import copy
import os
from contextlib import contextmanager
from types import TracebackType
from typing import Iterator

from .errors import CorruptFileError, PageOverflowError, TransactionError
from .page import (
    MIN_PAGE_SIZE,
    Header,
    InternalPage,
    LeafPage,
    Page,
    decode_header,
    decode_page,
    encode_free_page,
    encode_header,
    encode_page,
)

DEFAULT_PAGE_SIZE = 4096
DEFAULT_MAX_KEYS = 32


class BTreeDB:
    """Persistent B+ tree mapping string keys to string values.

    Parameters
    ----------
    path:
        Database file path. Created if it does not exist (or is empty);
        reopened and validated otherwise.
    page_size:
        Fixed page size in bytes for a *new* file. Ignored when reopening
        an existing file (the stored value wins); a mismatch raises
        ``ValueError`` if explicitly passed and different.
    max_keys:
        Maximum keys per page for a *new* file (the B+ tree order bound).
        Small values (e.g. 4) are handy in tests to force splits/merges.
    autocommit:
        When true (default), each mutating operation flushes to disk.
        When false, writes stay in memory until :meth:`flush` or a
        transaction commit.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        page_size: int | None = None,
        max_keys: int | None = None,
        autocommit: bool = True,
    ) -> None:
        self._path = os.fspath(path)
        self._autocommit = autocommit
        self._closed = False
        self._txn_stack: list[tuple] = []
        self._pages: dict[int, Page] = {}
        self._dirty: set[int] = set()
        self._free_list: list[int] = []

        exists = os.path.exists(self._path) and os.path.getsize(self._path) > 0
        self._file = open(self._path, "r+b" if exists else "w+b")
        try:
            if exists:
                self._load(page_size, max_keys)
            else:
                self._create(
                    page_size or DEFAULT_PAGE_SIZE,
                    max_keys or DEFAULT_MAX_KEYS,
                )
        except BaseException:
            self._file.close()
            raise

    # ------------------------------------------------------------------
    # construction / loading
    # ------------------------------------------------------------------

    def _create(self, page_size: int, max_keys: int) -> None:
        if page_size < MIN_PAGE_SIZE:
            raise ValueError(f"page_size must be >= {MIN_PAGE_SIZE}")
        if max_keys < 3:
            raise ValueError("max_keys must be >= 3")
        self._page_size = page_size
        self._max_keys = max_keys
        root = LeafPage(page_id=1)
        self._pages = {1: root}
        self._root_id = 1
        self._next_page_id = 2
        self._free_list = []
        self._count = 0
        self._dirty = {1}
        self.flush()

    def _load(self, page_size: int | None, max_keys: int | None) -> None:
        self._file.seek(0)
        raw_header = self._file.read(64)
        header = decode_header(raw_header)
        if page_size is not None and page_size != header.page_size:
            raise ValueError(
                f"page_size mismatch: file uses {header.page_size}, got {page_size}"
            )
        if max_keys is not None and max_keys != header.max_keys:
            raise ValueError(
                f"max_keys mismatch: file uses {header.max_keys}, got {max_keys}"
            )
        self._page_size = header.page_size
        self._max_keys = header.max_keys
        self._root_id = header.root_page_id
        self._next_page_id = header.next_page_id
        self._count = header.entry_count

        expected_size = self._next_page_id * self._page_size
        actual_size = os.fstat(self._file.fileno()).st_size
        if actual_size < expected_size:
            raise CorruptFileError(
                f"file truncated: header expects {expected_size} bytes, "
                f"file has {actual_size}"
            )

        free_chain: dict[int, int] = {}
        for pid in range(1, self._next_page_id):
            self._file.seek(pid * self._page_size)
            raw = self._file.read(self._page_size)
            decoded = decode_page(pid, raw)
            if isinstance(decoded, int):
                free_chain[pid] = decoded
            else:
                self._pages[pid] = decoded

        # Rebuild the free list by walking the persisted chain.
        self._free_list = []
        cursor = header.free_head
        seen: set[int] = set()
        while cursor != -1:
            if cursor in seen or cursor not in free_chain:
                raise CorruptFileError("free-page chain is broken")
            seen.add(cursor)
            self._free_list.append(cursor)
            cursor = free_chain[cursor]
        if set(free_chain) != seen:
            raise CorruptFileError("free pages exist outside the free chain")
        if self._root_id not in self._pages:
            raise CorruptFileError("root page missing")
        self._dirty = set()

    # ------------------------------------------------------------------
    # low-level page management
    # ------------------------------------------------------------------

    @property
    def _min_leaf_keys(self) -> int:
        return (self._max_keys + 1) // 2  # ceil(max_keys / 2)

    @property
    def _min_internal_keys(self) -> int:
        # min children = ceil((max_keys + 1) / 2); keys = children - 1
        return (self._max_keys + 2) // 2 - 1

    def _touch(self, page_id: int) -> None:
        self._dirty.add(page_id)

    def _alloc_page(self) -> int:
        if self._free_list:
            pid = self._free_list.pop(0)
        else:
            pid = self._next_page_id
            self._next_page_id += 1
        self._touch(pid)
        return pid

    def _free_page(self, page_id: int) -> None:
        del self._pages[page_id]
        self._free_list.append(page_id)
        self._touch(page_id)

    def _get_leaf(self, page_id: int) -> LeafPage:
        page = self._pages[page_id]
        if not isinstance(page, LeafPage):
            raise CorruptFileError(f"page {page_id} expected leaf")
        return page

    def _get_internal(self, page_id: int) -> InternalPage:
        page = self._pages[page_id]
        if not isinstance(page, InternalPage):
            raise CorruptFileError(f"page {page_id} expected internal")
        return page

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def flush(self) -> None:
        """Write dirty pages and the header to disk, then fsync."""
        self._check_open()
        # Serialize everything first so an overflow aborts before any write.
        encoded: dict[int, bytes] = {}
        for pid in sorted(self._dirty):
            page = self._pages.get(pid)
            if page is None:
                idx = self._free_list.index(pid)
                nxt = self._free_list[idx + 1] if idx + 1 < len(self._free_list) else -1
                encoded[pid] = encode_free_page(nxt, self._page_size)
            else:
                encoded[pid] = encode_page(page, self._page_size)
        # Free-chain links of untouched free pages may have changed order;
        # rewrite all free pages whenever the free list changed.
        for idx, pid in enumerate(self._free_list):
            nxt = self._free_list[idx + 1] if idx + 1 < len(self._free_list) else -1
            encoded[pid] = encode_free_page(nxt, self._page_size)

        header = Header(
            page_size=self._page_size,
            max_keys=self._max_keys,
            root_page_id=self._root_id,
            next_page_id=self._next_page_id,
            free_head=self._free_list[0] if self._free_list else -1,
            entry_count=self._count,
        )
        for pid, raw in encoded.items():
            self._file.seek(pid * self._page_size)
            self._file.write(raw)
        self._file.seek(0)
        self._file.write(encode_header(header))
        self._file.truncate(self._next_page_id * self._page_size)
        self._file.flush()
        os.fsync(self._file.fileno())
        self._dirty.clear()

    def close(self) -> None:
        """Flush pending writes and close the file. Idempotent."""
        if self._closed:
            return
        try:
            if self._txn_stack:
                self.rollback()
            self.flush()
        finally:
            self._file.close()
            self._closed = True

    def __enter__(self) -> "BTreeDB":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise ValueError("database is closed")

    # ------------------------------------------------------------------
    # transactions
    # ------------------------------------------------------------------

    def _snapshot(self) -> tuple:
        return (
            copy.deepcopy(self._pages),
            self._root_id,
            self._next_page_id,
            list(self._free_list),
            self._count,
            set(self._dirty),
        )

    def _restore(self, snap: tuple) -> None:
        (
            self._pages,
            self._root_id,
            self._next_page_id,
            self._free_list,
            self._count,
            self._dirty,
        ) = snap

    def begin(self) -> None:
        """Start a transaction. Transactions nest as savepoints."""
        self._check_open()
        self._txn_stack.append(self._snapshot())

    def commit(self) -> None:
        """Commit the innermost transaction; flush when the outermost commits."""
        self._check_open()
        if not self._txn_stack:
            raise TransactionError("commit without begin")
        self._txn_stack.pop()
        if not self._txn_stack:
            self.flush()

    def rollback(self) -> None:
        """Roll back the innermost transaction to its savepoint."""
        self._check_open()
        if not self._txn_stack:
            raise TransactionError("rollback without begin")
        self._restore(self._txn_stack.pop())

    @contextmanager
    def transaction(self) -> Iterator["BTreeDB"]:
        """Context manager: commit on clean exit, roll back on exception."""
        self.begin()
        try:
            yield self
        except BaseException:
            self.rollback()
            raise
        else:
            self.commit()

    @contextmanager
    def _atomic(self) -> Iterator[None]:
        """Run one operation atomically (implicit txn when not already in one)."""
        if self._txn_stack:
            yield
            return
        self.begin()
        try:
            yield
        except BaseException:
            self.rollback()
            raise
        else:
            if self._autocommit:
                self.commit()
            else:
                self._txn_stack.pop()  # keep changes, defer flush

    # ------------------------------------------------------------------
    # search helpers
    # ------------------------------------------------------------------

    def _find_leaf(self, key: str) -> tuple[LeafPage, list[tuple[InternalPage, int]]]:
        """Descend to the leaf for ``key``; return it and the ancestor path.

        The path is a list of ``(internal_page, child_index)`` pairs from
        the root down to the leaf's parent.
        """
        path: list[tuple[InternalPage, int]] = []
        page = self._pages[self._root_id]
        while isinstance(page, InternalPage):
            idx = bisect.bisect_right(page.keys, key)
            path.append((page, idx))
            page = self._pages[page.children[idx]]
        return page, path

    def _leftmost_leaf(self) -> LeafPage:
        page = self._pages[self._root_id]
        while isinstance(page, InternalPage):
            page = self._pages[page.children[0]]
        return page

    def _fix_separator(self, path: list[tuple[InternalPage, int]], new_first: str) -> None:
        """Update the ancestor separator after a leaf's smallest key changed."""
        # The separator to fix sits in the deepest ancestor where the path
        # turns right (child_index > 0) with only left turns below it.
        for depth in range(len(path) - 1, -1, -1):
            node, idx = path[depth]
            if idx > 0:
                if all(path[d][1] == 0 for d in range(depth + 1, len(path))):
                    node.keys[idx - 1] = new_first
                    self._touch(node.page_id)
                return

    # ------------------------------------------------------------------
    # public read API
    # ------------------------------------------------------------------

    def get(self, key: str, default: str | None = None) -> str | None:
        """Return the value for ``key`` or ``default`` when absent."""
        self._check_open()
        leaf, _ = self._find_leaf(key)
        idx = bisect.bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            return leaf.values[idx]
        return default

    def __contains__(self, key: str) -> bool:
        return self.get(key) is not None

    def __len__(self) -> int:
        return self._count

    def __getitem__(self, key: str) -> str:
        value = self.get(key)
        if value is None:
            raise KeyError(key)
        return value

    def range_scan(
        self,
        start: str | None = None,
        end: str | None = None,
    ) -> Iterator[tuple[str, str]]:
        """Yield ``(key, value)`` pairs with ``start <= key <= end``, in order.

        ``None`` means unbounded on that side. The scan descends once to
        the start leaf, then follows the leaf chain.
        """
        self._check_open()
        if start is None:
            leaf = self._leftmost_leaf()
            idx = 0
        else:
            leaf, _ = self._find_leaf(start)
            idx = bisect.bisect_left(leaf.keys, start)
        while True:
            while idx < len(leaf.keys):
                key = leaf.keys[idx]
                if end is not None and key > end:
                    return
                yield key, leaf.values[idx]
                idx += 1
            if leaf.next_leaf == -1:
                return
            leaf = self._get_leaf(leaf.next_leaf)
            idx = 0

    def prefix_scan(self, prefix: str) -> Iterator[tuple[str, str]]:
        """Yield pairs whose key starts with ``prefix``, in order."""
        for key, value in self.range_scan(start=prefix):
            if not key.startswith(prefix):
                break
            yield key, value

    def items(self) -> Iterator[tuple[str, str]]:
        """Yield all ``(key, value)`` pairs in key order."""
        return self.range_scan()

    def keys(self) -> Iterator[str]:
        """Yield all keys in order."""
        for key, _ in self.range_scan():
            yield key

    def stats(self) -> dict:
        """Return structural statistics: height, page counts, entry count."""
        self._check_open()
        height = 1
        page = self._pages[self._root_id]
        while isinstance(page, InternalPage):
            height += 1
            page = self._pages[page.children[0]]
        leaves = sum(1 for p in self._pages.values() if isinstance(p, LeafPage))
        return {
            "entries": self._count,
            "height": height,
            "pages": len(self._pages),
            "leaf_pages": leaves,
            "internal_pages": len(self._pages) - leaves,
            "free_pages": len(self._free_list),
            "page_size": self._page_size,
            "max_keys": self._max_keys,
        }

    def validate(self) -> None:
        """Check every B+ tree invariant; raise ``AssertionError`` on violation.

        Verifies key ordering, separator correctness, occupancy bounds,
        uniform leaf depth, leaf-chain order/completeness, and the entry
        count. Intended for tests and debugging.
        """
        self._check_open()
        leaf_depths: list[int] = []
        leaf_order: list[int] = []
        total = 0

        def subtree_min(page_id: int) -> str | None:
            page = self._pages[page_id]
            while isinstance(page, InternalPage):
                page = self._pages[page.children[0]]
            return page.keys[0] if page.keys else None

        def walk(page_id: int, depth: int, is_root: bool) -> None:
            nonlocal total
            page = self._pages[page_id]
            assert page.keys == sorted(page.keys), f"page {page_id}: keys unsorted"
            assert len(set(page.keys)) == len(page.keys), f"page {page_id}: dup keys"
            if isinstance(page, LeafPage):
                leaf_depths.append(depth)
                leaf_order.append(page_id)
                total += len(page.keys)
                assert len(page.keys) == len(page.values)
                assert len(page.keys) <= self._max_keys, f"leaf {page_id} overfull"
                if not is_root:
                    assert len(page.keys) >= self._min_leaf_keys, (
                        f"leaf {page_id} underfull: {len(page.keys)}"
                    )
                return
            assert len(page.children) == len(page.keys) + 1
            assert len(page.keys) <= self._max_keys, f"internal {page_id} overfull"
            if not is_root:
                assert len(page.keys) >= self._min_internal_keys, (
                    f"internal {page_id} underfull: {len(page.keys)}"
                )
            for i, sep in enumerate(page.keys):
                actual = subtree_min(page.children[i + 1])
                assert sep == actual, (
                    f"page {page_id}: separator {sep!r} != subtree min {actual!r}"
                )
            for child in page.children:
                walk(child, depth + 1, False)

        walk(self._root_id, 0, True)
        assert len(set(leaf_depths)) == 1, f"leaves at differing depths {leaf_depths}"
        assert total == self._count, f"count mismatch: walked {total}, header {self._count}"

        # Leaf chain must visit exactly the leaves in tree order.
        chain: list[int] = []
        leaf = self._leftmost_leaf()
        while True:
            chain.append(leaf.page_id)
            if leaf.next_leaf == -1:
                break
            leaf = self._get_leaf(leaf.next_leaf)
        assert chain == leaf_order, f"leaf chain {chain} != tree order {leaf_order}"

        # Chain keys must be globally sorted.
        all_keys = [k for pid in chain for k in self._get_leaf(pid).keys]
        assert all_keys == sorted(all_keys), "leaf chain keys not globally sorted"

    # ------------------------------------------------------------------
    # insert
    # ------------------------------------------------------------------

    def put(self, key: str, value: str) -> None:
        """Insert ``key``/``value``, replacing any existing value."""
        self._check_open()
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("keys and values must be str")
        with self._atomic():
            self._insert(key, value)

    __setitem__ = put

    def _insert(self, key: str, value: str) -> None:
        leaf, path = self._find_leaf(key)
        idx = bisect.bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            leaf.values[idx] = value
            self._touch(leaf.page_id)
            self._check_page_fits(leaf)
            return
        old_first = leaf.keys[0] if leaf.keys else None
        leaf.keys.insert(idx, key)
        leaf.values.insert(idx, value)
        self._count += 1
        self._touch(leaf.page_id)
        if idx == 0 and old_first is not None and path:
            self._fix_separator(path, key)
        if len(leaf.keys) <= self._max_keys:
            self._check_page_fits(leaf)
            return
        self._split_leaf(leaf, path)

    def _check_page_fits(self, page: Page) -> None:
        # encode_page raises PageOverflowError; the surrounding atomic
        # block rolls the operation back.
        encode_page(page, self._page_size)

    def _split_leaf(self, leaf: LeafPage, path: list[tuple[InternalPage, int]]) -> None:
        mid = (len(leaf.keys) + 1) // 2
        new_leaf = LeafPage(
            page_id=self._alloc_page(),
            keys=leaf.keys[mid:],
            values=leaf.values[mid:],
            next_leaf=leaf.next_leaf,
        )
        leaf.keys = leaf.keys[:mid]
        leaf.values = leaf.values[:mid]
        leaf.next_leaf = new_leaf.page_id
        self._pages[new_leaf.page_id] = new_leaf
        self._touch(leaf.page_id)
        self._touch(new_leaf.page_id)
        self._check_page_fits(leaf)
        self._check_page_fits(new_leaf)
        self._insert_into_parent(path, new_leaf.keys[0], new_leaf.page_id)

    def _split_internal(self, node: InternalPage, path: list[tuple[InternalPage, int]]) -> None:
        mid = len(node.keys) // 2
        promoted = node.keys[mid]
        new_node = InternalPage(
            page_id=self._alloc_page(),
            keys=node.keys[mid + 1 :],
            children=node.children[mid + 1 :],
        )
        node.keys = node.keys[:mid]
        node.children = node.children[: mid + 1]
        self._pages[new_node.page_id] = new_node
        self._touch(node.page_id)
        self._touch(new_node.page_id)
        self._check_page_fits(node)
        self._check_page_fits(new_node)
        self._insert_into_parent(path, promoted, new_node.page_id)

    def _insert_into_parent(
        self,
        path: list[tuple[InternalPage, int]],
        separator: str,
        new_page_id: int,
    ) -> None:
        """Insert ``separator``/``new_page_id`` above the node path[-1] led to.

        ``path`` is the ancestor chain of the node that just split; its last
        entry points at that node. An empty path means the root split.
        """
        if not path:
            old_root_id = self._root_id
            root = InternalPage(
                page_id=self._alloc_page(),
                keys=[separator],
                children=[old_root_id, new_page_id],
            )
            self._pages[root.page_id] = root
            self._root_id = root.page_id
            self._touch(root.page_id)
            return
        parent, child_idx = path[-1]
        parent.keys.insert(child_idx, separator)
        parent.children.insert(child_idx + 1, new_page_id)
        self._touch(parent.page_id)
        if len(parent.keys) > self._max_keys:
            self._split_internal(parent, path[:-1])
        else:
            self._check_page_fits(parent)

    # ------------------------------------------------------------------
    # delete
    # ------------------------------------------------------------------

    def delete(self, key: str) -> bool:
        """Delete ``key``; return True when it existed."""
        self._check_open()
        with self._atomic():
            return self._delete(key)

    def __delitem__(self, key: str) -> None:
        if not self.delete(key):
            raise KeyError(key)

    def _delete(self, key: str) -> bool:
        leaf, path = self._find_leaf(key)
        idx = bisect.bisect_left(leaf.keys, key)
        if idx >= len(leaf.keys) or leaf.keys[idx] != key:
            return False
        del leaf.keys[idx]
        del leaf.values[idx]
        self._count -= 1
        self._touch(leaf.page_id)
        if not path:
            return True  # root leaf may be empty; nothing to rebalance
        if len(leaf.keys) >= self._min_leaf_keys:
            if idx == 0 and leaf.keys:
                self._fix_separator(path, leaf.keys[0])
            return True
        self._rebalance_leaf(leaf, path)
        return True

    def _rebalance_leaf(self, leaf: LeafPage, path: list[tuple[InternalPage, int]]) -> None:
        parent, idx = path[-1]
        left = self._get_leaf(parent.children[idx - 1]) if idx > 0 else None
        right = (
            self._get_leaf(parent.children[idx + 1])
            if idx + 1 < len(parent.children)
            else None
        )
        if left is not None and len(left.keys) > self._min_leaf_keys:
            # Borrow left sibling's last entry.
            leaf.keys.insert(0, left.keys.pop())
            leaf.values.insert(0, left.values.pop())
            parent.keys[idx - 1] = leaf.keys[0]
            self._touch(left.page_id)
            self._touch(leaf.page_id)
            self._touch(parent.page_id)
            return
        if right is not None and len(right.keys) > self._min_leaf_keys:
            # Borrow right sibling's first entry.
            leaf.keys.append(right.keys.pop(0))
            leaf.values.append(right.values.pop(0))
            parent.keys[idx] = right.keys[0]
            # The deletion may have removed leaf's old first key; repair
            # whichever ancestor separator recorded it (parent or higher).
            self._fix_separator(path, leaf.keys[0])
            self._touch(right.page_id)
            self._touch(leaf.page_id)
            self._touch(parent.page_id)
            return
        if left is not None:
            # Merge leaf into left sibling.
            left.keys.extend(leaf.keys)
            left.values.extend(leaf.values)
            left.next_leaf = leaf.next_leaf
            self._touch(left.page_id)
            del parent.keys[idx - 1]
            del parent.children[idx]
            self._touch(parent.page_id)
            self._free_page(leaf.page_id)
        else:
            # Merge right sibling into leaf (right must exist here).
            assert right is not None
            leaf.keys.extend(right.keys)
            leaf.values.extend(right.values)
            leaf.next_leaf = right.next_leaf
            self._touch(leaf.page_id)
            # Repair the ancestor separator for leaf's (possibly new)
            # first key before internal rebalancing pulls separators down.
            self._fix_separator(path, leaf.keys[0])
            del parent.keys[idx]
            del parent.children[idx + 1]
            self._touch(parent.page_id)
            self._free_page(right.page_id)
        self._rebalance_internal(parent, path[:-1])

    def _rebalance_internal(
        self, node: InternalPage, path: list[tuple[InternalPage, int]]
    ) -> None:
        """Restore occupancy upward after a merge shrank ``node``'s parent chain."""
        while True:
            if node.page_id == self._root_id:
                if len(node.keys) == 0:
                    # Root shrinks: its only child becomes the new root.
                    self._root_id = node.children[0]
                    self._free_page(node.page_id)
                return
            if len(node.keys) >= self._min_internal_keys:
                return
            parent, idx = path[-1]
            left = self._get_internal(parent.children[idx - 1]) if idx > 0 else None
            right = (
                self._get_internal(parent.children[idx + 1])
                if idx + 1 < len(parent.children)
                else None
            )
            if left is not None and len(left.keys) > self._min_internal_keys:
                # Rotate through the parent separator.
                node.keys.insert(0, parent.keys[idx - 1])
                node.children.insert(0, left.children.pop())
                parent.keys[idx - 1] = left.keys.pop()
                self._touch(left.page_id)
                self._touch(node.page_id)
                self._touch(parent.page_id)
                return
            if right is not None and len(right.keys) > self._min_internal_keys:
                node.keys.append(parent.keys[idx])
                node.children.append(right.children.pop(0))
                parent.keys[idx] = right.keys.pop(0)
                self._touch(right.page_id)
                self._touch(node.page_id)
                self._touch(parent.page_id)
                return
            if left is not None:
                # Merge node into left sibling, pulling the separator down.
                left.keys.append(parent.keys[idx - 1])
                left.keys.extend(node.keys)
                left.children.extend(node.children)
                self._touch(left.page_id)
                del parent.keys[idx - 1]
                del parent.children[idx]
                self._touch(parent.page_id)
                self._free_page(node.page_id)
            else:
                assert right is not None
                node.keys.append(parent.keys[idx])
                node.keys.extend(right.keys)
                node.children.extend(right.children)
                self._touch(node.page_id)
                del parent.keys[idx]
                del parent.children[idx + 1]
                self._touch(parent.page_id)
                self._free_page(right.page_id)
            node, path = parent, path[:-1]
