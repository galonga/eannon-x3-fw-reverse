"""Tests for day/night by sunrise & sunset: tables, cave code, payload build."""
from __future__ import annotations

import datetime as dt
import hashlib
import shutil
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from tools.patcher.core import sun as S
from tools.patcher.core import sun_cave
from tools.patcher.core.firmware import FIRMWARES_BY_STOCK_MD5, STOCK_LIBINFOMODULE_MD5_20250812
from tools.patcher.core.patch_engine import (
    PatchError,
    PatchSelection,
    SunConfig,
    build_libinfomodule,
    sun_state_blob,
)
from tools.patcher.core.squashfs import load_spapp_files

_REPO = Path(__file__).resolve().parents[3]
_ISP = next((p for p in (_REPO / "fw" / "soc" / "ISPBOOOT.BIN", _REPO / "fw" / "X3_20250718.zip") if p.is_file()), None)
BERLIN = S.place_by_name("Germany - Berlin")
BERLIN_CFG = SunConfig(BERLIN.name, BERLIN.lat, BERLIN.lon, BERLIN.utc_offset_min, BERLIN.dst)


class TestSunTables(unittest.TestCase):
    def test_known_times(self) -> None:
        # Berlin, published times (CET/CEST): 21 Jun 04:43-21:33, 21 Dec 08:15-15:54
        t = BERLIN_CFG.table()
        for got, want in ((t[172], (4 * 60 + 43, 21 * 60 + 33)), (t[355], (8 * 60 + 15, 15 * 60 + 54))):
            self.assertLessEqual(abs(got[0] - want[0]), 3)
            self.assertLessEqual(abs(got[1] - want[1]), 3)

    def test_polar_and_clock_without_dst(self) -> None:
        p = S.place_by_name("Norway - Tromso")
        t = S.build_table(p.lat, p.lon, p.utc_offset_min, p.dst)
        self.assertEqual(t[0], (1440, 0))     # polar night: always night
        self.assertEqual(t[172], (0, 1440))   # midnight sun: always day
        summer = S.build_table(BERLIN.lat, BERLIN.lon, 60, "eu", clock_follows_dst=True)[172]
        winter_clock = S.build_table(BERLIN.lat, BERLIN.lon, 60, "eu", clock_follows_dst=False)[172]
        self.assertEqual((summer[0] - winter_clock[0], summer[1] - winter_clock[1]), (60, 60))

    def test_dst_windows(self) -> None:
        self.assertEqual(S.dst_window("eu"), (87, 301))    # ~28 Mar .. ~28 Oct
        s, e = S.dst_window("au")
        self.assertGreater(s, e)                          # southern hemisphere wraps
        self.assertIsNone(S.dst_window("none"))

    def test_places_are_sane(self) -> None:
        names = [p.name for p in S.PLACES]
        self.assertEqual(len(names), len(set(names)))
        for p in S.PLACES:
            self.assertIn(p.dst, S.DST_RULES)
            self.assertTrue(-90 <= p.lat <= 90 and -180 <= p.lon <= 180, p.name)
            # the winter offset is within ~3 h of solar time for the longitude
            self.assertLess(abs(p.utc_offset_min - p.lon * 4), 180, p.name)

    def test_state_blob(self) -> None:
        blob = sun_state_blob(BERLIN_CFG.table())
        self.assertEqual(len(blob), 8 + 366 * 4)
        self.assertEqual(blob[:8], bytes([0, 0xFF, 0, 0, 6, 0, 0, 0]))
        with self.assertRaises(PatchError):
            sun_state_blob([(0, 0)] * 365)


class TestSunCaveArithmetic(unittest.TestCase):
    """The reciprocal constants in sun_cave.S, run here as integer maths."""

    @staticmethod
    def model(secs: int) -> tuple[int, int]:
        days = (((secs >> 7) * 0x308B915) >> 32) >> 3
        minute = ((secs - days * 86400) * 0x4444445) >> 32
        t = days * 4 + 2
        idx = (t - ((t * 0x2CDB61) >> 32) * 1461) >> 2
        return idx, minute

    def test_against_calendar(self) -> None:
        start = int(dt.datetime(2023, 1, 1, tzinfo=dt.timezone.utc).timestamp())
        end = int(dt.datetime(2040, 1, 1, tzinfo=dt.timezone.utc).timestamp())
        for secs in range(start, end, 7 * 3600 + 13 * 60 + 7):
            t = dt.datetime.fromtimestamp(secs, dt.timezone.utc)
            idx, minute = self.model(secs)
            self.assertEqual(minute, t.hour * 60 + t.minute)
            want = (dt.date(2024, t.month, t.day) - dt.date(2024, 1, 1)).days
            self.assertLessEqual(abs(idx - want), 1)
            self.assertTrue(0 <= idx <= 365)

    def test_ill_filter_passes_only_the_sun_call(self) -> None:
        # adr.w ip, ret_ill; orr ip, ip, #1; cmp lr, ip; bne drop  (no shared flag: thread-safe)
        code, L = sun_cave.CODE, sun_cave.LABELS
        f = L["ill_filter"]
        hw1, hw2 = struct.unpack_from("<HH", code, f)
        self.assertEqual((hw1 & 0xFBFF, hw2 & 0x8F00), (0xF2AF, 0x0C00))    # ADR (T2: subtract) into r12
        imm = ((hw1 >> 10) & 1) << 11 | ((hw2 >> 12) & 7) << 8 | (hw2 & 0xFF)
        self.assertEqual(((f + 4) & ~3) - imm, L["ret_ill"])
        self.assertEqual(L["ret_ill"], L["CALL_ILL"] + 4)                   # the return address of the sun's bl
        self.assertEqual(code[f + 4:f + 10], bytes.fromhex("4cf0010ce645"))  # orr ip,ip,#1; cmp lr,ip
        self.assertNotIn("LIT_STATE_FILTER", L)

    def test_code_uses_these_constants(self) -> None:
        code = sun_cave.CODE
        for movw_movt in ("4bf61511c0f20831", "44f24541c0f24441", "4df66131c0f22c01"):
            self.assertIn(bytes.fromhex(movw_movt), code)


