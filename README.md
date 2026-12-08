# btree-db

A persistent **B+ tree** key/value store in pure Python 3.11+ — zero
dependencies. Records live in fixed-size pages on disk; pages split when
they overflow and borrow or merge when they underflow. Lookups, inserts,
deletes, and ordered range scans are all logarithmic descents plus, for
scans, a walk along the leaf chain.

## Features

- **Page-based storage** — the file is an array of fixed-size pages
  (header page + leaf/internal data pages) with dirty-page write-back
  and a persisted free-page list, so pages freed by merges are reused
  by later splits.
- **Full B+ tree rebalancing** — splits propagate up to a growing root;
  deletes borrow from siblings or merge, and the root shrinks when it
  empties.
- **Range and prefix scans** — `range_scan(start, end)` yields pairs in
  key order; `prefix_scan(prefix)` yields pairs whose key starts with a
  prefix.
- **Transactions** — `transaction()` commits on clean exit and rolls
  back on exception; transactions nest as savepoints. Single operations
  outside a transaction are atomic, so a failed write never leaves a
  half-updated tree.
- **Persistence and reopen** — a clean `close()` leaves a consistent
  file; reopening validates the header and page structure and raises
  `CorruptFileError` on bad magic, truncation, or a broken free list.
- **Built-in invariant checker** — `validate()` verifies key ordering,
  separator correctness, occupancy bounds, uniform leaf depth,
  leaf-chain completeness, and the entry count. `stats()` reports
  height and page counts.

Keys and values are strings (UTF-8 on disk), ordered by normal Python
string ordering.

## Installation

Requires Python 3.11 or newer. There are no third-party dependencies.

```bash
git clone <this-repository>
cd btree-db
pip install .
```

Or run straight from the source tree without installing:

```bash
PYTHONPATH=src python examples/demo.py
```

## Quick start

```python
from btree_db import BTreeDB

db = BTreeDB("example.db", page_size=512, max_keys=4)

with db.transaction():
    db.put("apple", "a fruit")
    db.put("banana", "a yellow fruit")
    db.put("cherry", "a red fruit")

print(db.get("cherry"))                    # a red fruit
print(list(db.range_scan("banana", "fig")))
db.delete("banana")
db.close()

db = BTreeDB("example.db")                 # reopen; settings come from the header
print(list(db.keys()))
db.close()
```

`max_keys` bounds the number of keys per page (default 32) and
`page_size` sets the fixed page size in bytes (default 4096). Both are
chosen at creation time and stored in the file header. Small values of
`max_keys` are handy for watching splits and merges happen.

The mapping protocol works too: `db[k] = v`, `db[k]`, `del db[k]`,
`k in db`, and `len(db)`.

## Example output

Running the bundled demo:

```bash
PYTHONPATH=src python examples/demo.py
```

produces:

```text
entries: 8
get('cherry'): a red fruit
range_scan('banana', 'fig'):
  banana -> a yellow fruit
  cherry -> a red fruit
  date -> a sweet fruit
  elderberry -> a dark berry
  fig -> a soft fruit
delete('date'): True
delete('missing'): False
height: 2, pages: 4, leaf_pages: 3
validate: ok
after reopen, keys: apple, banana, cherry, elderberry, fig, grape, kiwi
```

## Design

### On-disk layout

The file is an array of fixed-size pages; page `n` sits at byte offset
`n * page_size`. Page 0 is the header (magic, format version, page
size, `max_keys`, root page id, next page id, free-list head, entry
count). Each data page starts with a small header — node type
(free/leaf/internal), key count, and a link field (`next_leaf` for
leaves, `next_free` for free pages) — followed by its payload, padded
to the full page size:

- **Leaf payload:** for each entry, `key_len + key + value_len + value`.
- **Internal payload:** `num_keys + 1` child page ids, then each
  separator key as `key_len + key`.

### Tree invariants

- Internal pages hold separators only; all records live in leaves.
  Separator `keys[i]` equals the smallest key in the subtree of
  `children[i + 1]`.
- A leaf holds at most `max_keys` entries and (except for the root) at
  least `ceil(max_keys / 2)`; internal pages hold at most `max_keys`
  separators and at least `ceil((max_keys + 1) / 2) - 1`.
- All leaves sit at the same depth and are linked left-to-right, so a
  range scan is one descent plus a linear walk.
- Inserting into a full page splits it and promotes a separator;
  deleting from a page below minimum occupancy borrows a key from a
  sibling when possible and merges otherwise, propagating upward.
  Freed pages join the free list and are reused by later splits.

### Transactions and durability

`begin()` snapshots the in-memory page cache (nested `begin()` calls
act as savepoints). `commit()` of the outermost transaction writes
back dirty pages, then the header, then `fsync`s the file.
`rollback()` restores the snapshot and touches nothing on disk. With
`autocommit=True` (the default) every mutating operation runs in an
implicit transaction and flushes; with `autocommit=False` writes stay
in memory until `flush()` or a transaction commit.

This is a teaching-grade store: a crash *during* `flush()` can corrupt
the file (there is no write-ahead log), but a clean `close()` always
leaves a consistent file, and reopening detects structural corruption.
The store is single-process — do not open the same file from two
`BTreeDB` instances at once.

### Limits

- A single key/value pair must fit in a page, and after a split each
  half-page must fit too; oversized writes raise `PageOverflowError`
  and leave the tree unchanged. Use a larger `page_size` (or smaller
  `max_keys`) for large values.
- Keys are limited to 65535 UTF-8 bytes by the page format.

## API summary

| Operation | Description |
| --- | --- |
| `BTreeDB(path, page_size=None, max_keys=None, autocommit=True)` | Open or create a database file |
| `put(key, value)` / `db[key] = value` | Insert or replace |
| `get(key, default=None)` / `db[key]` | Look up (`db[key]` raises `KeyError`) |
| `delete(key)` / `del db[key]` | Delete; `delete` returns whether the key existed |
| `range_scan(start=None, end=None)` | Yield `(key, value)` with `start <= key <= end`, in order |
| `prefix_scan(prefix)` | Yield pairs whose key starts with `prefix` |
| `items()` / `keys()` | Iterate everything in key order |
| `transaction()` | Context manager: commit on exit, roll back on exception |
| `begin()` / `commit()` / `rollback()` | Explicit (nestable) transactions |
| `flush()` | Write dirty pages and the header, then `fsync` |
| `stats()` | Height, page counts, entry count, page size, `max_keys` |
| `validate()` | Raise `AssertionError` if any tree invariant is broken |
| `close()` | Flush (rolling back any open transaction) and close |

## Running the tests

The suite uses only the standard library (`unittest`):

```bash
PYTHONPATH=src:tests python -m unittest discover -s tests -v
```

It covers basic CRUD and the mapping protocol, range/prefix scan
ordering and bounds, split/merge correctness across several tree
orders, delete rebalancing (forward, reverse, smallest-first,
largest-first, interleaved), persistence and reopen cycles, corruption
detection, transaction commit/rollback/savepoints, and randomized
operations checked against a `dict` model (including randomized range
scans and transactional batches).

## Project layout

```text
src/btree_db/
    __init__.py   public API exports
    btree.py      BTreeDB: tree operations, transactions, persistence
    page.py       fixed-size page and header serialization
    errors.py     BTreeError, CorruptFileError, PageOverflowError, TransactionError
tests/            unittest suite (helpers.py holds shared fixtures)
examples/demo.py  runnable end-to-end demo
```

## License

MIT — see [LICENSE](LICENSE).
