"""Keep the EQ User curve when a preset is chosen (X3_20250718). Design and evidence:
docs/discoveries/audio-fixes.md, FINDINGS 5.4 and 22.1.

Both EQ views (ComEqView in libcomeqviews, DspEQView in libcomdspviews) save only one curve,
audio.EQ.custom (SetupStrIdConst::setupAEQCustom). Choosing a preset saves the preset's curve there,
and that is right for the boot restore: libsetupmodule's exeSetupEq applies audio.EQ.custom to the
DSP whatever the mode (libsetupmodule 0xaa6e reads GOT 0x198f0 = setupAEQCustom, 0xabba setEqGain).
But the view reads its User mode (7) back from the same key, so after a restart with a preset
selected, User shows the preset. The DSP EQ page is built only when it is first opened
(libcomdspviews page switch, `operator new(0x50)` + DspEQView ctor), so the boot restore must keep
applying the current curve: we cannot just stop saving presets.

The patch keeps audio.EQ.custom as stock and also saves the User curve as audio.EQ.user (saved
whenever a save happens in mode 7, and on Reset, which sets User to the reset curve as stock does).
User is read from audio.EQ.user when it exists, else from audio.EQ.custom (stock). Code:
asm/eq_user_cave.S, placed in the zero padding after the text segment (PT_LOAD[0] grows over it).
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from . import eq_user_cave


class EqUserError(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    soname: str
    path: str
    stock_md5: str
    save: int            # saveEqSetting (vaddr == file offset; not prelinked)
    read: int            # readEqSetting
    mode_off: int        # view's current mode
    read_key: int        # readEqSetting: `ldr r2,[pc,#..]; ldr r1,[r3,r2]` (key = setupAEQCustom)
    read_key_stock: bytes
    read_user_call: int  # initData / initEQData: blx readEqSetting@plt
    read_reset_call: int  # resetEqDataDefault: blx readEqSetting@plt
    read_plt: int
    plt_read_setting: int  # DataSaveControl::readSettingData@plt
    plt_variant_dtor: int  # QVariant::~QVariant@plt
    got_key: int           # GOT slot of SetupStrIdConst::setupAEQCustom
    got_null: int          # GOT slot of QArrayData::shared_null
    cave: int              # start of the text segment's tail padding (end of PT_LOAD[0])
    pad_end: int           # file offset of the next segment


COMEQ = Target(
    soname="libcomeqviews.so.1", path="lib/libcomeqviews.so.1.0.0", stock_md5="8e716bc40c99b5516faf4532d9758668",
    save=0x8F4C, read=0xA490, mode_off=0x30,
    read_key=0xA4C8, read_key_stock=bytes.fromhex("7b4a9958"),
    read_user_call=0xA94C, read_reset_call=0xAC8E, read_plt=0x7ABC,
    plt_read_setting=0x79E4, plt_variant_dtor=0x7808,
    got_key=0x2CA4C, got_null=0x2CA28, cave=0x23848, pad_end=0x24000,
)
COMDSP = Target(
    soname="libcomdspviews.so.1", path="lib/libcomdspviews.so.1.0.0", stock_md5="12a364db02859b1e72df7e68b617fea6",
    save=0x1122C, read=0x11318, mode_off=0x48,
    read_key=0x11352, read_key_stock=bytes.fromhex("414a9958"),
    read_user_call=0x1169C, read_reset_call=0x11B0A, read_plt=0xDE34,
    plt_read_setting=0xD468, plt_variant_dtor=0xD154,
    got_key=0x715D8, got_null=0x715A4, cave=0x6FD2C, pad_end=0x70000,
)
TARGETS = {t.soname: t for t in (COMEQ, COMDSP)}

# saveEqSetting is the same code in both libraries (only its literal pool differs)
SAVE_PUSH = bytes.fromhex("2de9f047")        # push.w {r4-r10,lr}
SAVE_KEY_OFF, SAVE_KEY_STOCK = 0x8C, bytes.fromhex("164bf858")   # ldr r3,[pc,#0x58]; ldr r0,[r7,r3]
SAVE_KEY_NEW = bytes.fromhex("0c9800bf")     # ldr r0,[sp,#0x30]; nop
SAVE_POP_OFF, SAVE_POP_STOCK = 0xA8, bytes.fromhex("bde8f087")    # pop.w {r4-r10,pc}
SAVE_POP_NEW = bytes.fromhex("bde8fc87")     # pop.w {r2,r3,r4-r10,pc}
NOP2 = bytes.fromhex("00bf00bf")
USER_KEY = "audio.EQ.user"


def thumb_call(pc: int, target: int, blx: bool) -> bytes:
    """Thumb-2 BL (Thumb target) or BLX imm (ARM target, 4-aligned)."""
    base = (pc + 4) & ~3 if blx else pc + 4
    off = target - base
    if not (-(1 << 24) <= off < (1 << 24)) or off % (4 if blx else 2):
        raise EqUserError(f"call target out of range: pc={pc:#x} target={target:#x}")
    return _t32(off, 0xC000 if blx else 0xD000)


def thumb_bw(pc: int, target: int) -> bytes:
    """Thumb-2 B.W (T4)."""
    off = target - (pc + 4)
    if not (-(1 << 24) <= off < (1 << 24)) or off % 2:
        raise EqUserError(f"branch target out of range: pc={pc:#x} target={target:#x}")
    return _t32(off, 0x9000)


def _t32(off: int, kind: int) -> bytes:
    s = (off >> 24) & 1
    j1, j2 = (~(((off >> 23) & 1) ^ s)) & 1, (~(((off >> 22) & 1) ^ s)) & 1
    hw1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = kind | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


def cave_code(t: Target) -> bytes:
    """The cave for one library, every placeholder filled."""
    code = bytearray(eq_user_cave.CODE)
    L = eq_user_cave.LABELS
    at = t.cave

    def put(label: str, b: bytes) -> None:
        o = L[label]
        code[o:o + len(b)] = b

    if not 0 <= t.mode_off <= 124 or t.mode_off % 4:
        raise EqUserError("mode offset does not fit ldr r2,[r0,#imm]")
    put("MODE_LOAD", (0x6800 | (t.mode_off // 4) << 6 | 0 << 3 | 2).to_bytes(2, "little"))
    put("J_SAVE_BODY", thumb_bw(at + L["J_SAVE_BODY"], t.save + 4))
    put("CALL_READ", thumb_call(at + L["CALL_READ"], t.plt_read_setting, True))
    put("CALL_VDTOR", thumb_call(at + L["CALL_VDTOR"], t.plt_variant_dtor, True))
    for lab in ("BL_READ_U", "BL_READ_S", "BL_READ_R"):
        put(lab, thumb_call(at + L[lab], t.read, False))
    for lit, add, slot in (("LIT_KEY_S", "ADD_KEY_S", t.got_key), ("LIT_KEY_U", "ADD_KEY_U", t.got_key),
                           ("LIT_KEY_R", "ADD_KEY_R", t.got_key), ("LIT_NULL", "ADD_NULL", t.got_null)):
        put(lit, struct.pack("<i", slot - (at + L[add] + 4)))
    return bytes(code)


def build(soname: str, stock: bytes) -> bytes:
    """Patched library for X3_20250718 stock bytes; EqUserError for anything else."""
    t = TARGETS.get(soname)
    if t is None:
        raise EqUserError(f"{soname} is not an EQ library this patch knows")
    got = hashlib.md5(stock).hexdigest()
    if got != t.stock_md5:
        raise EqUserError(f"Refusing to patch: stock {soname} md5 is {got}, expected {t.stock_md5} (X3_20250718).")
    d = bytearray(stock)

    def put(off: int, old: bytes, new: bytes) -> None:
        if bytes(d[off:off + len(old)]) != old:
            raise EqUserError(f"{soname}: unexpected bytes at {off:#x}: {bytes(d[off:off + len(old)]).hex()} (want {old.hex()})")
        d[off:off + len(new)] = new

    code = cave_code(t)
    if t.cave % 4 or t.cave + len(code) > t.pad_end or any(d[t.cave:t.pad_end]):
        raise EqUserError(f"{soname}: no free padding for the cave")
    # PT_LOAD[0] (text, r-x) must end exactly where the padding starts; grow it over the cave
    phoff, = struct.unpack_from("<I", d, 0x1C)
    ptype, poff, pvaddr, _pa, filesz, memsz, flags = struct.unpack_from("<7I", d, phoff + 32)
    if (ptype, poff, pvaddr, filesz, memsz, flags) != (1, 0, 0, t.cave, t.cave, 5):
        raise EqUserError(f"{soname}: unexpected text segment header")
    struct.pack_into("<II", d, phoff + 32 + 16, t.cave + len(code), t.cave + len(code))
    d[t.cave:t.cave + len(code)] = code

    L = eq_user_cave.LABELS
    put(t.save, SAVE_PUSH, thumb_bw(t.save, t.cave + L["save_hook"]))
    put(t.save + SAVE_KEY_OFF, SAVE_KEY_STOCK, SAVE_KEY_NEW)
    put(t.save + SAVE_POP_OFF, SAVE_POP_STOCK, SAVE_POP_NEW)
    put(t.read_key, t.read_key_stock, NOP2)
    put(t.read_user_call, thumb_call(t.read_user_call, t.read_plt, True), thumb_call(t.read_user_call, t.cave + L["read_user"], False))
    put(t.read_reset_call, thumb_call(t.read_reset_call, t.read_plt, True), thumb_call(t.read_reset_call, t.cave + L["read_reset"], False))
    return bytes(d)
