"""Tests for the colour reskin (amber by default): pure-Python PNG engine, USB stick writer/inspector, reskin.sh."""
from __future__ import annotations

import hashlib
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from tools.patcher.core import rcc
from tools.patcher.core import reskin_engine as E
from tools.patcher.core.patch_engine import PatchError, PatchSelection
from tools.patcher.core.resources import reskin_script
from tools.patcher.core.squashfs import load_spapp_files
from tools.patcher.core.stick_inspector import inspect_usb_stick
from tools.patcher.core.usb_writer import (
    UsbWriteError,
    prepare_install_stick,
    prepare_read_from_car_stick,
    prepare_uninstall_stick,
)

_REPO = Path(__file__).resolve().parents[3]
_ISP = next((p for p in (_REPO / "fw" / "soc" / "ISPBOOOT.BIN", _REPO / "fw" / "X3_20250718.zip") if p.is_file()), None)


def _png(w: int, h: int, pixels: list[tuple[int, int, int, int]]) -> bytes:
    raw = b"".join(b"\0" + bytes(c for p in pixels[y * w : (y + 1) * w] for c in p) for y in range(h))

    def chunk(t: bytes, b: bytes) -> bytes:
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)

    # deliberately weak compression so the recoloured image always fits the slot
    return (
        E.PNG_SIG
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 0))
        + chunk(b"IEND", b"")
    )


def _fake_lib(pngs: list[bytes], tail: int = 64) -> tuple[bytes, list[int]]:
    d = bytearray(b"\x7fELF" + bytes(60))
    offs = []
    for p in pngs:
        d += len(p).to_bytes(4, "big")
        offs.append(len(d))
        d += p + bytes(7)
    return bytes(d + bytes(tail)), offs


_REAL_STOCK_MD5 = dict(E.STOCK_MD5)  # before any test patches it
BLUE = (0, 153, 255, 255)
GREY = (120, 120, 120, 255)


def _fake_comwidgets() -> bytes:
    d = bytearray(E.HIGHLIGHT_OFF + 64)
    d[E.HIGHLIGHT_OFF : E.HIGHLIGHT_OFF + 6] = bytes([0x41, 0x21, 0xD4, 0x22, 0xEB, 0x23])
    return bytes(d)


