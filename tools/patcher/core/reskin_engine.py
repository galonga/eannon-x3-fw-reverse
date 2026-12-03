"""Pure-Python colour reskin (amber by default) for Eanon X3 UI libraries (no Pillow, no external tools).

The X3 UI libraries embed their images as uncompressed Qt rcc entries: a 4-byte big-endian
length followed by the raw PNG. This module recolours those PNGs in place (bright blue/cyan ->
accent hue, dark/mid navy -> neutral graphite) and patches `movs` colour immediates.

Stages (docs/discoveries/ui-resources.md, patches/reskin-amber.json):
  - libsetupviews.so.1: Settings images (39 of 97 PNGs change; colour swatches skipped)
  - libcomwidgets.so.1: list highlight colour, 3 immediates in styleDelegate::paint
  - libcomviews.so.1: home icon shadows. The home plugin (libhomelauncher) is loaded by full path,
    so it can't be overridden from nvm. Instead its icon paths are added, with glyphs in the theme colour, to the
    springframe rcc root in libcomviews, which Launcher loads (and registers) first; Qt serves a
    path from the first root that has it. See rcc.py.

Every image keeps its rcc entry offset and the library keeps its size: a re-encoded PNG must
fit the original slot (lossless first, then exact palette, then a quantised palette), or the
image is left as stock. Output bytes depend only on this code and the zlib build.
"""
from __future__ import annotations

import colorsys
import copy
import hashlib
import re
import struct
import zlib
from dataclasses import dataclass, field
from typing import Optional

from . import apis, rcc, shuffle
from . import eq_user as _eq

# ---- X3_20250718 targets (FINDINGS 19) ----
SETUPVIEWS = "libsetupviews.so.1"
COMWIDGETS = "libcomwidgets.so.1"
COMVIEWS = "libcomviews.so.1"
APIS = shuffle.APIS                       # libapis.so.1: shuffle / DPS / filter-off code fixes (core/apis.py), not a reskin
COMEQVIEWS = _eq.COMEQ.soname         # EQ User curve fix (core/eq_user.py), not a reskin
COMDSPVIEWS = _eq.COMDSP.soname
HOMELAUNCHER = "libhomelauncher.so"      # read only: source of the home icons, never installed
SPAPP_PATHS = {                           # installed to nvm
    SETUPVIEWS: "lib/libsetupviews.so.1.0.0",
    COMWIDGETS: "lib/libcomwidgets.so.1.0.0",
    COMVIEWS: "lib/libcomviews.so.1.0.0",
    APIS: shuffle.APIS_PATH,
    COMEQVIEWS: _eq.COMEQ.path,
    COMDSPVIEWS: _eq.COMDSP.path,
}
SOURCE_PATHS = {HOMELAUNCHER: "lib/activity/default/libhomelauncher.so"}
ALL_STOCK_PATHS = {**SPAPP_PATHS, **SOURCE_PATHS}   # everything a build may read
STOCK_MD5 = {
    SETUPVIEWS: "89aaa1ea3fb53adf6172592a89f29588",
    COMWIDGETS: "3672ff479db9e74d0a34172ec65268bd",
    COMVIEWS: "7386051092f69dcdae9a59ac74ac56bb",
    HOMELAUNCHER: "a29d979a7540d312bea3bf1d8f0c3891",
    APIS: shuffle.STOCK_MD5,
    COMEQVIEWS: _eq.COMEQ.stock_md5,
    COMDSPVIEWS: _eq.COMDSP.stock_md5,
}
DEFAULT_ACCENT = "ffa000"
# theme colours offered by the patcher (any RRGGBB works; amber is the tested one)
THEME_COLOURS = {
    "Amber": "ffa000",
    "Orange": "ff6d00",
    "Red": "e53935",
    "Green": "43a047",
    "Teal": "00bfa5",
    "Blue": "2979ff",
    "Violet": "9c6ade",
    "White": "e0e0e0",
}
MIN_ACCENT_V = 0.45                  # darker accents are unreadable on the dark panels and list rows
# PNGs that show a real colour (key-light swatches blue/cyan, colour wheel): never recolour
SETUPVIEWS_SKIP = (0x58B77, 0x68822, 0x63D42)
# styleDelegate::paint: movs r1,#0x41; movs r2,#0xd4; movs r3,#0xeb (list highlight #41d4eb)
HIGHLIGHT_OFF = 0x1FD32
HIGHLIGHT_OLD = "41d4eb"
# libhomelauncher qInitResources_image tables (file offsets)
HOME_TABLES = (0x184CA, 0x187A2, 0x1900A)
# libcomviews springframe root: tree at file 0x56d46; qInitResources_springframev (0x2e204) and
# qCleanupResources_springframev (0x2e220) form names and data as `addw r2/r3, r1(=tree), #imm`
SPRINGFRAME_TREE = 0x56D46
SPRINGFRAME_ADDS = ((0x2E20C, 0x2E210), (0x2E228, 0x2E22C))   # (names add, data add) per function
HOME_ICON_DIR = ":/images/"
HOME_TEST_ICONS = ("home_btn_setup_n.png", "home_btn_setup_d.png")   # the Settings tile (v1.3.0 test)
# every white glyph tile; Android Auto / CarPlay keep their brand colours, DAB is a coloured picture
HOME_ICONS = tuple(f"home_btn_{t}_{s}.png" for t in ("airplay", "autolink", "auxin", "bt", "btphone", "camera",
                                                    "menu", "radio", "sd", "setup", "usb") for s in ("n", "d"))
