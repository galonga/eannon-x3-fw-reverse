"""Audio fixes: EQ User curve (libcomeqviews + libcomdspviews), filter off and DPS off (libapis)."""
from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from tools.patcher.core import apis as A
from tools.patcher.core import eq_user as Q
from tools.patcher.core import eq_user_cave
from tools.patcher.core import reskin_engine as E
from tools.patcher.core.patch_engine import PatchSelection
from tools.patcher.core.squashfs import load_spapp_files
from tools.patcher.core.usb_writer import prepare_install_stick

_REPO = Path(__file__).resolve().parents[3]
_ISP = next((p for p in (_REPO / "fw" / "soc" / "ISPBOOOT.BIN", _REPO / "fw" / "X3_20250718.zip") if p.is_file()), None)

EQ_MD5 = {"libcomeqviews.so.1": "785465922b4f8f09a923ca53893ae00d",
          "libcomdspviews.so.1": "acd5c007b1ec6c3203a3b0520e2bd673"}
APIS_ALL_MD5 = "9f6fd3478870939003b21b2fe69cab5e"       # shuffle + dps_off + filter_off
APIS_NO_SHUFFLE_MD5 = "65e834055ea0920b53b7c29b50412467"  # dps_off + filter_off


def t32_target(code: bytes, pc: int) -> tuple[str, int]:
    """Decode a Thumb-2 BL / BLX imm / B.W (T4): (kind, target)."""
    hw1, hw2 = struct.unpack("<HH", code)
    assert hw1 >> 11 == 0x1E, code.hex()
    kind = {0xD000: "bl", 0xC000: "blx", 0x9000: "b.w"}[hw2 & 0xD000]
    s = (hw1 >> 10) & 1
    i1, i2 = (~((hw2 >> 13) & 1 ^ s)) & 1, (~((hw2 >> 11) & 1 ^ s)) & 1
    off = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    off -= (1 << 25) if s else 0
    return kind, (((pc + 4) & ~3) if kind == "blx" else pc + 4) + off


class TestCaveSource(unittest.TestCase):
    def test_static_qstring(self) -> None:
        L = eq_user_cave.LABELS
        self.assertEqual(L["user_qdata"] % 4, 0)
        ref, size, alloc, off = struct.unpack_from("<iiIi", eq_user_cave.CODE, L["user_qdata"])
        self.assertEqual((ref, alloc, off), (-1, 0, 16))       # static, like QStringLiteral
        text = eq_user_cave.CODE[L["user_qdata"] + 16:L["end"]].decode("utf-16-le")
        self.assertEqual(text[:size], Q.USER_KEY)
        self.assertEqual(text[size], "\0")

    def test_fits_both_paddings(self) -> None:
        for t in Q.TARGETS.values():
            self.assertLessEqual(t.cave + len(eq_user_cave.CODE), t.pad_end)
            self.assertEqual(t.cave % 4, 0)