class TestReskinEngine(unittest.TestCase):
    def test_png_codec_roundtrip(self) -> None:
        rnd = random.Random(1)
        px = [tuple(rnd.randrange(256) for _ in range(4)) for _ in range(13 * 7)]
        dec = E.png_decode(_png(13, 7, px))
        assert dec is not None
        w, h, ch, rows = dec
        self.assertEqual((w, h, ch), (13, 7, 4))
        self.assertEqual(b"".join(rows), bytes(c for p in px for c in p))
        enc = E._encode(w, h, 6, [bytes(r) for r in rows], 4)
        self.assertTrue(E.png_well_formed(enc))
        self.assertEqual(b"".join(E.png_decode(enc)[3]), b"".join(rows))

    def test_recolor_blue_to_amber_keeps_layout(self) -> None:
        blue = _png(8, 8, [BLUE] * 64)
        grey = _png(8, 8, [GREY] * 64)
        lib, offs = _fake_lib([blue, grey, blue])
        new, report = E.recolor_library(lib, "ffa000", skip=(offs[2],))
        self.assertEqual(len(new), len(lib))
        self.assertEqual([r["result"] for r in report], ["lossless", "unchanged", "skipped"])
        self.assertEqual([e[0] for e in E.rcc_png_entries(new)], offs)
        r, g, b = E.png_decode(new[offs[0] : offs[0] + report[0]["new_size"]])[3][0][:3]
        self.assertGreater(r, 200)
        self.assertLess(b, 40)  # amber, not blue
        self.assertEqual(new[offs[1] - 4 : offs[2] + len(blue)], lib[offs[1] - 4 : offs[2] + len(blue)])

    def test_amber_solid_keeps_alpha(self) -> None:
        px = [(255, 255, 255, a) for a in (0, 64, 255, 128)] * 4
        out = E.tint_solid(_png(4, 4, px))
        self.assertTrue(E.png_well_formed(out))
        w, h, ch, rows = E.png_decode(out)              # tiny image: RGBA is smaller than a palette
        got = [tuple(r[x : x + 4]) for r in rows for x in range(0, len(r), 4)]
        self.assertEqual(got, [(255, 160, 0, a) if a else (0, 0, 0, 0) for *_c, a in px])
        with self.assertRaises(E.ReskinError):
            E.tint_solid(_png(2, 2, [BLUE] * 4))         # only white artwork is tinted

    def test_movs_patch_and_guards(self) -> None:
        d = _fake_comwidgets()
        new = E.patch_movs_rgb(d, E.HIGHLIGHT_OFF, "ffa000", E.HIGHLIGHT_OLD)
        self.assertEqual(new[E.HIGHLIGHT_OFF : E.HIGHLIGHT_OFF + 6], bytes([0xFF, 0x21, 0xA0, 0x22, 0x00, 0x23]))
        with self.assertRaises(E.ReskinError):
            E.patch_movs_rgb(new, E.HIGHLIGHT_OFF, "ffa000", E.HIGHLIGHT_OLD)  # colour already changed
        with self.assertRaises(E.ReskinError):
            E.patch_movs_rgb(d, E.HIGHLIGHT_OFF + 1, "ffa000")  # not a movs triple

    def test_script_and_engine_agree_on_stock_md5(self) -> None:
        text = reskin_script()
        for name in E.SPAPP_PATHS:
            self.assertIn(f"{name}:$T/application/{E.SPAPP_PATHS[name]}:{_REAL_STOCK_MD5[name]}", text)
        for rel in E.SOURCE_PATHS.values():
            self.assertIn(f"$T/application/{rel}", text)

    def test_build_refuses_wrong_stock(self) -> None:
        with self.assertRaises(E.ReskinError):
            E.build_reskin({E.SETUPVIEWS: b"not the stock lib"}, settings=True)
        with self.assertRaises(E.ReskinError):
            E.build_reskin({}, settings=False, highlight=False)


class _FakeStock(unittest.TestCase):
    def setUp(self) -> None:
        self.sv, _ = _fake_lib([_png(8, 8, [BLUE] * 64), _png(4, 4, [GREY] * 16)])
        self.cw = _fake_comwidgets()
        md5s = {E.SETUPVIEWS: hashlib.md5(self.sv).hexdigest(), E.COMWIDGETS: hashlib.md5(self.cw).hexdigest()}
        p = mock.patch.dict(E.STOCK_MD5, md5s)
        p.start()
        self.addCleanup(p.stop)
        self.stock = {E.SETUPVIEWS: self.sv, E.COMWIDGETS: self.cw}


