"""Fixed-size page serialization for the B+ tree store.

File layout
-----------
The database file is an array of fixed-size pages. Page 0 is the header
page; data pages start at page id 1. Every page occupies exactly
``page_size`` bytes on disk, so page ``n`` lives at byte offset
``n * page_size``.

Header page (page 0)::

    offset  size  field
    0       4     magic b"BTDB"
    4       1     format version (1)
    5       3     reserved (zero)
    8       4     page_size   (uint32, little-endian)
    12      4     max_keys    (uint32) -- B+ tree order bound
    16      4     root_page_id (int32)
    20      4     next_page_id (int32) -- first never-allocated page id
    24      4     free_head    (int32) -- head of free-page chain, -1 if none
    28      4     reserved (zero)
    32      8     entry_count  (int64)
    40      ...   zero padding to page_size

Data page::

    offset  size  field
    0       1     node type: 0 = free, 1 = leaf, 2 = internal
    1       2     num_keys (uint16)
    3       1     reserved (zero)
    4       4     next_leaf (int32; leaf pages only, -1 = none)
                  for free pages this slot holds next_free instead
    8       ...   payload (see below), zero-padded to page_size

Leaf payload: for each entry, ``key_len (uint16) + key bytes +
value_len (uint32) + value bytes``.

Internal payload: ``(num_keys + 1)`` child page ids (int32 each),
followed by each separator key as ``key_len (uint16) + key bytes``.

Keys and values are UTF-8 encoded strings.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from .errors import CorruptFileError, PageOverflowError

MAGIC = b"BTDB"
VERSION = 1

PAGE_FREE = 0
PAGE_LEAF = 1
PAGE_INTERNAL = 2

_HEADER = struct.Struct("<4sB3xIIIiiq")
_PAGE_HEAD = struct.Struct("<BHB i".replace(" ", ""))
_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")
_I32 = struct.Struct("<i")

MIN_PAGE_SIZE = 256


@dataclass
class Header:
    page_size: int
    max_keys: int
    root_page_id: int
    next_page_id: int
    free_head: int
    entry_count: int


@dataclass
class LeafPage:
    page_id: int
    keys: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)
    next_leaf: int = -1


@dataclass
class InternalPage:
    page_id: int
    keys: list[str] = field(default_factory=list)
    children: list[int] = field(default_factory=list)


Page = LeafPage | InternalPage


def encode_header(header: Header) -> bytes:
    raw = _HEADER.pack(
        MAGIC,
        VERSION,
        header.page_size,
        header.max_keys,
        header.root_page_id,
        header.next_page_id,
        header.free_head,
        header.entry_count,
    )
    return raw.ljust(header.page_size, b"\x00")


def decode_header(raw: bytes) -> Header:
    if len(raw) < _HEADER.size:
        raise CorruptFileError("file too small to contain a header page")
    magic, version, page_size, max_keys, root, nxt, free_head, count = _HEADER.unpack(
        raw[: _HEADER.size]
    )
    if magic != MAGIC:
        raise CorruptFileError(f"bad magic {magic!r}; not a btree-db file")
    if version != VERSION:
        raise CorruptFileError(f"unsupported format version {version}")
    if page_size < MIN_PAGE_SIZE:
        raise CorruptFileError(f"invalid page_size {page_size}")
    if max_keys < 3:
        raise CorruptFileError(f"invalid max_keys {max_keys}")
    return Header(page_size, max_keys, root, nxt, free_head, count)


def _pack_str(text: str) -> bytes:
    data = text.encode("utf-8")
    if len(data) > 0xFFFF:
        raise PageOverflowError("key exceeds 65535 bytes")
    return _U16.pack(len(data)) + data


def _unpack_str(raw: bytes, offset: int) -> tuple[str, int]:
    if offset + 2 > len(raw):
        raise CorruptFileError("truncated key length")
    (length,) = _U16.unpack_from(raw, offset)
    offset += 2
    if offset + length > len(raw):
        raise CorruptFileError("truncated key bytes")
    return raw[offset : offset + length].decode("utf-8"), offset + length


def encode_page(page: Page, page_size: int) -> bytes:
    if isinstance(page, LeafPage):
        if len(page.keys) != len(page.values):
            raise ValueError("leaf keys/values length mismatch")
        payload = bytearray()
        for key, value in zip(page.keys, page.values):
            payload += _pack_str(key)
            vdata = value.encode("utf-8")
            payload += _U32.pack(len(vdata)) + vdata
        head = _PAGE_HEAD.pack(PAGE_LEAF, len(page.keys), 0, page.next_leaf)
    else:
        if len(page.children) != len(page.keys) + 1:
            raise ValueError("internal children must be keys + 1")
        payload = bytearray()
        for child in page.children:
            payload += _I32.pack(child)
        for key in page.keys:
            payload += _pack_str(key)
        head = _PAGE_HEAD.pack(PAGE_INTERNAL, len(page.keys), 0, -1)
    raw = head + bytes(payload)
    if len(raw) > page_size:
        raise PageOverflowError(
            f"page {page.page_id} needs {len(raw)} bytes, page_size is {page_size}; "
            "use shorter keys/values or a larger page_size"
        )
    return raw.ljust(page_size, b"\x00")


def encode_free_page(next_free: int, page_size: int) -> bytes:
    head = _PAGE_HEAD.pack(PAGE_FREE, 0, 0, next_free)
    return head.ljust(page_size, b"\x00")


def decode_page(page_id: int, raw: bytes) -> Page | int:
    """Decode a data page.

    Returns a :class:`LeafPage`/:class:`InternalPage`, or the ``next_free``
    page id (an ``int``) for a free page.
    """
    if len(raw) < _PAGE_HEAD.size:
        raise CorruptFileError(f"page {page_id} truncated")
    node_type, num_keys, _reserved, link = _PAGE_HEAD.unpack_from(raw, 0)
    offset = _PAGE_HEAD.size
    if node_type == PAGE_FREE:
        return link
    if node_type == PAGE_LEAF:
        keys: list[str] = []
        values: list[str] = []
        for _ in range(num_keys):
            key, offset = _unpack_str(raw, offset)
            if offset + 4 > len(raw):
                raise CorruptFileError(f"page {page_id}: truncated value length")
            (vlen,) = _U32.unpack_from(raw, offset)
            offset += 4
            if offset + vlen > len(raw):
                raise CorruptFileError(f"page {page_id}: truncated value bytes")
            values.append(raw[offset : offset + vlen].decode("utf-8"))
            offset += vlen
            keys.append(key)
        return LeafPage(page_id, keys, values, link)
    if node_type == PAGE_INTERNAL:
        children: list[int] = []
        for _ in range(num_keys + 1):
            if offset + 4 > len(raw):
                raise CorruptFileError(f"page {page_id}: truncated child id")
            (child,) = _I32.unpack_from(raw, offset)
            offset += 4
            children.append(child)
        keys = []
        for _ in range(num_keys):
            key, offset = _unpack_str(raw, offset)
            keys.append(key)
        return InternalPage(page_id, keys, children)
    raise CorruptFileError(f"page {page_id}: unknown node type {node_type}")
