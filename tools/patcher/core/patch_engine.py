"""Pure-Python patch builder for Eanon X3 `libinfomodule.so`.

Supports any valid combination of the verified `libinfomodule.so` patches across
all firmwares registered in `tools/patcher/core/firmware.py`:
  - Patch B: Emperor (DSP) restore (`beq.w` -> `b.w`)
  - Patch C: Day/Night follows live ILL at boot (24-byte cave + 8-byte call site; requires Patch B)
  - UI Language String Fixes (20 language tables via ELF RELA + post-.bss string blob)
  - Day/Night by sunrise/sunset ("sun only"; cave after Patch C + state/table blob; requires Patch B)
  - Charcoal wallpapers: picker slots' path strings point at files x3patch installs in /media/flash/nvm/wallpaper

Exact byte-for-byte parity with `tools/build_payload.py` and `tools/strings/strtab.py`.
"""
from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass
from typing import Optional

from . import sun_cave
from .firmware import FirmwareProfile, lookup_firmware, supported_firmware_summary
from .reskin_engine import DEFAULT_ACCENT, ReskinError, normalize_accent
from .resources import tables_final_path
from .sun import DST_RULES, build_table, table_summary
from .wallpaper import STOCK_PATH, Wallpaper, WallpaperError, validate as validate_wallpapers

# Patch C constant length
CAVE_REGION_LEN = 24

# UI string tables (FINDINGS 11)
LANGS = "en zh-CN zh-TW ja nl fr it ko pt ru es th de ar id tr he el pl cs ro".split()
NSTR = 417
R_ARM_RELATIVE = 23
LRM = "\u200e".encode("utf-8")


class PatchError(ValueError):
    """Raised when patch validation or construction fails."""


@dataclass(frozen=True)
class PatchSelection:
    emperor_restore: bool = True   # Patch B
    daynight_ill: bool = True      # Patch C (requires Patch B)
    ui_strings: bool = True        # Language string fixes (tables_final.json)
    wifi40: bool = False           # HT40 Wi-Fi AP (softap.conf, no libinfomodule change)
    diag_extras: bool = False      # Optional extras.flag for deeper hardware/UART diagnostics
    reskin_settings: bool = False  # Theme-coloured Settings images (libsetupviews nvm override, experimental)
    reskin_highlight: bool = False # Theme-coloured list highlight (libcomwidgets nvm override, experimental)
    reskin_home: bool = False      # Theme-coloured home icons (libcomviews resource shadow, experimental)
    reskin_clock: bool = False     # Theme-coloured home clock digits (same libcomviews, experimental)
    theme_accent: str = DEFAULT_ACCENT  # RRGGBB for the four theme stages (wallpapers carry their own colour)
    random_shuffle: bool = False   # Random shuffle play (libapis nvm override via reskin.sh, experimental)
    eq_user_curve: bool = False    # EQ User curve survives presets (libcomeqviews + libcomdspviews, experimental)
    filter_off: bool = False       # HPF/LPF off sent as 'through' (libapis, experimental)
    dps_off: bool = False          # skip the dead DPS/Bongiovi calls (libapis, experimental)
    daynight_sun: bool = False     # Day/Night by sunrise/sunset instead of headlights (requires Patch B)
    sun: Optional["SunConfig"] = None
    wallpapers: tuple = ()         # wallpaper.Wallpaper per replaced picker slot (files go to nvm)

    @property
    def needs_libinfomodule(self) -> bool:
        return self.emperor_restore or self.daynight_ill or self.ui_strings or self.daynight_sun or bool(self.wallpapers)

    @property
    def needs_reskin(self) -> bool:
        return (self.reskin_settings or self.reskin_highlight or self.reskin_home or self.reskin_clock
                or self.random_shuffle or self.eq_user_curve or self.filter_off or self.dps_off)

    def validate(self) -> None:
        if self.daynight_ill and not self.emperor_restore:
            raise PatchError("Day/Night ILL fix (Patch C) requires Emperor Restore (Patch B).")
        if self.daynight_sun:
            if not self.emperor_restore:
                raise PatchError("Day/Night by sunrise/sunset requires Emperor Restore (Patch B).")
            if self.sun is None:
                raise PatchError("Day/Night by sunrise/sunset needs a location.")
            self.sun.validate()
        if self.wallpapers:
            try:
                validate_wallpapers(self.wallpapers)
            except WallpaperError as e:
                raise PatchError(f"Wallpaper: {e}") from e
        try:
            normalize_accent(self.theme_accent)
        except ReskinError as e:
            raise PatchError(str(e)) from e