class TestReskinUsbWriter(_FakeStock):
    def test_install_stages_stale_payload_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            both = PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False,
                                  reskin_settings=True, reskin_highlight=True)
            wr = prepare_install_stick(root, both, reskin_stock=self.stock)
            pdir = root / "reskin" / "payload"
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"install\n")
            self.assertEqual((root / "x3patch" / "mode").read_bytes(), b"status\n")
            for name in (E.SETUPVIEWS, E.COMWIDGETS):
                data = (pdir / name).read_bytes()
                self.assertEqual((pdir / f"{name}.md5").read_bytes(), hashlib.md5(data).hexdigest().encode() + b"\n")
            assert wr.reskin is not None
            self.assertTrue((root / "reskin" / "reskin.sh").read_bytes().startswith(b"#!/bin/sh\n"))
            self.assertNotIn(b"\r", (root / "reskin" / "reskin.sh").read_bytes())

            # Stage 1 only: the libcomwidgets payload from the previous build must disappear
            only = PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False, reskin_settings=True)
            prepare_install_stick(root, only, reskin_stock=self.stock)
            self.assertTrue((pdir / E.SETUPVIEWS).is_file())
            self.assertFalse((pdir / E.COMWIDGETS).exists())
            self.assertFalse((pdir / f"{E.COMWIDGETS}.md5").exists())

            # A non-reskin install clears the payload and leaves reskin in status mode
            wr = prepare_install_stick(root, PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False, wifi40=True))
            self.assertIn("Colour theme / audio fixes: not changed on the unit (use Undo to remove them)", wr.summary_lines)
            self.assertFalse((pdir / E.SETUPVIEWS).exists())
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"status\n")

            prepare_uninstall_stick(root, uninstall_lib=False, undo_wifi40=False, reskin_groups=["apis", "eq"])
            self.assertEqual((root / "reskin" / "uninstall.list").read_text(),
                             "libapis.so.1\nlibcomeqviews.so.1\nlibcomdspviews.so.1\n")
            with self.assertRaises(UsbWriteError):
                prepare_uninstall_stick(root, uninstall_lib=False, undo_wifi40=False, reskin_groups=[])
            wr = prepare_uninstall_stick(root, uninstall_lib=False, undo_wifi40=False)
            self.assertFalse((root / "reskin" / "uninstall.list").exists())   # all groups: no list
            self.assertEqual(len(wr.summary_lines), 3)
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"uninstall\n")
            prepare_read_from_car_stick(root)
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"status\n")

    def test_missing_stock_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sel = PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False, reskin_highlight=True)
            with self.assertRaises(UsbWriteError):
                prepare_install_stick(td, sel, reskin_stock={E.SETUPVIEWS: self.sv})


class TestThemeColour(_FakeStock):
    def test_normalize_accent(self) -> None:
        self.assertEqual(E.normalize_accent("Amber"), E.DEFAULT_ACCENT)
        self.assertEqual(E.normalize_accent(" teal "), "00bfa5")
        self.assertEqual(E.normalize_accent("#E53935"), "e53935")
        for bad in ("", "fff", "#12345g", "Pink", "203040"):          # last: too dark to read
            with self.assertRaises(E.ReskinError):
                E.normalize_accent(bad)
        with self.assertRaises(PatchError):
            PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False, theme_accent="102030").validate()

    def test_saturated_accent_keeps_brightness_pale_one_turns_grey(self) -> None:
        h, s, _v = E.accent_hsv("ffa000")
        self.assertEqual(s, 1.0)
        for px in ((0, 153, 255), (65, 212, 235), (40, 90, 160)):
            self.assertEqual(E.recolor_pixel(*px, h), E.recolor_pixel(*px, h, s))   # amber: unchanged formula
        wh, ws, _wv = E.accent_hsv("e0e0e0")
        r, g, b = E.recolor_pixel(65, 212, 235, wh, ws)
        self.assertTrue(abs(r - g) <= 1 and abs(g - b) <= 1)          # grey
        self.assertLess(r, 200)                                       # darker, so a white glyph stays readable

    def test_compact_glyph_is_indexed_and_smaller(self) -> None:
        rnd = random.Random(3)
        px = [(255, 255, 255, 38 if rnd.random() < 0.6 else 255) for _ in range(32 * 32)]
        icon = _png(32, 32, px)
        rgba, small = E.tint_glyph(icon, "00bfa5"), E.tint_glyph(icon, "00bfa5", compact=True)
        self.assertEqual(rgba[25], 6)                                 # IHDR colour type: RGBA
        self.assertEqual(small[25], 3)                                # indexed
        self.assertLess(len(small), len(rgba))
        self.assertTrue(E.png_well_formed(small))

    def test_stick_uses_the_chosen_colour(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sel = PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False,
                                 reskin_settings=True, reskin_highlight=True, theme_accent="#E53935")
            wr = prepare_install_stick(root, sel, reskin_stock=self.stock)
            pdir = root / "reskin" / "payload"
            cw = (pdir / E.COMWIDGETS).read_bytes()
            self.assertEqual(cw[E.HIGHLIGHT_OFF : E.HIGHLIGHT_OFF + 6], bytes([0xE5, 0x21, 0x39, 0x22, 0x35, 0x23]))
            self.assertTrue((pdir / "BUILD.txt").read_text().startswith("accent  #e53935\n"))
            self.assertTrue(any("#e53935" in line for line in wr.summary_lines))
            sv = (pdir / E.SETUPVIEWS).read_bytes()
            off = E.rcc_png_entries(sv)[0]
            r, g, b = E.png_decode(sv[off[0] : off[0] + off[1]])[3][0][:3]
            self.assertGreater(r, g + 60)                             # red, not blue or amber
            self.assertLess(b, 100)


