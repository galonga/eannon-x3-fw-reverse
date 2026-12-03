"""Charcoal wallpapers for the X3 wallpaper picker (FINDINGS 19.5, docs/discoveries/ui-resources.md).

The picker shows five slots whose images `libinfomodule` names by path (`:/wallpaper/wallpaper/wallpaper_N.jpg`,
37-character strings in .rodata). The patch rewrites chosen slots' strings to files in /media/flash/nvm/wallpaper/,
which x3patch installs next to the library. This module makes those files: two generated designs (pure Python,
1024x600 PNG) or the owner's own 1024x600 JPEG/PNG, checked but never re-encoded.
"""
from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass
from typing import Optional

from .reskin_engine import DEFAULT_ACCENT, PNG_SIG, THEME_COLOURS, ReskinError, _chunks, _png_chunk, normalize_accent

WIDTH, HEIGHT = 1024, 600
NVM_DIR = "/media/flash/nvm/wallpaper"
STOCK_PATH = ":/wallpaper/wallpaper/wallpaper_{n}.jpg"   # slot n = 1..5, 37 characters
MAX_FILE = 3 * 1024 * 1024
CHARCOAL = (0x1E, 0x1E, 0x20)
_BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


class WallpaperError(ValueError):
    pass


@dataclass(frozen=True)
class Wallpaper:
    slot: int          # picker position 1..5
    label: str         # shown in BUILD.txt / summaries
    data: bytes        # PNG or JPEG file bytes
    ext: str           # "png" or "jpg"

    @property
    def file_name(self) -> str:
        return f"wp{self.slot}.{self.ext}"

    @property
    def unit_path(self) -> str:
        return f"{NVM_DIR}/{self.file_name}"


def _render(shade) -> bytes:
    """1024x600 RGB PNG; shade(x, y) -> (r, g, b) floats; 4x4 ordered dither against banding."""
    rows = []
    for y in range(HEIGHT):
        row = bytearray(WIDTH * 3)
        by = _BAYER[y & 3]
        for x in range(WIDTH):
            d = (by[x & 3] + 0.5) / 16
            r, g, b = shade(x, y)
            i = 3 * x
            row[i] = min(255, max(0, int(r + d)))
            row[i + 1] = min(255, max(0, int(g + d)))
            row[i + 2] = min(255, max(0, int(b + d)))
        rows.append(bytes(row))
    # filter "none" + zlib 9: ~0.1 s; the adaptive encoder saves ~15 % but takes ~9 s in pure Python
    idat = zlib.compress(b"".join(b"\0" + r for r in rows), 9)
    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    return PNG_SIG + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _vignette(x: int, y: int) -> float:
    """0 in the middle, ~1 in the corners."""
    dx = (x - WIDTH / 2) / (WIDTH / 2)
    dy = (y - HEIGHT / 2) / (HEIGHT / 2)
    return min(1.0, (dx * dx * 0.8 + dy * dy) / 1.8)


def design_charcoal() -> bytes:
    """Flat charcoal #1e1e20 that falls off to ~#121214 in the corners."""
    def shade(x, y):
        k = 1 - 0.38 * _vignette(x, y)
        return tuple(c * k for c in CHARCOAL)
    return _render(shade)


def design_horizon(accent: str = DEFAULT_ACCENT) -> bytes:
    """The charcoal vignette with a faint glow of the theme colour rising from the bottom edge."""
    glow = tuple(int(accent[i : i + 2], 16) for i in (0, 2, 4))

    def shade(x, y):
        k = 1 - 0.38 * _vignette(x, y)
        dx = (x - WIDTH / 2) / 620
        dy = (HEIGHT + 40 - y) / 230
        g = 0.20 * math.exp(-(dx * dx + dy * dy))
        return tuple(c * k * (1 - g) + a * g for c, a in zip(CHARCOAL, glow))
    return _render(shade)