@dataclass(frozen=True)
class SunConfig:
    """Where the car is, in the terms the unit's clock uses."""
    name: str
    lat: float
    lon: float
    utc_offset_min: int          # standard (winter) offset of the unit's clock
    dst: str = "none"            # sun.DST_RULES key
    clock_follows_dst: bool = True  # the unit's clock is moved to summer time (by hand or by the phone)

    def validate(self) -> None:
        if self.dst not in DST_RULES:
            raise PatchError(f"Unknown summer-time rule {self.dst!r}")
        if not (-90 <= self.lat <= 90 and -180 <= self.lon <= 180 and -720 <= self.utc_offset_min <= 840):
            raise PatchError("Location out of range (latitude -90..90, longitude -180..180, UTC -12..+14 h)")

    def table(self) -> list[tuple[int, int]]:
        return build_table(self.lat, self.lon, self.utc_offset_min, self.dst, self.clock_follows_dst)

    def describe(self) -> str:
        off = self.utc_offset_min
        dst = DST_RULES[self.dst][0] if self.clock_follows_dst else "clock stays on standard time"
        return (f"{self.name} ({self.lat:.2f}, {self.lon:.2f}), UTC{'+' if off >= 0 else '-'}"
                f"{abs(off) // 60}:{abs(off) % 60:02d}, {dst}")


@dataclass
class BuiltPayload:
    binary: bytes
    md5: str
    build_txt: str
    applied_patches: list[str]
    strings_languages: int
    firmware: FirmwareProfile
    stock_md5: str
    files: dict = None             # extra payload files for nvm, e.g. {"wallpaper/wp3.png": bytes}

    def __post_init__(self) -> None:
        if self.files is None:
            self.files = {}


def _md5(b: bytes | bytearray) -> str:
    return hashlib.md5(b).hexdigest()


def _thumb_call(pc: int, target: int, blx: bool) -> bytes:
    """Encode Thumb-2 BL (Thumb target) or BLX imm (ARM target, 4-aligned)."""
    base = (pc + 4) & ~3 if blx else pc + 4
    off = target - base
    if not (-(1 << 24) <= off < (1 << 24)) or (off % (4 if blx else 2)) != 0:
        raise PatchError(f"Thumb call target out of range: pc={pc:#x} target={target:#x}")
    sgn = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (~(i1 ^ sgn)) & 1, (~(i2 ^ sgn)) & 1
    hw1 = 0xF000 | (sgn << 10) | ((off >> 12) & 0x3FF)
    hw2 = (0xC000 if blx else 0xD000) | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


def _apply_patch_b(d: bytearray, fw: FirmwareProfile) -> None:
    if d[fw.patchb_off] != fw.patchb_old:
        raise PatchError(
            f"Unexpected byte at Patch B offset {fw.patchb_off:#x}: "
            f"got {d[fw.patchb_off]:#x}, expected {fw.patchb_old:#x}"
        )
    d[fw.patchb_off] = fw.patchb_new


def _apply_patch_c(d: bytearray, fw: FirmwareProfile) -> None:
    if d[fw.patchb_off] != fw.patchb_new:
        raise PatchError("Patch C requires Patch B to be applied first")
    c, o = fw.patchc_cave, fw.patchc_cave - fw.base
    code = bytearray()
    code += bytes.fromhex("08b5")                                           # push {r3, lr}
    code += _thumb_call(c + len(code), fw.plt_system_dimmer_state, True)    # r0 = saved state 0xa5/0xa6
    code += bytes.fromhex("a628")                                           # cmp r0, #0xa6
    code += bytes.fromhex("03d1")                                           # bne +3 -> only
    code += bytes.fromhex("a520")                                           # movs r0, #0xa5
    code += _thumb_call(c + len(code), fw.plt_exec_dimmer_state, True)      # night saved: go to day
    code += bytes.fromhex("08bd")                                           # pop {r3, pc}
    code += _thumb_call(c + len(code), fw.plt_exec_dimmer_state_only, True) # day saved: as stock
    code += bytes.fromhex("08bd")                                           # pop {r3, pc}
    if len(code) != CAVE_REGION_LEN:
        raise PatchError(f"Patch C cave length mismatch: {len(code)}")
    d[o : o + len(code)] = code
    so = fw.patchc_site - fw.base
    if bytes(d[so : so + 8]) != fw.patchc_site_old:
        raise PatchError("Patch C call site does not match stock bytes")
    d[so : so + 8] = _thumb_call(fw.patchc_site, fw.patchc_cave, False) + bytes.fromhex("00bf00bf")