class TestReskinInspector(unittest.TestCase):
    def test_parses_latest_run_and_stock_dumps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "reskin").mkdir()
            (root / "reskin" / "log.txt").write_text(
                "2026-12-02 10:00:00 ---- run: mode=install uptime=13s\n"
                "2026-12-02 10:00:00 ABORT libcomwidgets.so.1: old failure\n"
                "2026-12-02 11:00:00 ---- run: mode=status uptime=20s\n"
                "2026-12-02 11:00:00 status: Launcher pid 711 has libsetupviews from: /tmp/sp/media/flash/nvm/libsetupviews.so.1 \n"
                "2026-12-02 11:00:00 status: Launcher pid 711 has libcomwidgets from: /tmp/sp/application/lib/libcomwidgets.so.1.0.0 \n"
                "2026-12-02 11:00:00 status: libsetupviews.so.1 stock md5 89aa, nvm copy: abcd\n"
                "2026-12-02 11:00:00 status: libcomwidgets.so.1 stock md5 3672, nvm copy: none\n"
                "2026-12-02 11:00:00 status: Launcher pid 711 has libhomelauncher.so from: <not mapped>\n"
                "2026-12-02 11:00:01 install: finished (check for ABORT lines above). Reboot (car off/on) to load, "
                "then plug in again to check which copy Launcher maps.\n",
                encoding="utf-8",
            )
            (root / "reskin" / "stock").mkdir()
            (root / "reskin" / "stock" / "libsetupviews.so.1.0.0").write_bytes(b"not stock")
            st = inspect_usb_stick(root)
            self.assertEqual(st.reskin_aborts, [])  # only the latest run counts
            self.assertTrue(st.reskin_loaded_from_nvm[E.SETUPVIEWS])
            self.assertFalse(st.reskin_loaded_from_nvm[E.COMWIDGETS])
            self.assertEqual(st.reskin_nvm[E.COMWIDGETS], "none")
            self.assertEqual(st.reskin_stock_paths, {})  # wrong md5 is not offered as stock
            summary = "\n".join(st.human_summary())
            self.assertIn("libsetupviews ACTIVE from nvm", summary)
            self.assertIn("Home screen plugin when the stick ran: not loaded yet.", summary)


