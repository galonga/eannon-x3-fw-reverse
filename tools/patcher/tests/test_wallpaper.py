"""Charcoal wallpapers: designs, own-picture checks, path rewrite in libinfomodule, stick + patch.sh."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from tools.patcher.core import reskin_engine as R
from tools.patcher.core import wallpaper as W
from tools.patcher.core.patch_engine import PatchError, PatchSelection, build_libinfomodule
from tools.patcher.core.squashfs import load_spapp_files
from tools.patcher.core.usb_writer import prepare_install_stick, prepare_uninstall_stick

_REPO = Path(__file__).resolve().parents[3]
_ISP = next((p for p in (_REPO / "fw" / "soc" / "ISPBOOOT.BIN", _REPO / "fw" / "X3_20250718.zip") if p.is_file()), None)


def _jpeg_header(w: int, h: int, sof: int = 0xC0) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0"
    frame = bytes([0xFF, sof]) + struct.pack(">HBHHB", 17, 8, h, w, 3) + bytes(9)
    return b"\xff\xd8" + app0 + frame + b"\xff\xda" + struct.pack(">H", 12) + bytes(10) + b"\xff\xd9"


def _png(w: int, h: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"".join(b"\0" + bytes(3 * w) for _ in range(h)))
    return R.PNG_SIG + R._png_chunk(b"IHDR", ihdr) + R._png_chunk(b"IDAT", idat) + R._png_chunk(b"IEND", b"")


class TestDesigns(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.walls = W.default_set()

    def test_default_slots_are_designs(self) -> None:
        self.assertEqual([(w.slot, w.label, w.ext) for w in self.walls], [(3, "Charcoal", "png"), (4, "Amber horizon", "png")])
        for w in self.walls:
            self.assertTrue(R.png_well_formed(w.data))
            self.assertEqual(W.image_size(w.data), ("png", 1024, 600))
            self.assertEqual(w.unit_path, f"/media/flash/nvm/wallpaper/wp{w.slot}.png")
        W.validate(self.walls)

    def test_charcoal_is_dark_and_amber_glows_at_the_bottom(self) -> None:
        def px(png: bytes, x: int, y: int) -> tuple[int, ...]:
            _w, _h, ch, rows = R.png_decode(png)
            return tuple(rows[y][ch * x : ch * x + 3])
        c, a = self.walls[0].data, self.walls[1].data
        self.assertLessEqual(max(px(c, 512, 300)), 0x22)
        self.assertLess(max(px(c, 2, 2)), max(px(c, 512, 300)))      # vignette
        r, g, b = px(a, 512, 598)
        self.assertGreater(r, b + 20)                                 # warm at the bottom
        self.assertLessEqual(max(px(a, 512, 40)), 0x22)              # charcoal at the top

    def test_horizon_follows_the_theme_colour(self) -> None:
        teal = W.default_set(accent="Teal")
        self.assertEqual(teal[0].data, self.walls[0].data)            # charcoal has no colour
        self.assertEqual(teal[1].label, "Teal horizon")
        self.assertEqual(W.designed(4, "Horizon", "#80C0FF").label, "#80c0ff horizon")
        _w, _h, ch, rows = R.png_decode(teal[1].data)
        r, g, b = rows[598][ch * 512 : ch * 512 + 3]
        self.assertGreater(g, r + 20)                                 # teal at the bottom, not warm
        self.assertGreater(b, r + 20)
        with self.assertRaises(W.WallpaperError):
            W.default_set(accent="202020")                            # too dark

    def test_own_picture_checks(self) -> None:
        self.assertEqual(W.own_picture(4, _jpeg_header(1024, 600)).ext, "jpg")
        self.assertEqual(W.own_picture(4, _jpeg_header(1024, 600, 0xC2)).ext, "jpg")   # progressive
        self.assertEqual(W.own_picture(4, _png(1024, 600)).ext, "png")
        for bad in (_jpeg_header(1920, 1080), _png(800, 480), b"GIF89a....", _jpeg_header(1024, 600, 0xC3),
                    b"\xff\xd8" + bytes(W.MAX_FILE)):
            with self.assertRaises(W.WallpaperError):
                W.own_picture(4, bad)
        own = W.default_set(_jpeg_header(1024, 600))
        self.assertEqual([(w.slot, w.ext) for w in own], [(3, "png"), (4, "jpg")])
        self.assertEqual(own[1].unit_path, "/media/flash/nvm/wallpaper/wp4.jpg")

    def test_selection_rejects_bad_sets(self) -> None:
        w3 = self.walls[0]
        with self.assertRaises(PatchError):
            PatchSelection(False, False, False, wallpapers=(w3, W.Wallpaper(3, "x", w3.data, "png"))).validate()
        with self.assertRaises(PatchError):
            PatchSelection(False, False, False, wallpapers=(W.Wallpaper(6, "x", w3.data, "png"),)).validate()
        self.assertTrue(PatchSelection(False, False, False, wallpapers=(w3,)).needs_libinfomodule)


@unittest.skipIf(_ISP is None, "Local firmware (fw/soc/ISPBOOOT.BIN or fw/X3_20250718.zip) not present")
class TestWallpaperBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rel = "lib/module/default/libinfomodule.so"
        cls.stock = load_spapp_files(_ISP, [rel])[rel]
        cls.walls = W.default_set()

    def test_only_the_two_strings_change(self) -> None:
        plain = build_libinfomodule(self.stock, PatchSelection(True, True, True))
        b = build_libinfomodule(self.stock, PatchSelection(True, True, True, wallpapers=self.walls))
        self.assertEqual(len(b.binary), len(plain.binary))
        diff = [i for i in range(len(plain.binary)) if plain.binary[i] != b.binary[i]]
        self.assertTrue(diff and min(diff) >= 0x4D256 and max(diff) < 0x4D2A2)   # slots 3 and 4 only
        paths = re.findall(rb"(?:/media/flash/nvm/wallpaper/wp\d\.\w+|:/wallpaper/wallpaper/wallpaper_\d\.jpg)\0",
                           b.binary)
        self.assertEqual([p[:-1].decode() for p in paths], [
            ":/wallpaper/wallpaper/wallpaper_1.jpg", ":/wallpaper/wallpaper/wallpaper_2.jpg",
            "/media/flash/nvm/wallpaper/wp3.png", "/media/flash/nvm/wallpaper/wp4.png",
            ":/wallpaper/wallpaper/wallpaper_5.jpg"])
        # the relocated pointer table still points at the five string starts
        tbl = struct.unpack_from("<5I", b.binary, 0x8182C)
        self.assertEqual(tbl, tuple(0x41EFD20A + 38 * i for i in range(5)))
        self.assertEqual(set(b.files), {"wallpaper/wp3.png", "wallpaper/wp4.png"})
        self.assertIn("wallpaper slot 4: Amber horizon", b.build_txt)
        # also works alone (no patch B) and refuses a library that was already rewritten
        alone = build_libinfomodule(self.stock, PatchSelection(False, False, False, wallpapers=self.walls))
        self.assertEqual(alone.applied_patches, ["wallpapers"])
        with self.assertRaises(PatchError):
            build_libinfomodule(b.binary, PatchSelection(False, False, False, wallpapers=self.walls))


@unittest.skipIf(_ISP is None or sys.platform == "win32" or shutil.which("sh") is None,
                 "needs the firmware and a POSIX sh")
class TestWallpaperStickAndScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rel = "lib/module/default/libinfomodule.so"
        cls.stock = load_spapp_files(_ISP, [rel])[rel]
        cls.walls = W.default_set()

    def _unit(self, td: Path) -> Path:
        unit = td / "unit"
        (unit / "media/flash/nvm").mkdir(parents=True)
        (unit / "application/lib/module/default").mkdir(parents=True)
        (unit / "application/lib/module/default/libinfomodule.so").write_bytes(self.stock)
        (unit / "proc").mkdir()
        (unit / "proc/uptime").write_text("42.0 40.0\n")
        return unit

    def _run(self, td: Path, usb: Path, unit: Path, free_kb: int | None = None) -> tuple[int, str]:
        shim = td / "bin"
        shim.mkdir(exist_ok=True)
        df = shim / "df"
        if free_kb is not None:   # fake a nearly full nvm
            df.write_text(f"#!/bin/sh\necho 'Filesystem 1K-blocks Used Available'\necho 'nvm 1 1 {free_kb}'\n")
            df.chmod(0o755)
        elif df.exists():
            df.unlink()
        for tool in ("pidof", "sync"):   # no processes; sync after every log line is slow on the host
            (shim / tool).write_text("#!/bin/sh\nexit 0\n")
            (shim / tool).chmod(0o755)
        if shutil.which("md5sum") is None:
            (shim / "md5sum").write_text(
                f"#!/bin/sh\n[ -f \"$1\" ] || exit 1\n{sys.executable} -I -c \"import hashlib,sys; "
                "print(hashlib.md5(open(sys.argv[1],'rb').read()).hexdigest() + '  ' + sys.argv[1])\" \"$1\"\n")
            (shim / "md5sum").chmod(0o755)
        env = dict(os.environ, X3PATCH_TEST_ROOT=str(unit), PATH=f"{shim}:{os.environ.get('PATH', '')}")
        rc = subprocess.run(["sh", str(usb / "x3patch/patch.sh")], env=env, capture_output=True, check=False).returncode
        return rc, (usb / "x3patch/log.txt").read_text()

    def test_install_update_tamper_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            td = Path(t)
            usb, unit = td / "usb", self._unit(td)
            usb.mkdir()
            nvm = unit / "media/flash/nvm"
            r = prepare_install_stick(usb, PatchSelection(True, True, True, wallpapers=self.walls), self.stock)
            self.assertIn("x3patch/payload/wallpaper/wp4.png.md5", r.files_written)
            rc, log = self._run(td, usb, unit)
            self.assertEqual(rc, 0, log)
            for w in self.walls:
                self.assertEqual((nvm / "wallpaper" / w.file_name).read_bytes(), w.data)
            self.assertIn("wallpaper: installed", log)
            self.assertIn("install: OK", log)

            # a new stick with only slot 3: wp4 goes, the library is replaced
            prepare_install_stick(usb, PatchSelection(True, True, True, wallpapers=self.walls[:1]), self.stock)
            self.assertFalse((usb / "x3patch/payload/wallpaper/wp4.png").exists())
            rc, log = self._run(td, usb, unit)
            self.assertEqual(rc, 0, log)
            self.assertEqual(sorted(p.name for p in (nvm / "wallpaper").iterdir()), ["wp3.png"])
            self.assertIn("removed wp4.png", log)

            # tampered file: ABORT before the library is touched
            before = hashlib.md5((nvm / "libinfomodule.so").read_bytes()).hexdigest()
            prepare_install_stick(usb, PatchSelection(True, False, True, wallpapers=self.walls), self.stock)
            (usb / "x3patch/payload/wallpaper/wp4.png").write_bytes(b"broken")
            rc, log = self._run(td, usb, unit)
            self.assertNotEqual(rc, 0)
            self.assertIn("ABORT: wallpaper wp4.png", log)
            self.assertEqual(hashlib.md5((nvm / "libinfomodule.so").read_bytes()).hexdigest(), before)

            # a build without wallpapers removes the folder; uninstall removes everything
            prepare_install_stick(usb, PatchSelection(True, True, True, wallpapers=self.walls), self.stock)
            self._run(td, usb, unit)
            prepare_install_stick(usb, PatchSelection(True, True, True), self.stock)
            rc, log = self._run(td, usb, unit)
            self.assertEqual(rc, 0, log)
            self.assertFalse((nvm / "wallpaper").exists())
            prepare_install_stick(usb, PatchSelection(True, True, True, wallpapers=self.walls), self.stock)
            self._run(td, usb, unit)
            prepare_uninstall_stick(usb)
            rc, log = self._run(td, usb, unit)
            self.assertEqual(rc, 0, log)
            self.assertFalse((nvm / "wallpaper").exists())
            self.assertFalse((nvm / "libinfomodule.so").exists())

    def test_failed_library_copy_keeps_the_old_wallpapers(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            td = Path(t)
            usb, unit = td / "usb", self._unit(td)
            usb.mkdir()
            nvm = unit / "media/flash/nvm"
            prepare_install_stick(usb, PatchSelection(True, True, True, wallpapers=self.walls), self.stock)
            rc, log = self._run(td, usb, unit)
            self.assertEqual(rc, 0, log)
            before = hashlib.md5((nvm / "libinfomodule.so").read_bytes()).hexdigest()
            # a different library without wallpapers, whose copy fails: the old library still points at them
            prepare_install_stick(usb, PatchSelection(True, False, True), self.stock)
            (nvm / "libinfomodule.so.tmp").mkdir()
            rc, log = self._run(td, usb, unit)
            self.assertNotEqual(rc, 0)
            self.assertIn("ABORT: copy verify failed", log)
            self.assertEqual(hashlib.md5((nvm / "libinfomodule.so").read_bytes()).hexdigest(), before)
            self.assertEqual(sorted(p.name for p in (nvm / "wallpaper").iterdir()), ["wp3.png", "wp4.png"])

    def test_space_check_counts_only_what_is_copied(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            td = Path(t)
            usb, unit = td / "usb", self._unit(td)
            usb.mkdir()
            prepare_install_stick(usb, PatchSelection(True, True, True, wallpapers=self.walls), self.stock)
            rc, log = self._run(td, usb, unit, free_kb=100)
            self.assertNotEqual(rc, 0)
            self.assertIn("ABORT: need", log)                        # library + wallpapers do not fit
            self.assertFalse((unit / "media/flash/nvm/wallpaper").exists())
            rc, log = self._run(td, usb, unit)
            self.assertEqual(rc, 0, log)
            rc, log = self._run(td, usb, unit, free_kb=100)        # all in place: nothing to copy, no ABORT
            self.assertEqual(rc, 0, log)
            self.assertIn("install: library already installed", log)


if __name__ == "__main__":
    unittest.main()