@unittest.skipIf(shutil.which("clang") is None, "clang not available")
class TestSunCaveGenerated(unittest.TestCase):
    def test_module_matches_source(self) -> None:
        r = subprocess.run([sys.executable, "-I", str(_REPO / "tools/patcher/asm/build_caves.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)


class TestSunSelection(unittest.TestCase):
    def test_requires_patch_b_and_place(self) -> None:
        with self.assertRaises(PatchError):
            PatchSelection(emperor_restore=False, daynight_ill=False, daynight_sun=True, sun=BERLIN_CFG).validate()
        with self.assertRaises(PatchError):
            PatchSelection(daynight_sun=True).validate()
        with self.assertRaises(PatchError):
            SunConfig("x", 95, 0, 0).validate()

    def test_not_ported_to_aug_build(self) -> None:
        self.assertIsNone(FIRMWARES_BY_STOCK_MD5[STOCK_LIBINFOMODULE_MD5_20250812].sun)


@unittest.skipIf(_ISP is None, "Local firmware (fw/soc/ISPBOOOT.BIN or fw/X3_20250718.zip) not present")
class TestSunRealFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rel = "lib/module/default/libinfomodule.so"
        cls.stock = load_spapp_files(_ISP, [rel])[rel]
        cls.fw = FIRMWARES_BY_STOCK_MD5[hashlib.md5(cls.stock).hexdigest()]

    def test_existing_payloads_unchanged(self) -> None:
        # the RW-append refactor must keep the documented outputs
        self.assertEqual(build_libinfomodule(self.stock, PatchSelection(True, False, False)).md5,
                         "fae35255cfc28d530fa100af5cab4c4d")
        self.assertEqual(build_libinfomodule(self.stock, PatchSelection(True, True, True)).md5,
                         "cf3cb416b72f7fb4d576e95095c2b7a7")

    def test_sun_build(self) -> None:
        sc = self.fw.sun
        for strings in (False, True):
            b = build_libinfomodule(self.stock, PatchSelection(True, True, strings, daynight_sun=True, sun=BERLIN_CFG))
            d, base = b.binary, self.fw.base
            self.assertIn("daynight-sun", b.applied_patches)
            # the two hooks branch into the cave
            for site, label in ((sc.tick_site, "sun_tick"), (sc.ill_func, "ill_filter")):
                hw1, hw2 = struct.unpack_from("<HH", d, site - base)
                self.assertEqual(hw1 & 0xF800, 0xF000)
                self.assertEqual(hw2 & 0xD000, 0x9000)        # B.W
            # the literal pool points at the state block, whose table is Berlin's
            lit = struct.unpack_from("<I", d, sc.cave - base + sun_cave.LABELS["LIT_STATE_TICK"])[0]
            state_va = (sc.cave + sun_cave.LABELS["ANC_STATE_TICK"] + 4 + lit) & 0xFFFFFFFF
            phoff, = struct.unpack_from("<I", d, 0x1C)
            phnum, = struct.unpack_from("<H", d, 0x2C)
            loads = [struct.unpack_from("<8I", d, phoff + 32 * i) for i in range(phnum)]
            rw = [p for p in loads if p[0] == 1 and p[6] & 2][0]
            self.assertTrue(rw[2] <= state_va and state_va + 8 + 366 * 4 <= rw[2] + rw[4])
            fo = state_va - rw[2] + rw[1]
            self.assertEqual(d[fo : fo + 8 + 366 * 4], sun_state_blob(BERLIN_CFG.table()))
            lit = struct.unpack_from("<I", d, sc.cave - base + sun_cave.LABELS["LIT_GOT_MCUCB"])[0]
            self.assertEqual((sc.cave + sun_cave.LABELS["ANC_GOT_MCUCB"] + 4 + lit) & 0xFFFFFFFF, sc.got_mcu_callback)
            # in the text segment only the known patch bytes changed
            text_end = loads[0][4]
            changed = [i for i in range(text_end) if d[i] != self.stock[i]]
            allowed = set(range(sc.cave - 0x18 - base, sc.cave - base + len(sun_cave.CODE)))
            allowed |= set(range(sc.tick_site - base, sc.tick_site - base + 4))
            allowed |= set(range(sc.ill_func - base, sc.ill_func - base + 4))
            allowed |= set(range(phoff + 32 * phnum))   # ELF/program headers: section table offset, RW sizes
            allowed |= {self.fw.patchb_off} | set(range(self.fw.patchc_site - base, self.fw.patchc_site - base + 8))
            self.assertEqual([hex(i) for i in changed if i not in allowed], [])

    def test_requires_patch_b_bytes(self) -> None:
        with self.assertRaises(PatchError):
            build_libinfomodule(self.stock, PatchSelection(False, False, True, daynight_sun=True, sun=BERLIN_CFG))


if __name__ == "__main__":
    unittest.main()
