"""Demo: build a small B+ tree database, scan it, delete, and reopen it.

Run from the repository root:

    PYTHONPATH=src python examples/demo.py
"""

import os
import tempfile

from btree_db import BTreeDB


def main() -> None:
    path = os.path.join(tempfile.mkdtemp(), "demo.db")
    # max_keys=4 forces page splits with only a handful of keys.
    db = BTreeDB(path, page_size=512, max_keys=4)

    words = {
        "apple": "a fruit",
        "banana": "a yellow fruit",
        "cherry": "a red fruit",
        "date": "a sweet fruit",
        "elderberry": "a dark berry",
        "fig": "a soft fruit",
        "grape": "a vine fruit",
        "kiwi": "a fuzzy fruit",
    }
    with db.transaction():
        for key in sorted(words):
            db.put(key, words[key])

    print(f"entries: {len(db)}")
    print(f"get('cherry'): {db.get('cherry')}")
    print("range_scan('banana', 'fig'):")
    for key, value in db.range_scan("banana", "fig"):
        print(f"  {key} -> {value}")

    print(f"delete('date'): {db.delete('date')}")
    print(f"delete('missing'): {db.delete('missing')}")
    stats = db.stats()
    print(f"height: {stats['height']}, pages: {stats['pages']}, "
          f"leaf_pages: {stats['leaf_pages']}")
    db.validate()
    print("validate: ok")
    db.close()

    db = BTreeDB(path)  # reopen: page_size/max_keys come from the header
    print("after reopen, keys:", ", ".join(db.keys()))
    db.close()


if __name__ == "__main__":
    main()