@unittest.skipIf(sys.platform == "win32" or shutil.which("sh") is None, "POSIX /bin/sh required")
class TestReskinShell(_FakeStock):
    """Run reskin.sh against a fake unit root via RESKIN_TEST_ROOT."""

    def _run(self, td: Path, mode: str, payload: dict[str, bytes], unit: dict[str, bytes]) -> str:
        fake, usb = td / "unit", td / "usb" / "reskin"
        (fake / "media" / "flash" / "nvm").mkdir(parents=True, exist_ok=True)
        (fake / "application" / "lib").mkdir(parents=True, exist_ok=True)
        (fake / "proc").mkdir(exist_ok=True)
        (fake / "proc" / "uptime").write_text("42.0 40.0\n")
        for name, data in unit.items():
            (fake / "application" / "lib" / Path(E.SPAPP_PATHS[name]).name).write_bytes(data)
        src = fake / "application" / E.SOURCE_PATHS[E.HOMELAUNCHER]
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"home plugin")
        if (usb / "payload").exists():   # the payload dir is the wanted state: start each run clean
            shutil.rmtree(usb / "payload")
        (usb / "payload").mkdir(parents=True, exist_ok=True)
        script = reskin_script()
        for name, md5 in _REAL_STOCK_MD5.items():  # point the script at this test's fake stock libraries
            script = script.replace(md5, E.STOCK_MD5[name])
        (usb / "reskin.sh").write_text(script, encoding="utf-8", newline="\n")
        (usb / "mode").write_text(mode + "\n", encoding="utf-8", newline="\n")
        for name, data in payload.items():
            (usb / "payload" / name).write_bytes(data)
            (usb / "payload" / f"{name}.md5").write_text(hashlib.md5(data).hexdigest() + "\n", newline="\n")
        shim = td / "bin"
        shim.mkdir(exist_ok=True)
        for tool in ("pidof", "sync"):   # no processes; sync after every log line is slow on the host
            (shim / tool).write_text("#!/bin/sh\nexit 0\n")
            (shim / tool).chmod(0o755)
        if shutil.which("md5sum") is None:
            (shim / "md5sum").write_text(
                f"#!/bin/sh\n{sys.executable} -I -c \"import hashlib,sys; print(hashlib.md5(open(sys.argv[1],'rb').read()).hexdigest() + '  ' + sys.argv[1])\" \"$1\"\n"
            )
            (shim / "md5sum").chmod(0o755)
        env = dict(os.environ, RESKIN_TEST_ROOT=str(fake), PATH=f"{shim}:{os.environ.get('PATH', '')}", BLOCKSIZE="1024")
        subprocess.run(["sh", str(usb / "reskin.sh")], env=env, capture_output=True, text=True, check=False)
        return (usb / "log.txt").read_text(encoding="utf-8")

    def test_install_uninstall_and_stock_check(self) -> None:
        built = E.build_reskin(self.stock, settings=True, highlight=True)
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            log = self._run(td, "install", built.files, self.stock)
            self.assertIn("install: OK", log)
            for name in built.files:
                self.assertEqual(hashlib.md5((nvm / name).read_bytes()).hexdigest(), built.md5s[name])
            self.assertTrue((td / "usb" / "reskin" / "stock" / "libsetupviews.so.1.0.0").is_file())
            self.assertTrue((td / "usb" / "reskin" / "stock" / "libhomelauncher.so").is_file())  # read-only source
            self.assertFalse((nvm / "libhomelauncher.so").exists())
            self.assertEqual(sorted((nvm / "reskin.owned").read_text().splitlines()),
                             sorted(f"{n} {built.md5s[n]}" for n in built.files))
            log = self._run(td, "uninstall", built.files, self.stock)
            self.assertFalse((nvm / E.SETUPVIEWS).exists() or (nvm / E.COMWIDGETS).exists())
            self.assertFalse((nvm / "reskin.owned").exists())
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            wrong = {E.SETUPVIEWS: self.sv + b"x", E.COMWIDGETS: self.cw}
            log = self._run(td, "install", built.files, wrong)
            self.assertIn("ABORT libsetupviews.so.1: stock md5", log)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            self.assertFalse((nvm / E.SETUPVIEWS).exists())
            self.assertTrue((nvm / E.COMWIDGETS).exists())  # each library is checked on its own


    def test_deselected_library_is_removed(self) -> None:
        built = E.build_reskin(self.stock, settings=True, highlight=True)
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            self._run(td, "install", built.files, self.stock)
            self.assertTrue((nvm / E.COMWIDGETS).exists())
            log = self._run(td, "install", {E.SETUPVIEWS: built.files[E.SETUPVIEWS]}, self.stock)
            self.assertIn(f"install (not selected): removed {nvm / E.COMWIDGETS}", log)
            self.assertFalse((nvm / E.COMWIDGETS).exists())
            self.assertTrue((nvm / E.SETUPVIEWS).exists())

    def test_foreign_libapis_is_left_alone(self) -> None:
        built = E.build_reskin(self.stock, settings=True)
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            nvm.mkdir(parents=True)
            (nvm / E.APIS).write_bytes(b"guideline build")
            log = self._run(td, "install", built.files, self.stock)
            self.assertIn("libapis.so.1: nvm copy", log)
            log = self._run(td, "uninstall", {}, self.stock)
            self.assertIn("was not installed by this script", log)
            self.assertEqual((nvm / E.APIS).read_bytes(), b"guideline build")
            self.assertFalse((nvm / E.SETUPVIEWS).exists())

    def test_uninstall_list_removes_only_those(self) -> None:
        built = E.build_reskin(self.stock, settings=True, highlight=True)
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            self._run(td, "install", built.files, self.stock)
            (td / "usb" / "reskin" / "uninstall.list").write_text(f"{E.COMWIDGETS}\r\n")
            log = self._run(td, "uninstall", {}, self.stock)
            self.assertIn("uninstall.list", log)
            self.assertFalse((nvm / E.COMWIDGETS).exists())
            self.assertTrue((nvm / E.SETUPVIEWS).exists())
            (td / "usb" / "reskin" / "uninstall.list").unlink()
            self._run(td, "uninstall", {}, self.stock)
            self.assertFalse((nvm / E.SETUPVIEWS).exists())

    def test_recorded_libapis_stays_ours(self) -> None:
        # a libapis this script installed stays removable after apis.py changes (its md5 is then not in the list)
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            nvm.mkdir(parents=True)
            old = b"libapis from an older patcher"
            (nvm / E.APIS).write_bytes(old)
            (nvm / "reskin.owned").write_text(f"{E.APIS} {hashlib.md5(old).hexdigest()}\n")
            log = self._run(td, "uninstall", {}, self.stock)
            self.assertIn(f"uninstall: removed {nvm / E.APIS}", log)
            self.assertFalse((nvm / E.APIS).exists() or (nvm / "reskin.owned").exists())

    def test_eq_pair_is_all_or_nothing(self) -> None:
        eq, dsp = b"E" * 4096, b"D" * 4096
        new_eq, new_dsp = b"e" * 4096, b"d" * 4096
        with mock.patch.dict(E.STOCK_MD5, {E.COMEQVIEWS: hashlib.md5(eq).hexdigest(),
                                           E.COMDSPVIEWS: hashlib.md5(dsp).hexdigest()}):
            unit = {**self.stock, E.COMEQVIEWS: eq, E.COMDSPVIEWS: dsp}
            both = {E.COMEQVIEWS: new_eq, E.COMDSPVIEWS: new_dsp}
            with tempfile.TemporaryDirectory() as tds:
                td = Path(tds)
                nvm = td / "unit" / "media" / "flash" / "nvm"
                # one payload only: nothing installed
                log = self._run(td, "install", {E.COMEQVIEWS: new_eq}, unit)
                self.assertIn("ABORT EQ pair", log)
                self.assertFalse((nvm / E.COMEQVIEWS).exists())
                # one payload of the wrong size: neither installed
                log = self._run(td, "install", {E.COMEQVIEWS: new_eq, E.COMDSPVIEWS: b"d"}, unit)
                self.assertIn("ABORT libcomdspviews.so.1: payload size", log)
                self.assertFalse((nvm / E.COMEQVIEWS).exists() or (nvm / E.COMDSPVIEWS).exists())
                # both good
                log = self._run(td, "install", both, unit)
                self.assertEqual((nvm / E.COMEQVIEWS).read_bytes(), new_eq)
                self.assertEqual((nvm / E.COMDSPVIEWS).read_bytes(), new_dsp)
                # an update whose second copy fails puts the first back
                newer = {E.COMEQVIEWS: b"f" * 4096, E.COMDSPVIEWS: b"g" * 4096}
                (nvm / f"{E.COMDSPVIEWS}.tmp").mkdir()      # cp lands inside: the copy check fails
                log = self._run(td, "install", newer, unit)
                self.assertIn("rolled back libcomeqviews.so.1 to the previous nvm copy", log)
                self.assertEqual((nvm / E.COMEQVIEWS).read_bytes(), new_eq)
                self.assertEqual((nvm / E.COMDSPVIEWS).read_bytes(), new_dsp)
                shutil.rmtree(nvm / f"{E.COMDSPVIEWS}.tmp")
                # turned off: both go
                self._run(td, "install", {E.SETUPVIEWS: E.build_reskin(self.stock, settings=True).files[E.SETUPVIEWS]}, unit)
                self.assertFalse((nvm / E.COMEQVIEWS).exists() or (nvm / E.COMDSPVIEWS).exists())


