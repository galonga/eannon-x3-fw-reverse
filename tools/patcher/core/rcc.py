"""Read and rewrite a Qt 5 rcc resource root (format version 1) inside a library, in place.

Pure Python. A root is three tables passed to qRegisterResourceData(1, tree, names, data):
  tree : 14-byte big-endian nodes. 0: name offset u32, flags u16 (1 = zlib-compressed, 2 = directory), then
         dir:  child count u32, first child index u32 (children contiguous, sorted by qt_hash of their name)
         file: country u16, language u16, data offset u32
  names: u16 length, u32 qt_hash, UTF-16BE characters
  data : u32 length, bytes
Qt 5.3 QResourceRoot::findNode binary-searches each directory's children by hash, and
QResourcePrivate::load takes the first registered root that has the path, so a root registered
earlier shadows the same path in a later one.

The rebuilt root keeps the tree's address and must fit in the bytes the old three tables used.
Callers repoint the `add rD, r1, #imm` instructions that form the names and data addresses.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional


class RccError(ValueError):
    pass


def qt_hash(name: str) -> int:
    """qt_hash from qhash.cpp (Qt 5.3), over UTF-16 code units (BMP names)."""
    h = 0
    for ch in name:
        h = ((h << 4) + ord(ch)) & 0xFFFFFFFF
        h ^= (h & 0xF0000000) >> 23
        h &= 0x0FFFFFFF
    return h


@dataclass
class RccFile:
    data: bytes
    flags: int = 0
    country: int = 0
    language: int = 1   # QLocale::C, what rcc writes by default


@dataclass
class RccDir:
    children: dict[str, "RccDir | RccFile"] = field(default_factory=dict)


@dataclass
class RccRoot:
    top: RccDir
    tree_off: int
    region_end: int     # first byte after the old data table


def parse(lib: bytes, tree: int, names: int, data: int) -> RccRoot:
    end = data

    def name_at(off: int) -> str:
        n, h = struct.unpack_from(">HI", lib, names + off)
        s = lib[names + off + 6 : names + off + 6 + 2 * n].decode("utf-16-be")
        if qt_hash(s) != h:
            raise RccError(f"name hash mismatch for {s!r}")
        return s

    def node(i: int):
        nonlocal end
        flags, = struct.unpack_from(">H", lib, tree + 14 * i + 4)
        if flags & 2:
            count, first = struct.unpack_from(">II", lib, tree + 14 * i + 6)
            d = RccDir()
            for c in range(first, first + count):
                no, = struct.unpack_from(">I", lib, tree + 14 * c)
                d.children[name_at(no)] = node(c)
            return d
        country, language, doff = struct.unpack_from(">HHI", lib, tree + 14 * i + 6)
        size, = struct.unpack_from(">I", lib, data + doff)
        end = max(end, data + doff + 4 + size)
        return RccFile(bytes(lib[data + doff + 4 : data + doff + 4 + size]), flags, country, language)

    top = node(0)
    if not isinstance(top, RccDir):
        raise RccError("root node is not a directory")
    return RccRoot(top, tree, end)


def files(d: RccDir, prefix: str = "") -> dict[str, RccFile]:
    out: dict[str, RccFile] = {}
    for name, c in d.children.items():
        p = f"{prefix}/{name}"
        if isinstance(c, RccDir):
            out.update(files(c, p))
        else:
            out[":" + p] = c
    return out


def put(top: RccDir, path: str, f: RccFile) -> None:
    """Add or replace the file at ':/a/b.png', creating directories."""
    parts = path.lstrip(":").strip("/").split("/")
    d = top
    for p in parts[:-1]:
        nxt = d.children.setdefault(p, RccDir())
        if not isinstance(nxt, RccDir):
            raise RccError(f"{p} in {path} is a file")
        d = nxt
    d.children[parts[-1]] = f


def serialise(top: RccDir) -> tuple[bytes, bytes, bytes]:
    """(tree, names, data) as rcc lays them out: breadth-first, children sorted by hash."""
    order: list[tuple[str, object]] = [("", top)]
    first_child: dict[int, int] = {}
    i = 0
    while i < len(order):
        _, n = order[i]
        if isinstance(n, RccDir):
            first_child[i] = len(order)
            order.extend(sorted(n.children.items(), key=lambda kv: (qt_hash(kv[0]), kv[0])))
        i += 1
    names = bytearray()
    name_off: dict[str, int] = {}
    data = bytearray()
    tree = bytearray()
    for i, (name, n) in enumerate(order):
        if i == 0:
            no = 0
        else:
            if name not in name_off:
                name_off[name] = len(names)
                enc = name.encode("utf-16-be")
                names += struct.pack(">HI", len(enc) // 2, qt_hash(name)) + enc
            no = name_off[name]
        if isinstance(n, RccDir):
            tree += struct.pack(">IHII", no, 2, len(n.children), first_child[i])
        else:
            tree += struct.pack(">IHHHI", no, n.flags, n.country, n.language, len(data))
            data += struct.pack(">I", len(n.data)) + n.data
    return bytes(tree), bytes(names), bytes(data)


# ------------------------------------------------------------- Thumb-2 add rD, rN, #imm
def _expand_imm(imm12: int) -> Optional[int]:
    """ThumbExpandImm; None for the UNPREDICTABLE zero byte patterns."""
    if imm12 >> 10 == 0:
        b = imm12 & 0xFF
        kind = (imm12 >> 8) & 3
        if kind and b == 0:
            return None
        return (b, b * 0x00010001, b * 0x01000100, b * 0x01010101)[kind]
    unrot = 0x80 | (imm12 & 0x7F)
    rot = imm12 >> 7
    return ((unrot >> rot) | (unrot << (32 - rot))) & 0xFFFFFFFF


def decode_add_imm(ins: bytes) -> tuple[int, int, int]:
    """(rd, rn, imm) of a 4-byte Thumb-2 ADDW (T4) or ADD.W (T3, S=0)."""
    hw1, hw2 = struct.unpack("<HH", ins)
    imm12 = ((hw1 >> 10) & 1) << 11 | ((hw2 >> 12) & 7) << 8 | (hw2 & 0xFF)
    rn, rd = hw1 & 0xF, (hw2 >> 8) & 0xF
    if hw2 & 0x8000:
        raise RccError(f"not an add immediate: {ins.hex()}")
    if hw1 & 0xFBF0 == 0xF200:
        return rd, rn, imm12
    if hw1 & 0xFBF0 == 0xF100:
        v = _expand_imm(imm12)
        if v is None:
            raise RccError(f"bad modified immediate: {ins.hex()}")
        return rd, rn, v
    raise RccError(f"not an add immediate: {ins.hex()}")


def encode_add_imm(rd: int, rn: int, imm: int) -> Optional[bytes]:
    """ADDW if imm < 4096, else ADD.W with a modified immediate; None if neither encodes it."""
    def pack(hw1_base: int, imm12: int) -> bytes:
        hw1 = hw1_base | ((imm12 >> 11) & 1) << 10 | rn
        hw2 = ((imm12 >> 8) & 7) << 12 | rd << 8 | (imm12 & 0xFF)
        return struct.pack("<HH", hw1, hw2)

    if 0 <= imm < 4096:
        return pack(0xF200, imm)
    for imm12 in range(4096):
        if _expand_imm(imm12) == imm:
            return pack(0xF100, imm12)
    return None


def next_encodable(imm: int) -> int:
    """Smallest value >= imm that an add immediate can encode."""
    while encode_add_imm(0, 1, imm) is None:
        imm += 1
    return imm