DESIGNS = {
    "Charcoal": lambda accent: design_charcoal(),
    "Horizon": design_horizon,
}
# picker slots the patch replaces by default: 3 (pastel gradient) and 4 (colour bokeh) clash with the theme;
# 1 (blue feather), 2 (car outline) and 5 (dark wave) are already dark and stay stock.
DEFAULT_SLOTS = {3: "Charcoal", 4: "Horizon"}


def design_label(design: str, accent: str = DEFAULT_ACCENT) -> str:
    """'Charcoal', 'Amber horizon', 'Teal horizon', '#123abc horizon'."""
    if design != "Horizon":
        return design
    name = next((n for n, c in THEME_COLOURS.items() if c == accent), f"#{accent}")
    return f"{name} horizon"


def image_size(data: bytes) -> tuple[str, int, int]:
    """("png"|"jpg", width, height) of a PNG or baseline/progressive JPEG; WallpaperError otherwise."""
    if data[:8] == PNG_SIG:
        for typ, body in _chunks(data):
            if typ == b"IHDR" and len(body) == 13:
                w, h = struct.unpack(">II", body[:8])
                return "png", w, h
        raise WallpaperError("PNG without a header")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                raise WallpaperError("corrupt JPEG (marker expected)")
            m = data[i + 1]
            if m == 0xFF:
                i += 1
                continue
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            ln, = struct.unpack(">H", data[i + 2 : i + 4])
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                if m not in (0xC0, 0xC1, 0xC2):
                    raise WallpaperError("JPEG uses an unusual coding (lossless/arithmetic); save it as a normal JPEG")
                return "jpg", w, h
            if m == 0xDA:
                break
            i += 2 + ln
        raise WallpaperError("JPEG without a frame header")
    raise WallpaperError("not a JPEG or PNG file")


def own_picture(slot: int, data: bytes, label: str = "Own picture") -> Wallpaper:
    """The owner's image as-is, if it is a 1024x600 JPEG/PNG of sane size."""
    if len(data) > MAX_FILE:
        raise WallpaperError(f"picture is {len(data) // 1024} KB; keep it under {MAX_FILE // 1024} KB")
    ext, w, h = image_size(data)
    if (w, h) != (WIDTH, HEIGHT):
        raise WallpaperError(f"picture is {w}x{h}; the screen is {WIDTH}x{HEIGHT}, so export it at exactly that size")
    return Wallpaper(slot, label, data, ext)


def designed(slot: int, design: str, accent: str = DEFAULT_ACCENT) -> Wallpaper:
    if design not in DESIGNS:
        raise WallpaperError(f"unknown design {design!r}")
    try:
        accent = normalize_accent(accent)
    except ReskinError as e:
        raise WallpaperError(str(e)) from e
    return Wallpaper(slot, design_label(design, accent), DESIGNS[design](accent), "png")


def default_set(own: Optional[bytes] = None, accent: str = DEFAULT_ACCENT) -> tuple[Wallpaper, ...]:
    """Slot 3 Charcoal, slot 4 a horizon glow in the theme colour, or the owner's picture in slot 4 when given."""
    walls = [designed(3, DEFAULT_SLOTS[3], accent)]
    walls.append(own_picture(4, own) if own is not None else designed(4, DEFAULT_SLOTS[4], accent))
    return tuple(walls)


def validate(walls: tuple[Wallpaper, ...]) -> None:
    slots = [w.slot for w in walls]
    if len(set(slots)) != len(slots):
        raise WallpaperError("two wallpapers for the same slot")
    for w in walls:
        if not 1 <= w.slot <= 5:
            raise WallpaperError(f"slot {w.slot} is not 1..5")
        if w.ext not in ("png", "jpg"):
            raise WallpaperError(f"slot {w.slot}: unsupported type {w.ext}")
        if len(w.unit_path) > len(STOCK_PATH.format(n=w.slot)):
            raise WallpaperError("unit path longer than the stock string")
        ext, ww, hh = image_size(w.data)
        if ext != w.ext or (ww, hh) != (WIDTH, HEIGHT):
            raise WallpaperError(f"slot {w.slot}: not a {WIDTH}x{HEIGHT} {w.ext}")