@unittest.skipIf(_ISP is None, "Local firmware (fw/soc/ISPBOOOT.BIN or fw/X3_20250718.zip) not present")
class TestReskinRealFirmware(unittest.TestCase):
    def test_build_from_firmware(self) -> None:
        assert _ISP is not None
        found = load_spapp_files(_ISP, list(E.SPAPP_PATHS.values()))
        stock = {n: found[p] for n, p in E.SPAPP_PATHS.items()}
        for n, d in stock.items():
            self.assertEqual(hashlib.md5(d).hexdigest(), E.STOCK_MD5[n])
        built = E.build_reskin(stock, settings=True, highlight=True)
        self.assertEqual(built.md5s[E.COMWIDGETS], "82da33e0f9179d72b1cf6d638447c68b")
        s = built.summary[E.SETUPVIEWS]
        self.assertEqual(s.get("skipped"), 3)
        self.assertEqual(s.get("unchanged"), 55)
        self.assertNotIn("too-big", s)
        self.assertEqual(sum(v for k, v in s.items() if k not in ("skipped", "unchanged")), 39)
        new = built.files[E.SETUPVIEWS]
        self.assertEqual(len(new), len(stock[E.SETUPVIEWS]))
        for off, n, _w, _h in E.rcc_png_entries(new):
            self.assertTrue(E.png_well_formed(new[off : off + n]))

    def test_home_icon_shadow_from_firmware(self) -> None:
        assert _ISP is not None
        found = load_spapp_files(_ISP, list(E.ALL_STOCK_PATHS.values()))
        stock = {n: found[p] for n, p in E.ALL_STOCK_PATHS.items()}
        old, home = stock[E.COMVIEWS], stock[E.HOMELAUNCHER]
        # the v1.3.0 single-tile test still builds byte-identical (it is installed on the unit)
        test, _ = E.shadow_home_icons(old, home, E.HOME_TEST_ICONS)
        self.assertEqual(hashlib.md5(test).hexdigest(), "1d6fe68eb4832a2e0605db511106f7d1")

        built = E.build_reskin(stock, settings=False, home=True)
        self.assertEqual(set(built.files), {E.COMVIEWS})
        new = built.files[E.COMVIEWS]
        self.assertEqual(len(new), len(old))
        # the three roots are one contiguous block 0x330b8..0xa688f; outside it only the add immediates change
        sites = {a + k for _n, _t, adds in E.COMVIEWS_ROOTS for pair in adds for a in pair for k in range(4)}
        outside = [i for i in range(len(old)) if old[i] != new[i] and not (0x330B8 <= i < 0xA688F)]
        self.assertTrue(outside and set(outside) <= sites)

        def all_files(lib: bytes) -> dict:
            out: dict = {}
            for _n, tree, adds in E.COMVIEWS_ROOTS:
                out.update(rcc.files(E._parse_root(lib, tree, adds).top))
            return out
        before, after = all_files(old), all_files(new)
        self.assertEqual(len(after), len(before) + len(E.HOME_ICONS))
        for icon in E.HOME_ICONS:
            self.assertTrue(E.png_well_formed(after[E.HOME_ICON_DIR + icon].data))
        # the loading animation (APNG) keeps its bytes; everything else keeps its pixels
        apng = ":/image/dialog_loading_animation.apng"
        self.assertEqual(after[apng].data, before[apng].data)
        for name in ("androidauto", "carplay", "dab"):
            self.assertNotIn(f"{E.HOME_ICON_DIR}home_btn_{name}_n.png", after)
        self.assertEqual(built.md5s[E.COMVIEWS], "ce5f076813eefc66c3822cd6a1123513")

        # icons + clock: 13 more files, all well-formed
        both = E.build_reskin(stock, settings=False, home=True, clock=True)
        self.assertEqual(both.md5s[E.COMVIEWS], "73de3727cfc390bbe5df3eef79092f96")
        got = all_files(both.files[E.COMVIEWS])
        self.assertEqual(len(got), len(before) + len(E.HOME_ICONS) + len(E.HOME_CLOCK))
        for name in E.HOME_CLOCK:
            self.assertTrue(E.png_well_formed(got[E.HOME_ICON_DIR + name].data))
        self.assertEqual(E.stock_needed(False, False, False, True), [E.COMVIEWS, E.HOMELAUNCHER])

        # other colours compress worse: the RGBA set does not fit, the indexed fallback does (same pixel count)
        teal = E.build_reskin(stock, settings=False, home=True, clock=True, accent="Teal")
        self.assertEqual(teal.summary[E.COMVIEWS].get("indexed-icons"), 1)
        self.assertNotIn("indexed-icons", both.summary[E.COMVIEWS])
        self.assertEqual(len(all_files(teal.files[E.COMVIEWS])), len(got))