@unittest.skipIf(_ISP is None, "Local firmware (fw/soc/ISPBOOOT.BIN or fw/X3_20250718.zip) not present")
class TestEqUserBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        files = load_spapp_files(_ISP, [t.path for t in Q.TARGETS.values()] + [A.APIS_PATH])
        cls.stock = {t.soname: files[t.path] for t in Q.TARGETS.values()}
        cls.apis = files[A.APIS_PATH]

    def test_build(self) -> None:
        L = eq_user_cave.LABELS
        for name, t in Q.TARGETS.items():
            s = self.stock[name]
            b = Q.build(name, s)
            self.assertEqual(len(b), len(s))
            self.assertEqual(hashlib.md5(b).hexdigest(), EQ_MD5[name])
            # only the sites, the cave and PT_LOAD[0]'s sizes change
            phoff, = struct.unpack_from("<I", s, 0x1C)
            sites = set(range(phoff + 32 + 16, phoff + 32 + 24)) | set(range(t.cave, t.cave + len(eq_user_cave.CODE)))
            for o, n in ((t.save, 4), (t.save + Q.SAVE_KEY_OFF, 4), (t.save + Q.SAVE_POP_OFF, 4), (t.read_key, 4),
                         (t.read_user_call, 4), (t.read_reset_call, 4)):
                sites |= set(range(o, o + n))
            diff = {i for i in range(len(b)) if b[i] != s[i]}
            self.assertTrue(diff and diff <= sites)
            self.assertEqual(struct.unpack_from("<II", b, phoff + 32 + 16), (t.cave + len(eq_user_cave.CODE),) * 2)
            # stock calls went to readEqSetting's PLT; now to the cave
            for pc, lab in ((t.read_user_call, "read_user"), (t.read_reset_call, "read_reset")):
                self.assertEqual(t32_target(s[pc:pc + 4], pc), ("blx", t.read_plt))
                self.assertEqual(t32_target(b[pc:pc + 4], pc), ("bl", t.cave + L[lab]))
            self.assertEqual(t32_target(b[t.save:t.save + 4], t.save), ("b.w", t.cave + L["save_hook"]))
            c = t.cave
            cave = b[c:c + len(eq_user_cave.CODE)]

            def at(lab: str) -> tuple[str, int]:
                return t32_target(cave[L[lab]:L[lab] + 4], c + L[lab])

            self.assertEqual(at("J_SAVE_BODY"), ("b.w", t.save + 4))
            self.assertEqual(at("CALL_READ"), ("blx", t.plt_read_setting))
            self.assertEqual(at("CALL_VDTOR"), ("blx", t.plt_variant_dtor))
            for lab in ("BL_READ_U", "BL_READ_S", "BL_READ_R"):
                self.assertEqual(at(lab), ("bl", t.read))
            for lit, add, slot in (("LIT_KEY_S", "ADD_KEY_S", t.got_key), ("LIT_KEY_U", "ADD_KEY_U", t.got_key),
                                   ("LIT_KEY_R", "ADD_KEY_R", t.got_key), ("LIT_NULL", "ADD_NULL", t.got_null)):
                v, = struct.unpack_from("<i", cave, L[lit])
                self.assertEqual(c + L[add] + 4 + v, slot)
            ldr, = struct.unpack_from("<H", cave, L["MODE_LOAD"])
            self.assertEqual((ldr >> 11, ((ldr >> 6) & 0x1F) * 4, (ldr >> 3) & 7, ldr & 7), (0xD, t.mode_off, 0, 2))
            with self.assertRaises(Q.EqUserError):
                Q.build(name, b)                     # not stock any more

    def test_stick(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            usb = Path(tmp)
            r = prepare_install_stick(usb, PatchSelection(False, False, False, eq_user_curve=True), None,
                                      reskin_stock=dict(self.stock))
            for name in Q.TARGETS:
                p = usb / "reskin/payload" / name
                self.assertEqual(hashlib.md5(p.read_bytes()).hexdigest(), EQ_MD5[name])
                self.assertIn(f"{name}:", (usb / "reskin/reskin.sh").read_text())
            self.assertFalse((usb / "reskin/payload" / E.APIS).exists())
            self.assertTrue(any("EQ User curve" in s for s in r.summary_lines))


@unittest.skipIf(_ISP is None, "Local firmware (fw/soc/ISPBOOOT.BIN or fw/X3_20250718.zip) not present")
class TestApisFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stock = load_spapp_files(_ISP, [A.APIS_PATH])[A.APIS_PATH]

    def test_shuffle_alone_is_unchanged(self) -> None:
        self.assertEqual(hashlib.md5(A.build_libapis(self.stock)).hexdigest(), "0db20b428ce8d1dbf27a9d994b0d5679")

    def test_dps_and_filter(self) -> None:
        s = self.stock
        b = A.build_libapis(s, shuffle_fix=False, dps_off=True, filter_off=True)
        self.assertEqual(hashlib.md5(b).hexdigest(), APIS_NO_SHUFFLE_MD5)
        self.assertEqual(len(b), len(s))
        o = lambda va: va - A.BASE  # noqa: E731
        phoff, = struct.unpack_from("<I", s, 0x1C)
        sites = set(range(phoff + 32 + 16, phoff + 32 + 24))
        sites |= set(range(o(A.FILTER_CAVE), o(A.FILTER_CAVE) + len(A.FILTER_CAVE_CODE)))
        sites |= set(range(o(A.FILTER_SITE), o(A.FILTER_SITE) + 4))
        for va, _ in A.DPS_SITES:
            sites |= set(range(o(va), o(va) + 4))
            self.assertEqual(b[o(va):o(va) + 4], A.RET)
        diff = {i for i in range(len(b)) if b[i] != s[i]}
        self.assertTrue(diff and diff <= sites)
        self.assertEqual(t32_target(b[o(A.FILTER_SITE):o(A.FILTER_SITE) + 4], A.FILTER_SITE), ("bl", A.FILTER_CAVE))
        self.assertEqual(b[o(A.FILTER_CAVE):o(A.FILTER_CAVE) + 4], A.FILTER_STOCK)   # redoes the replaced load
        end = o(A.FILTER_CAVE) + len(A.FILTER_CAVE_CODE)
        self.assertEqual(struct.unpack_from("<II", b, phoff + 32 + 16), (end, end))
        self.assertEqual(hashlib.md5(A.build_libapis(s, dps_off=True, filter_off=True)).hexdigest(), APIS_ALL_MD5)

    def test_reskin_script_knows_every_libapis_build(self) -> None:
        # reskin.sh only replaces or removes an nvm libapis whose md5 is one of these (guideline.sh shares the file)
        import itertools
        import re
        from tools.patcher.core.resources import reskin_script
        listed = set(re.search(r'RESKIN_APIS_MD5="([0-9a-f\s]+)"', reskin_script()).group(1).split())
        built = {hashlib.md5(A.build_libapis(self.stock, *flags)).hexdigest()
                 for flags in itertools.product((False, True), repeat=3) if any(flags)}
        self.assertEqual(listed, built)

    def test_stick_with_only_audio_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            usb = Path(tmp)
            prepare_install_stick(usb, PatchSelection(False, False, False, dps_off=True, filter_off=True), None,
                                  reskin_stock={E.APIS: self.stock})
            p = usb / "reskin/payload" / E.APIS
            self.assertEqual(hashlib.md5(p.read_bytes()).hexdigest(), APIS_NO_SHUFFLE_MD5)


if __name__ == "__main__":
    unittest.main()
