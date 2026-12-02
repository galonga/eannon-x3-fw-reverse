"""Tests for the amber reskin: pure-Python PNG engine, USB stick writer/inspector, reskin.sh."""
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

from tools.patcher.core import reskin_engine as E
from tools.patcher.core.patch_engine import PatchSelection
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
        for name, md5 in _REAL_STOCK_MD5.items():
            self.assertIn(f"{name}:$T/application/{E.SPAPP_PATHS[name]}:{md5}", text)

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
            prepare_install_stick(root, PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False, wifi40=True))
            self.assertFalse((pdir / E.SETUPVIEWS).exists())
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"status\n")

            prepare_uninstall_stick(root, uninstall_lib=False, undo_wifi40=False, undo_reskin=True)
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"uninstall\n")
            prepare_read_from_car_stick(root)
            self.assertEqual((root / "reskin" / "mode").read_bytes(), b"status\n")

    def test_missing_stock_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sel = PatchSelection(emperor_restore=False, daynight_ill=False, ui_strings=False, reskin_highlight=True)
            with self.assertRaises(UsbWriteError):
                prepare_install_stick(td, sel, reskin_stock={E.SETUPVIEWS: self.sv})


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
        (shim / "pidof").write_text("#!/bin/sh\nexit 0\n")
        (shim / "pidof").chmod(0o755)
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
            log = self._run(td, "uninstall", built.files, self.stock)
            self.assertFalse((nvm / E.SETUPVIEWS).exists() or (nvm / E.COMWIDGETS).exists())
        with tempfile.TemporaryDirectory() as tds:
            td = Path(tds)
            wrong = {E.SETUPVIEWS: self.sv + b"x", E.COMWIDGETS: self.cw}
            log = self._run(td, "install", built.files, wrong)
            self.assertIn("ABORT libsetupviews.so.1: stock md5", log)
            nvm = td / "unit" / "media" / "flash" / "nvm"
            self.assertFalse((nvm / E.SETUPVIEWS).exists())
            self.assertTrue((nvm / E.COMWIDGETS).exists())  # each library is checked on its own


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


if __name__ == "__main__":
    unittest.main()