# ---- ELF / String table manipulation (mirrors tools/strings/strtab.py) ----

class _Elf:
    def __init__(self, data: bytes | bytearray) -> None:
        self.d = bytearray(data)
        d = self.d
        if d[:4] != b"\x7fELF" or d[4] != 1 or d[5] != 1:
            raise PatchError("Input is not a 32-bit little-endian ELF binary")
        self.phoff, self.shoff = struct.unpack_from("<II", d, 0x1C)
        (self.phnum,) = struct.unpack_from("<H", d, 0x2C)
        self.shnum, self.shstrndx = struct.unpack_from("<HH", d, 0x30)
        self.ph = [list(struct.unpack_from("<8I", d, self.phoff + 32 * i)) for i in range(self.phnum)]
        self.sh = [list(struct.unpack_from("<10I", d, self.shoff + 40 * i)) for i in range(self.shnum)]
        so = self.sh[self.shstrndx][4]
        self.shname = [bytes(d[so + s[0] : d.index(b"\0", so + s[0])]).decode() for s in self.sh]

    def loads(self) -> list[list[int]]:
        return [p for p in self.ph if p[0] == 1]

    def v2o(self, v: int) -> int:
        for p in self.loads():
            if p[2] <= v < p[2] + p[4]:
                return v - p[2] + p[1]
        raise PatchError(f"vaddr {v:#x} not file-backed")

    def u32(self, v: int) -> int:
        return struct.unpack_from("<I", self.d, self.v2o(v))[0]

    def put32(self, v: int, x: int) -> None:
        struct.pack_into("<I", self.d, self.v2o(v), x)

    def cstr(self, v: int) -> bytes:
        o = self.v2o(v)
        return bytes(self.d[o : self.d.index(b"\0", o)])

    def section(self, name: str) -> list[int]:
        return self.sh[self.shname.index(name)]


def _strtab_tables(elf: _Elf, tables_va: int) -> list[tuple[int, int]]:
    return [(tables_va + 4 * li, elf.u32(tables_va + 4 * li)) for li in range(len(LANGS))]


def _strtab_extract(elf: _Elf, tables_va: int) -> dict[str, Optional[list[str]]]:
    res: dict[str, Optional[list[str]]] = {}
    for li, (_, t) in enumerate(_strtab_tables(elf, tables_va)):
        res[LANGS[li]] = None if t == 0 else [elf.cstr(elf.u32(t + 4 * i)).decode("utf-8") for i in range(NSTR)]
    return res


def _strtab_rela_index(elf: _Elf) -> dict[int, int]:
    s = elf.section(".rel.dyn")
    if s[9] != 12:
        raise PatchError(f"Expected prelink RELA entries (entsize 12), got {s[9]}")
    idx: dict[int, int] = {}
    for o in range(s[4], s[4] + s[5], 12):
        off, info, _add = struct.unpack_from("<IIi", elf.d, o)
        if (info & 0xFF) == R_ARM_RELATIVE:
            idx[off] = o
    return idx


def _strtab_check(elf: _Elf, tables_va: int) -> None:
    rel = _strtab_rela_index(elf)
    for li, (_, t) in enumerate(_strtab_tables(elf, tables_va)):
        if not t:
            continue
        for i in range(NSTR):
            slot = t + 4 * i
            add = struct.unpack_from("<i", elf.d, rel[slot] + 8)[0] & 0xFFFFFFFF
            if add != elf.u32(slot):
                raise PatchError(f"RELA mismatch in string table {LANGS[li]}[{i}]")
            elf.cstr(add).decode("utf-8")


