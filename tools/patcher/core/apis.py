"""libapis.so.1 (X3_20250718) builder: one nvm override can carry several independent code fixes.

  shuffle     random shuffle play (core/shuffle.py, FINDINGS 21)
  dps_off     AudioControl::setDpsEnable / setDpsUserGain return at once (FINDINGS 22.3, docs/discoveries/audio-fixes.md): DPS
              (Bongiovi) is compiled out of the audio driver, so every call only produced
              "plz check dps is enabled in DSP" / "enable dps failed"; there is no DPS control in the UI
  filter_off  AudioControl::setFilter sends a high/low-pass with fc 0 as "through" (FINDINGS 22.2):
              stock "filter off" (SpeakerExec::onOffFilterSetting) keeps the HPF/LPF type with fc 0,
              which the DSP refuses ("set eq failed"), so switching a filter off never reached the DSP

All fixes keep the file size. filter_off needs 12 bytes of code: they go in the zero padding after
the text segment (PT_LOAD[1] grows over them), so it does not depend on the shuffle cave.
"""
from __future__ import annotations

import hashlib
import struct

from . import shuffle

APIS = shuffle.APIS
APIS_PATH = shuffle.APIS_PATH
STOCK_MD5 = shuffle.STOCK_MD5
BASE = shuffle.BASE

# dps_off: first instruction pair of each setter -> `bx lr; nop` (both callers ignore the result:
# libsetupmodule exeBongiovi 0x8b24 and libcomdspviews exeDpsSetting 0x1d186)
DPS_SITES = (
    (0x41D454C0, bytes.fromhex("836870b5")),   # setDpsEnable(bool): ldr r3,[r0,#8]; push {r4-r6,lr}
    (0x41D45760, bytes.fromhex("836830b5")),   # setDpsUserGain(float): ldr r3,[r0,#8]; push {r4,r5,lr}
)
RET = bytes.fromhex("704700bf")                # bx lr; nop

# filter_off: in setFilter, after the band (r3) was chosen from the filter type (r1: 1 HPF -> band 19,
# 0 LPF -> band 18, else through), `ldrsh.w r2,[r5]` (gain) becomes `bl FILTER_CAVE`, which redoes it
# and, when fc (AudioFilter_t +0x10) is 0, sets r1 = 2 so the stock code writes type 0 (through), fc 0.
FILTER_SITE = 0x41D4591E
FILTER_STOCK = bytes.fromhex("b5f90020")
FILTER_CAVE_CODE = bytes.fromhex(
    "b5f90020"   # ldrsh.w r2, [r5]       (the replaced instruction)
    "288a"       # ldrh    r0, [r5, #0x10] fc (r0 is free here: next use is createApp's result)
    "00b9"       # cbnz    r0, 1f
    "0221"       # movs    r1, #2          through
    "7047"       # 1: bx   lr
)
TEXT_END = 0x41DBBB44          # end of PT_LOAD[1] (text, r-x); zero padding up to file 0xac1a0
PAD_END_OFF = 0xAC1A0
FILTER_CAVE = TEXT_END


class ApisError(ValueError):
    pass


def _off(va: int) -> int:
    return va - BASE


def _bl(pc: int, target: int) -> bytes:
    off = target - (pc + 4)
    if not (-(1 << 24) <= off < (1 << 24)) or off % 2:
        raise ApisError(f"bl out of range: pc={pc:#x} target={target:#x}")
    s = (off >> 24) & 1
    j1, j2 = (~(((off >> 23) & 1) ^ s)) & 1, (~(((off >> 22) & 1) ^ s)) & 1
    hw1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


def build_libapis(stock: bytes, shuffle_fix: bool = True, dps_off: bool = False, filter_off: bool = False) -> bytes:
    """Patched libapis.so.1 with the selected fixes; ApisError (or ShuffleError) for anything else."""
    if not (shuffle_fix or dps_off or filter_off):
        raise ApisError("no libapis fix selected")
    got = hashlib.md5(stock).hexdigest()
    if got != STOCK_MD5:
        raise ApisError(f"Refusing to patch: stock {APIS} md5 is {got}, expected {STOCK_MD5} (X3_20250718).")
    d = bytearray(shuffle.build_libapis(stock) if shuffle_fix else stock)

    def put(va: int, old: bytes, new: bytes) -> None:
        o = _off(va)
        if bytes(d[o:o + len(old)]) != old:
            raise ApisError(f"unexpected bytes at {va:#x}: {bytes(d[o:o + len(old)]).hex()} (want {old.hex()})")
        d[o:o + len(new)] = new

    if dps_off:
        for va, old in DPS_SITES:
            put(va, old, RET)
    if filter_off:
        o = _off(FILTER_CAVE)
        end = o + len(FILTER_CAVE_CODE)
        if any(d[o:PAD_END_OFF]) or end > PAD_END_OFF:
            raise ApisError("no free padding after the text segment")
        phoff, = struct.unpack_from("<I", d, 0x1C)
        ptype, poff, pvaddr, _pa, filesz, memsz, flags = struct.unpack_from("<7I", d, phoff + 32)
        if (ptype, poff, pvaddr, filesz, memsz, flags) != (1, 0, BASE, o, o, 5):
            raise ApisError("unexpected text segment header")
        struct.pack_into("<II", d, phoff + 32 + 16, end, end)
        d[o:end] = FILTER_CAVE_CODE
        put(FILTER_SITE, FILTER_STOCK, _bl(FILTER_SITE, FILTER_CAVE))
    return bytes(d)