# the home clock: white digits, colon and AM/PM (alpha only), tinted solid
HOME_CLOCK = tuple(f"time/home_time_{n}.png" for n in [f"num_{d}" for d in range(10)] + ["colon", "am", "pm"])

BLUE_HUE = (165 / 360, 265 / 360)   # cyan .. blue-violet
MIN_SAT = 0.15
DARK, BRIGHT = 0.62, 0.88            # V ramp: <=DARK -> neutral graphite, >=BRIGHT -> accent

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_END = b"IEND\xaeB`\x82"


class ReskinError(ValueError):
    """Raised when a reskin input is not the expected stock build or a patch site does not match."""


# ------------------------------------------------------------------ rcc entries
def rcc_png_entries(data: bytes) -> list[tuple[int, int, int, int]]:
    """(offset, length, width, height) of each embedded PNG with a valid rcc length prefix."""
    out = []
    for m in re.finditer(re.escape(PNG_SIG), data):
        s = m.start()
        if s < 4:
            continue
        n = int.from_bytes(data[s - 4 : s], "big")
        e = data.find(PNG_END, s)
        if e < 0 or e + 8 - s != n:
            continue
        w, h = struct.unpack(">II", data[s + 16 : s + 24])
        out.append((s, n, w, h))
    return out


# ------------------------------------------------------------------ PNG codec
def _chunks(png: bytes):
    i = 8
    while i + 8 <= len(png):
        ln, typ = struct.unpack(">I4s", png[i : i + 8])
        yield typ, png[i + 8 : i + 8 + ln]
        i += 12 + ln


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def png_decode(png: bytes) -> Optional[tuple[int, int, int, list[bytearray]]]:
    """Decode an 8-bit non-interlaced RGB/RGBA PNG to (w, h, channels, rows). None if unsupported."""
    if png[:8] != PNG_SIG:
        return None
    ihdr = None
    idat = bytearray()
    for typ, body in _chunks(png):
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif typ == b"IDAT":
            idat += body
    if ihdr is None:
        return None
    w, h, depth, ctype, _comp, _filt, interlace = ihdr
    if depth != 8 or ctype not in (2, 6) or interlace != 0:
        return None
    ch = 4 if ctype == 6 else 3
    stride = w * ch
    raw = zlib.decompress(bytes(idat))
    rows: list[bytearray] = []
    prev = bytearray(stride)
    i = 0
    for _ in range(h):
        ft = raw[i]
        cur = bytearray(raw[i + 1 : i + 1 + stride])
        i += 1 + stride
        if ft == 1:
            for x in range(ch, stride):
                cur[x] = (cur[x] + cur[x - ch]) & 0xFF
        elif ft == 2:
            for x in range(stride):
                cur[x] = (cur[x] + prev[x]) & 0xFF
        elif ft == 3:
            for x in range(stride):
                left = cur[x - ch] if x >= ch else 0
                cur[x] = (cur[x] + ((left + prev[x]) >> 1)) & 0xFF
        elif ft == 4:
            for x in range(stride):
                left = cur[x - ch] if x >= ch else 0
                ul = prev[x - ch] if x >= ch else 0
                cur[x] = (cur[x] + _paeth(left, prev[x], ul)) & 0xFF
        elif ft != 0:
            return None
        rows.append(cur)
        prev = cur
    return w, h, ch, rows