def _rw_segment(elf: _Elf) -> list[int]:
    rw = [p for p in elf.loads() if p[6] & 2]
    if len(rw) != 1 or rw[0] is not elf.loads()[-1]:
        raise PatchError("Unexpected ELF PT_LOAD layout in libinfomodule.so")
    return rw[0]


def _rw_append_va(elf: _Elf) -> int:
    """Where a blob appended to the RW segment will start (16-aligned, after .bss)."""
    p = _rw_segment(elf)
    return (p[2] + p[5] + 15) & ~15


def _rw_append(elf: _Elf, blob_va: int, blob: bytes | bytearray) -> None:
    """Append `blob` at `blob_va` to the last (RW) PT_LOAD: .bss becomes file-backed zeros, the
    segment grows, and everything after it in the file (section headers) moves down."""
    p = _rw_segment(elf)
    if blob_va != _rw_append_va(elf):
        raise PatchError("RW blob address changed")
    fend = p[1] + p[4]
    blob = bytearray(blob)
    grow = blob_va - p[2] - p[4] + len(blob)
    grow_al = (grow + 3) & ~3
    blob += b"\0" * (grow_al - grow)
    ins = bytes(blob_va - p[2] - p[4]) + bytes(blob)
    d = elf.d
    d[fend:fend] = ins
    shift = len(ins)
    elf.shoff += shift
    struct.pack_into("<I", d, 0x20, elf.shoff)

    for q in elf.ph:
        if q is p:
            q[4] = q[5] = blob_va - p[2] + len(blob)
        elif q[1] >= fend and q[4]:
            q[1] += shift
    for i, q in enumerate(elf.ph):
        struct.pack_into("<8I", d, elf.phoff + 32 * i, *q)
    for i, s in enumerate(elf.sh):
        if (s[2] & 2) == 0 and s[4] >= fend:
            s[4] += shift
        struct.pack_into("<10I", d, elf.shoff + 40 * i, *s)


def _thumb_b(pc: int, target: int) -> bytes:
    """Encode Thumb-2 B.W (T4) to a Thumb target."""
    off = target - (pc + 4)
    if not (-(1 << 24) <= off < (1 << 24)) or off % 2:
        raise PatchError(f"Thumb branch target out of range: pc={pc:#x} target={target:#x}")
    sgn = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (~(i1 ^ sgn)) & 1, (~(i2 ^ sgn)) & 1
    hw1 = 0xF000 | (sgn << 10) | ((off >> 12) & 0x3FF)
    hw2 = 0x9000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


SUN_BOOT_CHECKS = 6   # checks (~10 s apart) after start that always apply the sun state


def sun_state_blob(table: list[tuple[int, int]]) -> bytes:
    """State block read by sun_cave.S: flags, then 366 x (u16 sunrise, u16 sunset)."""
    if len(table) != 366 or any(not (0 <= a <= 1440 and 0 <= b <= 1440) for a, b in table):
        raise PatchError("Sun table must have 366 entries of minutes 0..1440")
    head = struct.pack("<BBHB3x", 0, 0xFF, 0, SUN_BOOT_CHECKS)
    return head + b"".join(struct.pack("<HH", a, b) for a, b in table)


