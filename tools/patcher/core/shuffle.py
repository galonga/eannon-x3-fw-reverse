"""Random shuffle play: patch libapis.so.1 (X3_20250718). Design and evidence: docs/discoveries/shuffle.md, FINDINGS 21.

Stock shuffle (MediaPlaylistNavigatorPrivate in libapis) has three faults:
  * qrand() is never seeded (no qsrand/srand import in the Launcher or any spapp library), so the order is
    the same after every start;
  * only the first getCountPerPage() = 80 positions are shuffled, and that one permutation is reused for
    every block of 80 songs, which play block after block in folder order;
  * the draw-and-remove loop is O(n^2) in QList calls.
The patch makes the shuffle cover the whole list (the five getCountPerPage() calls in the navigator ask
mediaCount() instead, which also puts nextItemPos/previousItemPos on their single-block path) and replaces
the draw loop with an in-place Fisher-Yates seeded from the clock (shuffle_cave.S). Same size, same layout:
only code bytes change.
"""
from __future__ import annotations

import hashlib

from . import shuffle_cave

APIS = "libapis.so.1"
APIS_PATH = "lib/libapis.so.1.0.0"
STOCK_MD5 = "6f02e18a787acf3ce0e5afda3b7bfec5"   # X3_20250718
BASE = 0x41D10000                                  # prelinked; the text PT_LOAD maps file offset 0 here

PLT_GET_COUNT_PER_PAGE = 0x41D35A24   # MediaPlaylistProvider::getCountPerPage() (returns 80)
PLT_MEDIA_COUNT = 0x41D372BC          # MediaPlaylistProvider::mediaCount()
PLT_QTIME_CURRENT = 0x41D34FC0        # QTime::currentTime()
PER_PAGE_CALLS = (
    0x41D4CDB8,   # nextItemPos
    0x41D4D18E,   # previousItemPos
    0x41D4D93A,   # updateShuffle: n = min(perPage, mediaCount)
    0x41D4DB4E,   # updateShuffle, keep-order path: page base
    0x41D4DB62,   # updateShuffle, keep-order path: index in page
)
FILL_TARGET = 0x41D4D96A              # fill loop's `mov r0, r5` (local list) -> `mov r0, r6` (this+0x18)
DRAW_LOOP = 0x41D4D97A                # .. 0x41D4DA06: replaced by shuffle_cave
DRAW_LOOP_END = 0x41D4DA06
DEBUG_DUMP = 0x41D4DA5A               # qDebug() of the whole list; skipped: `b 0x41D4DB0C`
DEBUG_DUMP_END = 0x41D4DB0C

# stock bytes at the sites (checked before patching, besides the whole-file md5)
STOCK_DRAW_LOOP_MD5 = "f291e8a0f05347ad5e0aa7744cd1c8e7"   # 0x8c stock bytes of the draw loop
STOCK_FILL = bytes.fromhex("2846")
STOCK_DEBUG = bytes.fromhex("0123")


class ShuffleError(ValueError):
    pass


def _off(va: int) -> int:
    return va - BASE


def _thumb_call(pc: int, target: int, blx: bool) -> bytes:
    """Thumb-2 BL (Thumb target) or BLX imm (ARM target, 4-aligned)."""
    base = (pc + 4) & ~3 if blx else pc + 4
    off = target - base
    if not (-(1 << 24) <= off < (1 << 24)) or off % (4 if blx else 2):
        raise ShuffleError(f"call target out of range: pc={pc:#x} target={target:#x}")
    s = (off >> 24) & 1
    j1, j2 = (~(((off >> 23) & 1) ^ s)) & 1, (~(((off >> 22) & 1) ^ s)) & 1
    hw1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = (0xC000 if blx else 0xD000) | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


def _thumb_b16(pc: int, target: int) -> bytes:
    """Thumb B (T2, 16-bit, +-2 KB)."""
    off = target - (pc + 4)
    if not (-2048 <= off < 2048) or off % 2:
        raise ShuffleError(f"short branch out of range: pc={pc:#x} target={target:#x}")
    return (0xE000 | ((off >> 1) & 0x7FF)).to_bytes(2, "little")


def build_libapis(stock: bytes) -> bytes:
    """The patched libapis.so.1 for X3_20250718 stock bytes; ShuffleError for anything else."""
    got = hashlib.md5(stock).hexdigest()
    if got != STOCK_MD5:
        raise ShuffleError(f"Refusing to patch: stock {APIS} md5 is {got}, expected {STOCK_MD5} (X3_20250718).")
    d = bytearray(stock)

    def put(va: int, old: bytes, new: bytes) -> None:
        o = _off(va)
        if bytes(d[o : o + len(old)]) != old:
            raise ShuffleError(f"unexpected bytes at {va:#x}: {bytes(d[o:o + len(old)]).hex()} (want {old.hex()})")
        d[o : o + len(new)] = new

    for pc in PER_PAGE_CALLS:
        put(pc, _thumb_call(pc, PLT_GET_COUNT_PER_PAGE, True), _thumb_call(pc, PLT_MEDIA_COUNT, True))
    put(FILL_TARGET, STOCK_FILL, bytes.fromhex("3046"))

    code = bytearray(shuffle_cave.CODE)
    L = shuffle_cave.LABELS
    if len(code) != DRAW_LOOP_END - DRAW_LOOP or L["resume"] != len(code):
        raise ShuffleError("shuffle_cave does not fill the draw loop exactly; rebuild it")
    call = DRAW_LOOP + L["CALL_QTIME"]
    code[L["CALL_QTIME"] : L["CALL_QTIME"] + 4] = _thumb_call(call, PLT_QTIME_CURRENT, True)
    o = _off(DRAW_LOOP)
    if hashlib.md5(d[o : o + len(code)]).hexdigest() != STOCK_DRAW_LOOP_MD5:
        raise ShuffleError("unexpected bytes in the stock draw loop")
    d[o : o + len(code)] = code

    put(DEBUG_DUMP, STOCK_DEBUG, _thumb_b16(DEBUG_DUMP, DEBUG_DUMP_END))
    return bytes(d)