def png_well_formed(png: bytes) -> bool:
    """Signature, chunk CRCs, IHDR and an IDAT stream of exactly the right size."""
    if png[:8] != PNG_SIG:
        return False
    i, ihdr, idat, end = 8, None, bytearray(), False
    while i + 12 <= len(png):
        ln, typ = struct.unpack(">I4s", png[i : i + 8])
        body = png[i + 8 : i + 8 + ln]
        if struct.unpack(">I", png[i + 8 + ln : i + 12 + ln])[0] != zlib.crc32(typ + body) & 0xFFFFFFFF:
            return False
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif typ == b"IDAT":
            idat += body
        elif typ == b"IEND":
            end = True
            break
        i += 12 + ln
    if not end or ihdr is None or ihdr[2] != 8 or ihdr[6] != 0:
        return False
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ihdr[3])
    if bpp is None:
        return False
    try:
        return len(zlib.decompress(bytes(idat))) == ihdr[1] * (1 + ihdr[0] * bpp)
    except zlib.error:
        return False


def _filter_row(ft: int, cur: bytes, prev: bytes, bpp: int) -> bytes:
    n = len(cur)
    if ft == 0:
        return cur
    out = bytearray(n)
    for x in range(n):
        left = cur[x - bpp] if x >= bpp else 0
        up = prev[x]
        if ft == 1:
            p = left
        elif ft == 2:
            p = up
        elif ft == 3:
            p = (left + up) >> 1
        else:
            p = _paeth(left, up, prev[x - bpp] if x >= bpp else 0)
        out[x] = (cur[x] - p) & 0xFF
    return bytes(out)


def _png_chunk(typ: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + typ + body + struct.pack(">I", zlib.crc32(typ + body) & 0xFFFFFFFF)


def _encode(w: int, h: int, ctype: int, rows: list[bytes], bpp: int, extra: bytes = b"") -> bytes:
    """Smallest of: each fixed filter, and per-row min-sum adaptive; zlib level 9."""
    stride = len(rows[0]) if rows else 0
    zero = bytes(stride)
    per_filter = []
    for ft in range(5):
        prev = zero
        fr = []
        for r in rows:
            fr.append(_filter_row(ft, r, prev, bpp))
            prev = r
        per_filter.append(fr)
    candidates = [b"".join(bytes([ft]) + per_filter[ft][y] for y in range(h)) for ft in range(5)]
    adaptive = bytearray()
    for y in range(h):
        best = min(range(5), key=lambda ft: sum(v if v < 128 else 256 - v for v in per_filter[ft][y]))
        adaptive += bytes([best]) + per_filter[best][y]
    candidates.append(bytes(adaptive))
    best_idat = None
    for raw in candidates:
        for strategy in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED):
            co = zlib.compressobj(9, zlib.DEFLATED, 15, 9, strategy)
            z = co.compress(raw) + co.flush()
            if best_idat is None or len(z) < len(best_idat):
                best_idat = z
    ihdr = struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0)
    return PNG_SIG + _png_chunk(b"IHDR", ihdr) + extra + _png_chunk(b"IDAT", best_idat or b"") + _png_chunk(b"IEND", b"")


def _encode_palette(w: int, h: int, pixels: list[tuple[int, int, int, int]], palette: list[tuple[int, int, int, int]]) -> bytes:
    index = {c: i for i, c in enumerate(palette)}
    rows = [bytes(index[pixels[y * w + x]] for x in range(w)) for y in range(h)]
    plte = b"".join(bytes(c[:3]) for c in palette)
    alphas = bytes(c[3] for c in palette).rstrip(b"\xff")
    extra = _png_chunk(b"PLTE", plte) + (_png_chunk(b"tRNS", alphas) if alphas else b"")
    return _encode(w, h, 3, rows, 1, extra)