class TestRcc(unittest.TestCase):
    def test_qt_hash_matches_stock_names(self) -> None:
        # values from the stock libhomelauncher / libcomviews name tables (tools/rcc_tree.py)
        self.assertEqual(rcc.qt_hash("home_btn_setup_n.png"), 0x69F9147)
        self.assertEqual(rcc.qt_hash("home_btn_androidauto_n.png"), 0xE5FC367)

    def test_roundtrip_and_sorted_children(self) -> None:
        top = rcc.RccDir()
        names = ["b.png", "a.png", "zz.png", "home_btn_setup_n.png"]
        for k, n in enumerate(names):
            rcc.put(top, f":/images/{n}", rcc.RccFile(bytes([k]) * (k + 1)))
        rcc.put(top, ":/other/x.png", rcc.RccFile(b"x"))
        tree, nm, data = rcc.serialise(top)
        lib = b"\xee" * 3 + tree + nm + data + b"\xee"
        root = rcc.parse(lib, 3, 3 + len(tree), 3 + len(tree) + len(nm))
        files = rcc.files(root.top)
        self.assertEqual(files[":/images/zz.png"].data, bytes([2]) * 3)
        self.assertEqual(files[":/other/x.png"].data, b"x")
        self.assertEqual(root.region_end, len(lib) - 1)
        # children of /images are stored sorted by hash (Qt binary-searches them)
        img = 2 if rcc.qt_hash("images") < rcc.qt_hash("other") else 1
        _no, _fl, count, first = struct.unpack_from(">IHII", tree, 14 * img)
        hashes = [struct.unpack_from(">I", nm, struct.unpack_from(">I", tree, 14 * c)[0] + 2)[0]
                  for c in range(first, first + count)]
        self.assertEqual(hashes, sorted(hashes))

    def test_thumb_add_immediates(self) -> None:
        self.assertEqual(rcc.decode_add_imm(bytes.fromhex("01f29222")), (2, 1, 0x292))   # addw r2, r1, #0x292
        self.assertEqual(rcc.decode_add_imm(bytes.fromhex("01f61273")), (3, 1, 0xF12))   # addw r3, r1, #0xf12
        self.assertEqual(rcc.decode_add_imm(bytes.fromhex("01f58c62")), (2, 1, 0x460))   # add.w r2, r1, #0x460
        for imm in (0, 0x2AE, 0xFFF, 0x1700, 0x460, 0x10000):
            enc = rcc.encode_add_imm(3, 1, imm)
            self.assertIsNotNone(enc)
            self.assertEqual(rcc.decode_add_imm(enc), (3, 1, imm))
        self.assertIsNone(rcc.encode_add_imm(2, 1, 0x1001))
        self.assertIsNone(rcc.encode_add_imm(2, 1, 0x1010))  # 9 significant bits
        self.assertEqual(rcc.next_encodable(0x1001), 0x1020)  # 0x81 << 5


if __name__ == "__main__":
    unittest.main()