def _apply_sun(d: bytearray, fw: FirmwareProfile, cfg: SunConfig) -> tuple[bytearray, int]:
    """Day/night by sunrise/sunset. Returns (new data, state block vaddr)."""
    sc = fw.sun
    if sc is None:
        raise PatchError(f"Day/Night by sunrise/sunset is not available for {fw.name} yet.")
    if d[fw.patchb_off] != fw.patchb_new:
        raise PatchError("Day/Night by sunrise/sunset requires Patch B to be applied first")
    code = bytearray(sun_cave.CODE)
    L = sun_cave.LABELS
    if sc.cave + len(code) > sc.cave_end:
        raise PatchError("Sun code does not fit the dead branch")
    if sc.cave & 3:
        raise PatchError("Sun cave must be 4-aligned (the code's literal pool assumes it)")

    def at(lbl: str) -> int:
        return sc.cave + L[lbl]

    def put(lbl: str, b: bytes) -> None:
        o = L[lbl]
        if code[o : o + 4] not in (bytes.fromhex("00f000f8"), bytes.fromhex("00f000b8"), bytes(4)):
            raise PatchError(f"sun_cave placeholder {lbl} not found")
        code[o : o + 4] = b

    for site, old in ((sc.tick_site, sc.tick_site_old), (sc.ill_func, sc.ill_func_old)):
        o = site - fw.base
        if bytes(d[o : o + 4]) != old:
            raise PatchError(f"Sun patch site {site:#x} does not match stock bytes")

    elf = _Elf(d)
    state_va = _rw_append_va(elf)
    _rw_append(elf, state_va, sun_state_blob(cfg.table()))
    d = elf.d

    put("CALL_CURRENT_DATETIME", _thumb_call(at("CALL_CURRENT_DATETIME"), sc.plt_current_datetime, True))
    put("CALL_TO_TIME_T", _thumb_call(at("CALL_TO_TIME_T"), sc.plt_to_time_t, True))
    put("CALL_DTOR", _thumb_call(at("CALL_DTOR"), sc.plt_datetime_dtor, True))
    put("CALL_ILL", _thumb_call(at("CALL_ILL"), sc.ill_func, False))
    put("JMP_ILL_BODY", _thumb_b(at("JMP_ILL_BODY"), sc.ill_func + 4))
    for lit, anc, target in (
        ("LIT_STATE_TICK", "ANC_STATE_TICK", state_va),
        ("LIT_GOT_MCUCB", "ANC_GOT_MCUCB", sc.got_mcu_callback),
    ):
        put(lit, struct.pack("<I", (target - (at(anc) + 4)) & 0xFFFFFFFF))

    o = sc.cave - fw.base
    d[o : o + len(code)] = code
    o = sc.tick_site - fw.base
    d[o : o + 4] = _thumb_b(sc.tick_site, at("sun_tick"))
    o = sc.ill_func - fw.base
    d[o : o + 4] = _thumb_b(sc.ill_func, at("ill_filter"))
    return d, state_va


def _apply_ui_strings(
    data: bytearray,
    tables_json: dict[str, Optional[list[str]]],
    fw: FirmwareProfile,
) -> tuple[bytearray, int]:
    elf = _Elf(data)
    stock = _strtab_extract(elf, fw.tables_va)
    tabs = _strtab_tables(elf, fw.tables_va)

    # Match build_payload.py + strtab.py expand() ordering & LRM preservation
    want: dict[str, dict[int, str]] = {}
    for lang, tab in tables_json.items():
        if not tab or not stock.get(lang):
            continue
        t = tabs[LANGS.index(lang)][1]
        if t == 0:
            continue
        ch: dict[int, str] = {}
        for i, s in enumerate(tab):
            if s != stock[lang][i]:
                val = s
                if elf.cstr(elf.u32(t + 4 * i)).startswith(LRM) and not val.startswith("\u200e"):
                    val = "\u200e" + val
                ch[i] = val
        if ch:
            want[lang] = ch

    if not want:
        return data, 0

    rel = _strtab_rela_index(elf)
    blob_va = _rw_append_va(elf)
    blob = bytearray()
    seen: dict[bytes, int] = {}
    edits: list[tuple[int, int]] = []

    for lang, m in want.items():
        t = tabs[LANGS.index(lang)][1]
        for i, s in m.items():
            b = s.encode("utf-8")
            if b"\0" in b:
                raise PatchError("Embedded NUL in UI string")
            if elf.cstr(elf.u32(t + 4 * i)) == b:
                continue
            if b not in seen:
                seen[b] = blob_va + len(blob)
                blob += b + b"\0"
            edits.append((t + 4 * i, seen[b]))

    _rw_append(elf, blob_va, blob)
    d = elf.d

    for slot, va in edits:
        if slot not in rel:
            raise PatchError(f"Slot {slot:#x} has no R_ARM_RELATIVE relocation")
        elf.put32(slot, va)
        struct.pack_into("<i", d, rel[slot] + 8, va)

    # Verify rebuilt ELF string tables round-trip cleanly
    check_elf = _Elf(d)
    _strtab_check(check_elf, fw.tables_va)
    got = _strtab_extract(check_elf, fw.tables_va)
    for lang, m in want.items():
        for i, s in m.items():
            if got[lang][i] != s:
                raise PatchError(f"Post-build verification failed for {lang}[{i}]")

    return d, len(want)