def _quantize(pixels: list[tuple[int, int, int, int]], colors: int) -> tuple[list, list]:
    """Popularity quantiser on a 4-bit-per-channel RGBA grid; returns (mapped pixels, palette)."""
    buckets: dict[tuple[int, int, int, int], list[int]] = {}
    for p in pixels:
        k = (p[0] >> 4, p[1] >> 4, p[2] >> 4, p[3] >> 4)
        acc = buckets.setdefault(k, [0, 0, 0, 0, 0])
        acc[0] += p[0]; acc[1] += p[1]; acc[2] += p[2]; acc[3] += p[3]; acc[4] += 1
    top = sorted(buckets.items(), key=lambda kv: (-kv[1][4], kv[0]))[:colors]
    palette = [tuple(round(a[i] / a[4]) for i in range(4)) for _, a in top]
    cache: dict[tuple[int, int, int, int], tuple[int, int, int, int]] = {}

    def nearest(p):
        c = cache.get(p)
        if c is None:
            c = min(palette, key=lambda q: (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2 + (q[2] - p[2]) ** 2 + 2 * (q[3] - p[3]) ** 2)
            cache[p] = c
        return c

    return [nearest(p) for p in pixels], sorted(set(palette))


# ------------------------------------------------------------------ recolour
def _smooth(a: float, b: float, x: float) -> float:
    t = min(1.0, max(0.0, (x - a) / (b - a)))
    return t * t * (3 - 2 * t)


def recolor_pixel(r: int, g: int, b: int, acc_h: float, acc_s: float = 1.0) -> Optional[tuple[int, int, int]]:
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    if s < MIN_SAT or not (BLUE_HUE[0] <= h <= BLUE_HUE[1]):
        return None
    k = _smooth(MIN_SAT, MIN_SAT + 0.12, s)
    w = _smooth(DARK, BRIGHT, v)
    # a pale accent gives pale pixels, and darker ones so white glyphs on them stay readable (white: mid grey);
    # a fully saturated accent (amber) keeps saturation and brightness as they are
    ar, ag, ab = colorsys.hsv_to_rgb(acc_h, s * acc_s, v * (0.55 + 0.45 * acc_s))
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    nr = w * ar * 255 + (1 - w) * lum
    ng = w * ag * 255 + (1 - w) * lum
    nb = w * ab * 255 + (1 - w) * lum
    out = (round(k * nr + (1 - k) * r), round(k * ng + (1 - k) * g), round(k * nb + (1 - k) * b))
    return out if out != (r, g, b) else None


def normalize_accent(accent: str) -> str:
    """'#FFA000' / 'ffa000' / a THEME_COLOURS name -> 'ffa000'; ReskinError if not RRGGBB or too dark."""
    a = THEME_COLOURS.get(accent.strip().title(), accent.strip().lstrip("#").lower())
    if not re.fullmatch(r"[0-9a-f]{6}", a):
        raise ReskinError(f"Theme colour must be RRGGBB hex (e.g. ffa000) or one of {', '.join(THEME_COLOURS)}, got {accent!r}")
    if accent_hsv(a)[2] < MIN_ACCENT_V:
        raise ReskinError(f"Theme colour #{a} is too dark to read on the dark screens; pick a brighter one")
    return a


def accent_hsv(accent: str) -> tuple[float, float, float]:
    if not re.fullmatch(r"[0-9a-fA-F]{6}", accent):
        raise ReskinError(f"Accent must be RRGGBB hex, got {accent!r}")
    return colorsys.rgb_to_hsv(*(int(accent[i : i + 2], 16) / 255 for i in (0, 2, 4)))


def recolor_png(png: bytes, limit: int, acc_h: float, acc_s: float = 1.0) -> tuple[Optional[bytes], int, str]:
    """Return (new PNG or None, pixels changed, how). `how` is unchanged/unsupported/lossless/palette*/too-big."""
    dec = png_decode(png)
    if dec is None:
        return None, 0, "unsupported"
    w, h, ch, rows = dec
    changed = 0
    for row in rows:
        for x in range(0, len(row), ch):
            if ch == 4 and row[x + 3] == 0:
                continue
            n = recolor_pixel(row[x], row[x + 1], row[x + 2], acc_h, acc_s)
            if n:
                row[x], row[x + 1], row[x + 2] = n
                changed += 1
    if not changed:
        return None, 0, "unchanged"
    new = _encode(w, h, 6 if ch == 4 else 2, [bytes(r) for r in rows], ch)
    if len(new) <= limit:
        return new, changed, "lossless"
    pixels = [
        tuple(r[x : x + 4]) if ch == 4 else (r[x], r[x + 1], r[x + 2], 255)
        for r in rows
        for x in range(0, len(r), ch)
    ]
    uniq = sorted(set(pixels))
    if len(uniq) <= 256:
        new = _encode_palette(w, h, pixels, uniq)
        if len(new) <= limit:
            return new, changed, "palette-exact"
    for colors in (256, 128, 64, 32):
        mapped, pal = _quantize(pixels, colors)
        new = _encode_palette(w, h, mapped, pal)
        if len(new) <= limit:
            return new, changed, f"palette{colors}"
    return None, changed, "too-big"


def recolor_library(data: bytes, accent: str = DEFAULT_ACCENT, skip: tuple[int, ...] = ()) -> tuple[bytes, list[dict]]:
    """Recolour every embedded PNG in place. Returns (new bytes, per-image report)."""
    acc_h, acc_s, _v = accent_hsv(accent)
    d = bytearray(data)
    report = []
    before = rcc_png_entries(data)
    for s, n, w, h in before:
        rec = {"offset": s, "size": n, "dims": f"{w}x{h}"}
        if s in skip:
            rec["result"] = "skipped"
        else:
            new, changed, how = recolor_png(bytes(data[s : s + n]), n, acc_h, acc_s)
            rec.update(result=how, pixels_changed=changed)
            if new is not None:
                d[s - 4 : s] = len(new).to_bytes(4, "big")
                d[s : s + len(new)] = new
                rec["new_size"] = len(new)
        report.append(rec)
    after = rcc_png_entries(bytes(d))
    if [e[0] for e in after] != [e[0] for e in before] or len(d) != len(data):
        raise ReskinError("rcc entry table changed after rewrite")
    for (s, n, _w, _h), rec in zip(after, report):
        if "new_size" in rec and not png_well_formed(bytes(d[s : s + n])):
            raise ReskinError(f"re-encoded PNG at {s:#x} is malformed")
    return bytes(d), report


def patch_movs_rgb(data: bytes, off: int, rgb: str, expect_old: Optional[str] = None) -> bytes:
    """Rewrite `movs r1,#R; movs r2,#G; movs r3,#B` (Thumb, 6 bytes) at file offset `off`."""
    if not re.fullmatch(r"[0-9a-fA-F]{6}", rgb):
        raise ReskinError(f"Colour must be RRGGBB hex, got {rgb!r}")
    d = bytearray(data)
    for i, reg in enumerate((0x21, 0x22, 0x23)):
        if d[off + 2 * i + 1] != reg:
            raise ReskinError(f"{off + 2 * i:#x}: expected movs r{i + 1},#imm, found opcode byte {d[off + 2 * i + 1]:#04x}")
    old = bytes(d[off : off + 6 : 2]).hex()
    if expect_old is not None and old != expect_old.lower():
        raise ReskinError(f"{off:#x}: expected colour #{expect_old}, found #{old}")
    for i in range(3):
        d[off + 2 * i] = int(rgb[2 * i : 2 * i + 2], 16)
    return bytes(d)


# ------------------------------------------------------------------ home icon shadows
def tint_glyph(png: bytes, accent: str = DEFAULT_ACCENT, compact: bool = False) -> bytes:
    """Home icons are white with alpha: a ~15 % disc and a strong glyph. Tint by alpha, so the
    glyph becomes the accent and the disc stays as it is. compact: indexed PNG (same pixels) when smaller."""
    dec = png_decode(png)
    if dec is None or dec[2] != 4:
        raise ReskinError("home icon is not an 8-bit RGBA PNG")
    w, h, ch, rows = dec
    acc = [int(accent[i : i + 2], 16) for i in (0, 2, 4)]
    alphas = [r[x + 3] for r in rows for x in range(0, len(r), 4) if r[x + 3]]
    disc = max(set(alphas), key=alphas.count)     # the commonest alpha is the disc
    top = max(alphas)
    if top <= disc:
        raise ReskinError("home icon has no glyph above its disc")
    for r in rows:
        for x in range(0, len(r), 4):
            t = _smooth(disc, top, r[x + 3])
            if t:
                for c in range(3):
                    r[x + c] = round(r[x + c] * (1 - t) + acc[c] * t)
    rgba = _encode(w, h, 6, [bytes(r) for r in rows], 4)
    if compact:
        px = [tuple(r[x : x + 4]) for r in rows for x in range(0, len(r), 4)]
        pal = sorted(set(px))
        if len(pal) <= 256:
            p = _encode_palette(w, h, px, pal)
            if len(p) < len(rgba):
                return p
    return rgba


def tint_solid(png: bytes, accent: str = DEFAULT_ACCENT) -> bytes:
    """White-on-transparent artwork (the clock digits): every visible pixel becomes the accent,
    alpha is kept. Palette-encoded when that is smaller (few alpha steps)."""
    dec = png_decode(png)
    if dec is None or dec[2] != 4:
        raise ReskinError("clock image is not an 8-bit RGBA PNG")
    w, h, _ch, rows = dec
    for r in rows:
        for x in range(0, len(r), 4):
            if r[x + 3] and min(r[x : x + 3]) < 0xF0:
                raise ReskinError("clock image is not white")
    acc = tuple(int(accent[i : i + 2], 16) for i in (0, 2, 4))
    px = [acc + (r[x + 3],) if r[x + 3] else (0, 0, 0, 0) for r in rows for x in range(0, len(r), 4)]
    rgba = _encode(w, h, 6, [bytes(c for p in px[y * w : (y + 1) * w] for c in p) for y in range(h)], 4)
    pal = sorted(set(px))
    if len(pal) <= 256:
        p = _encode_palette(w, h, px, pal)
        if len(p) < len(rgba):
            return p
    return rgba


def _same_pixels(a: bytes, b: bytes) -> bool:
    da, db = png_decode(a), png_decode(b)
    return da is not None and db is not None and da[:3] == db[:3] and da[3] == db[3]


# libcomviews' three rcc roots: (name, tree file offset, ((init names add, init data add),
# (cleanup names add, cleanup data add))). Each root's tables (tree, names, data) are one
# contiguous block that only its own init/cleanup functions address (FINDINGS 19.2/19.3).
COMVIEWS_ROOTS = (
    ("springframe", SPRINGFRAME_TREE, SPRINGFRAME_ADDS),
    ("dialogimages", 0x330B8, ((0x2E184, 0x2E188), (0x2E1A0, 0x2E1A4))),
    ("tipswidget", 0x517B5, ((0x2E1C8, 0x2E1CC), (0x2E1E4, 0x2E1E8))),
)
# PNG chunks a lossless re-encode may drop or rebuild; anything else (acTL = APNG, PLTE, ...) keeps its bytes
_REENCODE_CHUNKS = {b"IHDR", b"IDAT", b"IEND", b"pHYs", b"tEXt", b"iTXt", b"zTXt", b"tIME", b"sRGB", b"gAMA",
                    b"cHRM", b"iCCP"}


def _root_tables(lib: bytes, adds) -> tuple[int, int]:
    """(names rel, data rel) from a root's init/cleanup add instructions; both must agree."""
    seen = set()
    for names_at, data_at in adds:
        n = rcc.decode_add_imm(lib[names_at : names_at + 4])
        d = rcc.decode_add_imm(lib[data_at : data_at + 4])
        if n[:2] != (2, 1) or d[:2] != (3, 1):
            raise ReskinError(f"unexpected registers at {names_at:#x}")
        seen.add((n[2], d[2]))
    if len(seen) != 1:
        raise ReskinError("resource init and cleanup disagree on the table addresses")
    return seen.pop()


def _springframe_tables(lib: bytes) -> tuple[int, int]:
    return _root_tables(lib, SPRINGFRAME_ADDS)


def _parse_root(lib: bytes, tree: int, adds) -> rcc.RccRoot:
    n_rel, d_rel = _root_tables(lib, adds)
    return rcc.parse(lib, tree, tree + n_rel, tree + d_rel)


def _lossless_candidates(stock_files: dict) -> list:
    """[(saving, path, file, new bytes)] for plain PNGs that re-encode smaller, largest saving first."""
    out = []
    for path, f in stock_files.items():
        if f.flags != 0 or f.data[:8] != PNG_SIG or any(t not in _REENCODE_CHUNKS for t, _ in _chunks(f.data)):
            continue
        dec = png_decode(f.data)
        if dec is None:
            continue
        w, h, ch, rows = dec
        new = _encode(w, h, 6 if ch == 4 else 2, [bytes(r) for r in rows], ch)
        if len(new) < len(f.data):
            out.append((len(f.data) - len(new), path, f, new))
    out.sort(key=lambda c: (-c[0], c[1]))
    return out


def _layout(top: rcc.RccDir) -> tuple[bytes, int, int]:
    tree, names, data = rcc.serialise(top)
    n_rel = rcc.next_encodable(len(tree))
    d_rel = rcc.next_encodable(n_rel + len(names))
    block = tree + bytes(n_rel - len(tree)) + names + bytes(d_rel - n_rel - len(names)) + data
    return block, n_rel, d_rel


def _fits_fully_reencoded(root: rcc.RccRoot, cands: list, add: dict) -> bool:
    """Would the root hold `add` (path -> bytes) if every candidate were re-encoded?"""
    top = copy.deepcopy(root.top)
    files = rcc.files(top)
    for _s, path, _f, new in cands:
        files[path].data = new
    for path, data in add.items():
        rcc.put(top, path, rcc.RccFile(data))
    return len(_layout(top)[0]) <= root.region_end - root.tree_off


def shadow_home_icons(comviews: bytes, homelauncher: bytes, icons: tuple[str, ...] = HOME_TEST_ICONS,
                      accent: str = DEFAULT_ACCENT) -> tuple[bytes, dict]:
    """Add accent-tinted copies of the given home icons to libcomviews' resource roots, in place.

    Icons go to springframe first, then dialogimages, then tipswidget (Qt looks a path up in every
    registered root, so any root of a library that registers before the home plugin will do).
    Room in a root comes from re-encoding its own plain PNGs losslessly (largest saving first, only
    as many as needed, each checked pixel-identical). Returns (new library, report)."""
    home = rcc.files(rcc.parse(homelauncher, *HOME_TABLES).top)
    roots = [(name, tree, adds, _parse_root(comviews, tree, adds)) for name, tree, adds in COMVIEWS_ROOTS]
    spans = sorted((r.tree_off, r.region_end) for *_x, r in roots)
    if any(a_end > b_start for (_a, a_end), (b_start, _b) in zip(spans, spans[1:])):
        raise ReskinError("libcomviews resource regions overlap")
    existing = set().union(*(rcc.files(r.top) for *_x, r in roots))
    for icon in icons:
        path = HOME_ICON_DIR + icon
        if path not in home:
            raise ReskinError(f"{path} is not in libhomelauncher")
        if path in existing:
            raise ReskinError(f"{path} already exists in libcomviews")
    cands = {name: _lossless_candidates(rcc.files(r.top)) for name, _t, _a, r in roots}

    def tint_all(compact: bool) -> dict:
        return {HOME_ICON_DIR + icon: tint_solid(home[HOME_ICON_DIR + icon].data, accent) if icon.startswith("time/")
                else tint_glyph(home[HOME_ICON_DIR + icon].data, accent, compact) for icon in icons}

    def assign(tinted: dict) -> Optional[dict]:
        """Icons to roots in order, each to the first root that can still take it; None if one fits nowhere."""
        assigned: dict[str, dict] = {name: {} for name, *_x in roots}
        for path, data in tinted.items():
            for name, _t, _a, r in roots:
                if _fits_fully_reencoded(r, cands[name], {**assigned[name], path: data}):
                    assigned[name][path] = data
                    break
            else:
                return None
        return assigned

    # RGBA glyphs first (the amber build tested on the unit); some colours compress worse and only fit
    # as indexed PNGs (same pixels, as the clock digits and libsetupviews already use)
    compact = False
    tinted = tint_all(compact)
    assigned = assign(tinted)
    if assigned is None:
        compact = True
        tinted = tint_all(compact)
        assigned = assign(tinted)
    if assigned is None:
        raise ReskinError("no room left in libcomviews for the tinted home icons with this colour")

    out = bytearray(comviews)
    report = {"icons": list(icons), "reencoded": 0, "indexed_icons": compact, "roots": {}}
    for name, tree_off, adds, root in roots:
        if not assigned[name]:
            continue
        stock_files = rcc.files(root.top)
        for path, data in assigned[name].items():
            rcc.put(root.top, path, rcc.RccFile(data))
        room = root.region_end - root.tree_off
        pending = list(cands[name])
        reencoded = 0
        while True:
            block, n_rel, d_rel = _layout(root.top)
            if len(block) <= room:
                break
            _saving, path, f, new = pending.pop(0)
            if not _same_pixels(f.data, new):
                raise ReskinError(f"lossless re-encode of {path} changed pixels")
            f.data = new
            reencoded += 1
        out[tree_off : root.region_end] = block + bytes(room - len(block))
        for names_at, data_at in adds:
            out[names_at : names_at + 4] = rcc.encode_add_imm(2, 1, n_rel)
            out[data_at : data_at + 4] = rcc.encode_add_imm(3, 1, d_rel)
        report["reencoded"] += reencoded
        report["roots"][name] = {"icons": len(assigned[name]), "reencoded": reencoded,
                                 "free_bytes": room - len(block), "names_rel": n_rel, "data_rel": d_rel}
    if len(out) != len(comviews):
        raise ReskinError("library size changed")

    # verify: every stock file of every root is still there with the same pixels (or bytes), plus the icons
    result = bytes(out)
    found: dict = {}
    for name, tree_off, adds, _r in roots:
        before = rcc.files(_parse_root(comviews, tree_off, adds).top)
        after = rcc.files(_parse_root(result, tree_off, adds).top)
        for path, f in before.items():
            g = after.get(path)
            if g is None or (g.data != f.data and not _same_pixels(f.data, g.data)):
                raise ReskinError(f"{path} changed after rebuild")
        found.update(after)
    for path in tinted:
        if path not in found or not png_well_formed(found[path].data):
            raise ReskinError(f"{path}: missing or malformed after rebuild")
    return result, report


# ------------------------------------------------------------------ build
def stock_needed(settings: bool, highlight: bool, home: bool, clock: bool = False, shuffle: bool = False,
                 eq_user: bool = False, dps_off: bool = False, filter_off: bool = False) -> list[str]:
    """Stock libraries (sonames / file names) the selected stages read."""
    return ([SETUPVIEWS] if settings else []) + ([COMWIDGETS] if highlight else []) + (
        [COMVIEWS, HOMELAUNCHER] if home or clock else []) + ([APIS] if shuffle or dps_off or filter_off else []) + (
        [COMEQVIEWS, COMDSPVIEWS] if eq_user else [])


@dataclass
class ReskinPayload:
    files: dict[str, bytes] = field(default_factory=dict)       # soname -> bytes
    md5s: dict[str, str] = field(default_factory=dict)
    summary: dict[str, dict[str, int]] = field(default_factory=dict)
    build_txt: str = ""


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def build_reskin(
    stock: dict[str, bytes],
    settings: bool = True,
    highlight: bool = False,
    accent: str = DEFAULT_ACCENT,
    home: bool = False,
    clock: bool = False,
    random_shuffle: bool = False,
    eq_user: bool = False,
    dps_off: bool = False,
    filter_off: bool = False,
) -> ReskinPayload:
    """Build the selected stages from verified X3_20250718 stock libraries (keyed by soname;
    the home stage also needs HOMELAUNCHER, read only). The code fixes travel the same way (nvm
    overrides installed by reskin.sh): random_shuffle, dps_off and filter_off in libapis, eq_user in
    libcomeqviews + libcomdspviews."""
    accent = normalize_accent(accent)
    shadows = (HOME_ICONS if home else ()) + (HOME_CLOCK if clock else ())
    apis_fix = random_shuffle or dps_off or filter_off
    if not settings and not highlight and not shadows and not apis_fix and not eq_user:
        raise ReskinError("No reskin stage selected.")
    out = ReskinPayload()
    want = ([SETUPVIEWS] if settings else []) + ([COMWIDGETS] if highlight else []) + ([COMVIEWS] if shadows else []) + (
        [APIS] if apis_fix else []) + ([COMEQVIEWS, COMDSPVIEWS] if eq_user else [])
    lines = [f"accent  #{accent}"]
    for name in want + ([HOMELAUNCHER] if shadows else []):
        data = stock.get(name)
        if data is None:
            raise ReskinError(f"Stock {name} is required for the selected reskin stage.")
        got = _md5(data)
        if got != STOCK_MD5[name]:
            raise ReskinError(f"Refusing to reskin: stock {name} md5 is {got}, expected {STOCK_MD5[name]} (X3_20250718).")
    for name in want:
        data = stock[name]
        if name == SETUPVIEWS:
            new, report = recolor_library(data, accent, SETUPVIEWS_SKIP)
            counts: dict[str, int] = {}
            for r in report:
                counts[r["result"]] = counts.get(r["result"], 0) + 1
            out.summary[name] = counts
        elif name == APIS:
            try:
                new = apis.build_libapis(data, shuffle_fix=random_shuffle, dps_off=dps_off, filter_off=filter_off)
            except (shuffle.ShuffleError, apis.ApisError) as e:
                raise ReskinError(str(e)) from e
            out.summary[name] = {"shuffle-whole-list": int(random_shuffle), "dps-off": int(dps_off),
                                 "filter-off-through": int(filter_off)}
        elif name in (COMEQVIEWS, COMDSPVIEWS):
            try:
                new = _eq.build(name, data)
            except _eq.EqUserError as e:
                raise ReskinError(str(e)) from e
            out.summary[name] = {"eq-user-curve": 1}
        elif name == COMWIDGETS:
            new = patch_movs_rgb(data, HIGHLIGHT_OFF, accent, HIGHLIGHT_OLD)
            out.summary[name] = {"colour-constants": 1}
        else:
            new, rep = shadow_home_icons(data, stock[HOMELAUNCHER], shadows, accent)
            out.summary[name] = {"home-icons": len(HOME_ICONS) if home else 0, "clock": len(HOME_CLOCK) if clock else 0,
                                 "reencoded-lossless": rep["reencoded"]}
            if rep["indexed_icons"]:
                out.summary[name]["indexed-icons"] = 1
        out.files[name] = new
        out.md5s[name] = _md5(new)
        lines.append(f"{name}: stock {STOCK_MD5[name]} -> {out.md5s[name]} {out.summary[name]}")
    out.build_txt = "\n".join(lines) + "\n"
    return out
