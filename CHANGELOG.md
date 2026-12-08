# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-08

### Added

- Persistent B+ tree key/value store (`BTreeDB`) in pure Python 3.11+,
  with zero third-party dependencies.
- Fixed-size page storage: header page, leaf/internal data pages,
  dirty-page write-back, and a persisted free-page list reused by splits.
- Page split on overflow and borrow/merge rebalancing on underflow,
  including root growth and shrinkage.
- Point lookups (`get`), upserts (`put`), deletes (`delete`), ordered
  range scans (`range_scan`), prefix scans (`prefix_scan`), and a
  mapping-style interface (`db[k]`, `del db[k]`, `k in db`, `len(db)`).
- Transactions with nesting as savepoints (`transaction()`, `begin()`,
  `commit()`, `rollback()`); single operations are atomic, and
  `autocommit=False` defers writes until `flush()`.
- `stats()` for structural inspection and `validate()` for checking
  every B+ tree invariant (ordering, separators, occupancy, uniform
  leaf depth, leaf-chain completeness, entry count).
- Corruption detection on open: bad magic, unsupported version,
  truncated files, and broken free-page chains raise `CorruptFileError`.
- `examples/demo.py` plus a `unittest` suite covering splits/merges,
  range scans, delete rebalancing, persistence/reopen, transactions,
  and randomized operations checked against a `dict` model.