def _apply_wallpapers(d: bytearray, fw: FirmwareProfile, walls) -> None:
    """Point the chosen picker slots at nvm files: rewrite their path strings in place (same length or
    shorter, NUL padded). The pointer table (relocated) is not touched."""
    if fw.wallpaper_paths is None:
        raise PatchError(f"Wallpapers are not ported to {fw.name} yet.")
    for w in walls:
        old = STOCK_PATH.format(n=w.slot).encode() + b"\0"
        off = fw.wallpaper_paths + (w.slot - 1) * len(old)
        if bytes(d[off : off + len(old)]) != old:
            raise PatchError(f"wallpaper slot {w.slot}: path string not found at {off:#x} (already patched?)")
        new = w.unit_path.encode()
        if len(new) >= len(old):
            raise PatchError("wallpaper path too long")
        d[off : off + len(old)] = new + bytes(len(old) - len(new))


def build_libinfomodule(
    stock_bytes: bytes,
    selection: PatchSelection,
    tables_json: Optional[dict[str, Optional[list[str]]]] = None,
) -> BuiltPayload:
    """Build a patched `libinfomodule.so` from a supported stock firmware build."""
    selection.validate()
    if not selection.needs_libinfomodule:
        raise PatchError("No libinfomodule.so patches were selected.")

    in_md5 = _md5(stock_bytes)
    fw = lookup_firmware(in_md5)
    if fw is None:
        raise PatchError(
            f"Refusing to patch: stock libinfomodule.so MD5 is {in_md5}.\n"
            f"Supported stock firmwares:\n{supported_firmware_summary()}"
        )

    d = bytearray(stock_bytes)
    applied: list[str] = []

    if selection.emperor_restore:
        _apply_patch_b(d, fw)
        applied.append("emperor-restore")

    n_langs = 0
    if selection.ui_strings:
        if tables_json is None:
            tables_json = json.loads(tables_final_path().read_text(encoding="utf-8"))
        d, n_langs = _apply_ui_strings(d, tables_json, fw)
        applied.append("ui-strings")

    # Apply Patch C after string table rebuild (matches tools/build_payload.py)
    if selection.daynight_ill:
        _apply_patch_c(d, fw)
        applied.append("daynight-ill")

    sun_line = ""
    if selection.daynight_sun:
        assert selection.sun is not None
        d, state_va = _apply_sun(d, fw, selection.sun)
        applied.append("daynight-sun")
        sun_line = (f"sun     {selection.sun.describe()}; state {state_va:#x}\n"
                    f"        {table_summary(selection.sun.table())}\n")

    wall_lines = ""
    files: dict[str, bytes] = {}
    if selection.wallpapers:
        _apply_wallpapers(d, fw, selection.wallpapers)
        applied.append("wallpapers")
        for w in sorted(selection.wallpapers, key=lambda w: w.slot):
            files[f"wallpaper/{w.file_name}"] = w.data
            wall_lines += f"wallpaper slot {w.slot}: {w.label} -> {w.unit_path} (md5 {_md5(w.data)}, {len(w.data)} bytes)\n"

    out_bytes = bytes(d)
    out_md5 = _md5(out_bytes)
    strings_line = f"tables_final.json ({n_langs} languages)" if selection.ui_strings else "stock (unchanged)"
    patch_names = " ".join(p for p in applied if p != "ui-strings") or "none"
    build_txt = (
        f"firmware {fw.name}\n"
        f"input   libinfomodule.so md5 {fw.stock_md5}\n"
        f"patches {patch_names}\n"
        f"strings {strings_line}\n"
        f"{sun_line}"
        f"{wall_lines}"
        f"output  libinfomodule.so md5 {out_md5}, {len(out_bytes)} bytes\n"
    )
    return BuiltPayload(
        binary=out_bytes,
        md5=out_md5,
        build_txt=build_txt,
        applied_patches=applied,
        strings_languages=n_langs,
        firmware=fw,
        stock_md5=fw.stock_md5,
        files=files,
    )
