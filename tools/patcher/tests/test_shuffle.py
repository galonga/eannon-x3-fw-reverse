"""Random shuffle play: the cave's algorithm (Python model), the libapis build, and the stick."""
from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from tools.patcher.core import reskin_engine as E
from tools.patcher.core import shuffle as S
from tools.patcher.core import shuffle_cave
from tools.patcher.core.patch_engine import PatchSelection
from tools.patcher.core.squashfs import load_spapp_files
from tools.patcher.core.usb_writer import prepare_install_stick

_REPO = Path(__file__).resolve().parents[3]
_ISP = next((p for p in (_REPO / "fw" / "soc" / "ISPBOOOT.BIN", _REPO / "fw" / "X3_20250718.zip") if p.is_file()), None)
M32 = 0xFFFFFFFF


def model(n: int, ms: int, addr: int) -> list[int]:
    """What shuffle_cave.S does to the list 0..n-1 (instruction for instruction)."""
    a = list(range(n))
    x = (((ms ^ addr) * 0x9E3779B1) & M32) | 1
    i = n
    while True:
        i -= 1
        if i <= 0:
            return a
        x ^= (x << 13) & M32
        x ^= x >> 17
        x ^= (x << 5) & M32
        j = (x * (i + 1)) >> 32
        a[i], a[j] = a[j], a[i]


def blx_target(code: bytes, pc: int) -> int:
    """Decode a Thumb-2 BLX imm (ARM target)."""
    hw1, hw2 = struct.unpack("<HH", code)
    assert hw1 >> 11 == 0x1E and hw2 & 0xD000 == 0xC000, code.hex()
    s = (hw1 >> 10) & 1
    i1, i2 = (~((hw2 >> 13) & 1 ^ s)) & 1, (~((hw2 >> 11) & 1 ^ s)) & 1
    off = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    off -= (1 << 25) if s else 0
    return ((pc + 4) & ~3) + off


class TestAlgorithm(unittest.TestCase):
    def test_is_a_permutation_of_the_whole_list(self) -> None:
        for n in (0, 1, 2, 3, 80, 81, 1000, 5000):
            self.assertEqual(sorted(model(n, 12345, 0x01234560)), list(range(n)))

    def test_order_depends_on_the_clock(self) -> None:
        orders = {tuple(model(200, ms, 0x00A1B2C0)) for ms in range(0, 50_000, 1000)}
        self.assertEqual(len(orders), 50)
        # the stock fault: block 81..160 used to repeat block 1..80's pattern; here it doesn't
        a = model(160, 777, 0x00A1B2C0)
        self.assertNotEqual([v % 80 for v in a[:80]], [v % 80 for v in a[80:]])

    def test_roughly_uniform(self) -> None:
        n, runs = 10, 20_000
        counts = [[0] * n for _ in range(n)]          # counts[value][position]
        for k in range(runs):
            for pos, v in enumerate(model(n, k * 7919 % 86_400_000, 0x00400000 + 8 * k)):
                counts[v][pos] += 1
        expect = runs / n
        chi2 = sum((c - expect) ** 2 / expect for row in counts for c in row)
        self.assertLess(chi2, 160)                    # 81 degrees of freedom; p ~ 1e-6 at 160


def run_cave(values: list[int], begin: int, ms: int) -> tuple[list[int], int]:
    """Execute shuffle_cave's `shuffle` on a QList<int> (Qt 5.3 QListData::Data: ref, alloc, begin, end,
    array) with a small Thumb-2 interpreter that knows only the encodings the cave uses. Returns the
    list afterwards and the address of its first int (the seed's heap-address input)."""
    code, L = shuffle_cave.CODE, shuffle_cave.LABELS
    mem: dict[int, int] = {}
    D, LISTVAR, SP0, RET = 0x00A10000, 0x00B00000, 0x00C00000, 0xDEAD0000
    for k, v in enumerate([1, begin + len(values) + 2, begin, begin + len(values)]):
        mem[D + 4 * k] = v
    for k, v in enumerate(values):
        mem[D + 16 + 4 * (begin + k)] = v
    mem[LISTVAR] = D
    r = [0] * 16
    r[0], r[13], r[14] = LISTVAR, SP0, RET
    n = z = c = v = False
    pc, steps = L["shuffle"], 0

    def setsub(a: int, b: int) -> int:
        nonlocal n, z, c, v
        res = (a - b) & M32
        n, z, c = bool(res >> 31), res == 0, a >= b
        v = bool(((a ^ b) & (a ^ res)) >> 31)
        return res

    def shifted(hw2: int) -> int:
        typ, amt = (hw2 >> 4) & 3, ((hw2 >> 12) & 7) << 2 | (hw2 >> 6) & 3
        x = r[hw2 & 15]
        return (x << amt) & M32 if typ == 0 else x >> amt if typ == 1 else None

    while pc != RET:
        steps += 1
        assert steps < 1_000_000
        hw1 = struct.unpack_from("<H", code, pc)[0]
        if hw1 >> 11 in (0x1D, 0x1E, 0x1F):                       # 32-bit
            hw2 = struct.unpack_from("<H", code, pc + 2)[0]
            rn, rd = hw1 & 15, (hw2 >> 8) & 15
            imm12 = ((hw1 >> 10) & 1) << 11 | ((hw2 >> 12) & 7) << 8 | hw2 & 0xFF
            nxt = pc + 4
            if pc == L["CALL_QTIME"]:
                r[0] = ms                                          # blx QTime::currentTime
            elif hw1 & 0xFBE0 == 0xF100 and imm12 < 256:           # add.w rd, rn, #imm8
                r[rd] = (r[rn] + imm12) & M32
            elif hw1 & 0xFBE0 == 0xF040 and imm12 < 256:           # orr.w rd, rn, #imm8
                r[rd] = r[rn] | imm12
            elif hw1 & 0xFFE0 == 0xEB00:                           # add.w rd, rn, rm, lsl #
                r[rd] = (r[rn] + shifted(hw2)) & M32
            elif hw1 & 0xFFE0 == 0xEA80:                           # eor.w rd, rn, rm, lsl/lsr #
                r[rd] = r[rn] ^ shifted(hw2)
            elif hw1 & 0xFBF0 in (0xF240, 0xF2C0):                 # movw / movt
                imm16 = (hw1 & 15) << 12 | imm12
                r[rd] = imm16 if hw1 & 0xFBF0 == 0xF240 else (r[rd] & 0xFFFF) | imm16 << 16
            elif hw1 & 0xFFF0 == 0xFB00 and hw2 & 0xF0F0 == 0xF000:  # mul
                r[rd] = (r[rn] * r[hw2 & 15]) & M32
            elif hw1 & 0xFFF0 == 0xFBA0 and hw2 & 0xF0 == 0:       # umull lo, hi, rn, rm
                prod = r[rn] * r[hw2 & 15]
                r[hw2 >> 12], r[rd] = prod & M32, prod >> 32
            elif hw1 & 0xFFF0 in (0xF850, 0xF840) and hw2 & 0xFC0 == 0:   # ldr.w / str.w rt, [rn, rm, lsl #]
                addr = (r[rn] + (r[hw2 & 15] << ((hw2 >> 4) & 3))) & M32
                if hw1 & 0x10:
                    r[hw2 >> 12] = mem[addr]
                else:
                    mem[addr] = r[hw2 >> 12]
            else:
                raise AssertionError(f"unknown 32-bit insn {hw1:04x} {hw2:04x} at {pc:#x}")
            pc = nxt
            continue
        nxt = pc + 2
        if hw1 & 0xFE00 == 0xB400:                                 # push {list, lr}
            regs = [i for i in range(8) if hw1 >> i & 1] + ([14] if hw1 & 0x100 else [])
            r[13] -= 4 * len(regs)
            for k, i in enumerate(regs):
                mem[r[13] + 4 * k] = r[i]
        elif hw1 & 0xFE00 == 0xBC00:                               # pop {list, pc}
            regs = [i for i in range(8) if hw1 >> i & 1] + ([15] if hw1 & 0x100 else [])
            for k, i in enumerate(regs):
                val = mem[r[13] + 4 * k]
                if i == 15:
                    nxt = val
                else:
                    r[i] = val
            r[13] += 4 * len(regs)
        elif hw1 & 0xF800 == 0x6800:                               # ldr rt, [rn, #imm5*4]
            r[hw1 & 7] = mem[r[(hw1 >> 3) & 7] + 4 * ((hw1 >> 6) & 31)]
        elif hw1 & 0xFE00 == 0x1A00:                               # subs rd, rn, rm
            r[hw1 & 7] = setsub(r[(hw1 >> 3) & 7], r[(hw1 >> 6) & 7])
        elif hw1 & 0xFE00 == 0x1E00:                               # subs rd, rn, #imm3
            r[hw1 & 7] = setsub(r[(hw1 >> 3) & 7], (hw1 >> 6) & 7)
        elif hw1 & 0xFF00 == 0xDD00:                               # ble
            if z or n != v:
                nxt = pc + 4 + (((hw1 & 0xFF) ^ 0x80) - 0x80) * 2
        elif hw1 & 0xF800 == 0xE000:                               # b
            nxt = pc + 4 + (((hw1 & 0x7FF) ^ 0x400) - 0x400) * 2
        else:
            raise AssertionError(f"unknown insn {hw1:04x} at {pc:#x}")
        pc = nxt
    assert r[13] == SP0 and r[4:7] == [0, 0, 0], "callee-saved registers / stack not restored"
    first = D + 16 + 4 * begin
    return [mem[first + 4 * k] for k in range(len(values))], first


class TestCave(unittest.TestCase):
    def test_machine_code_matches_the_model(self) -> None:
        for n, begin, ms in ((0, 0, 5), (1, 2, 5), (2, 0, 1), (80, 3, 43_200_123), (500, 1, 86_399_999)):
            got, first = run_cave(list(range(n)), begin, ms)
            self.assertEqual(got, model(n, ms, first), (n, begin, ms))

    def test_fills_the_draw_loop_exactly(self) -> None:
        L = shuffle_cave.LABELS
        self.assertEqual(len(shuffle_cave.CODE), S.DRAW_LOOP_END - S.DRAW_LOOP)
        self.assertEqual(L["resume"], len(shuffle_cave.CODE))
        self.assertEqual(shuffle_cave.CODE[L["CALL_QTIME"]:L["CALL_QTIME"] + 4], bytes.fromhex("00f000f8"))
        self.assertTrue(set(shuffle_cave.CODE[L["done"] + 2:]) <= {0x00, 0xBF})   # nop padding


@unittest.skipIf(_ISP is None, "Local firmware (fw/soc/ISPBOOOT.BIN or fw/X3_20250718.zip) not present")
class TestLibapisBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stock = load_spapp_files(_ISP, [S.APIS_PATH])[S.APIS_PATH]

    def test_build(self) -> None:
        b = S.build_libapis(self.stock)
        self.assertEqual(hashlib.md5(b).hexdigest(), "0db20b428ce8d1dbf27a9d994b0d5679")
        self.assertEqual(len(b), len(self.stock))
        o = lambda va: va - S.BASE  # noqa: E731
        sites = set()
        for pc in S.PER_PAGE_CALLS:
            self.assertEqual(blx_target(self.stock[o(pc):o(pc) + 4], pc), S.PLT_GET_COUNT_PER_PAGE)
            self.assertEqual(blx_target(b[o(pc):o(pc) + 4], pc), S.PLT_MEDIA_COUNT)
            sites |= set(range(o(pc), o(pc) + 4))
        sites |= {o(S.FILL_TARGET), o(S.FILL_TARGET) + 1, o(S.DEBUG_DUMP), o(S.DEBUG_DUMP) + 1}
        sites |= set(range(o(S.DRAW_LOOP), o(S.DRAW_LOOP_END)))
        diff = {i for i in range(len(b)) if b[i] != self.stock[i]}
        self.assertTrue(diff and diff <= sites)
        call = S.DRAW_LOOP + shuffle_cave.LABELS["CALL_QTIME"]
        self.assertEqual(blx_target(b[o(call):o(call) + 4], call), S.PLT_QTIME_CURRENT)
        self.assertEqual(b[o(S.FILL_TARGET):o(S.FILL_TARGET) + 2], bytes.fromhex("3046"))   # mov r0, r6
        self.assertEqual(b[o(S.DEBUG_DUMP):o(S.DEBUG_DUMP) + 2], bytes.fromhex("57e0"))     # b 0x41d4db0c
        with self.assertRaises(S.ShuffleError):
            S.build_libapis(b)                                                             # not stock any more

    def test_stick_carries_it_and_drops_it(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            usb = Path(t)
            r = prepare_install_stick(usb, PatchSelection(False, False, False, random_shuffle=True), None,
                                      reskin_stock={E.APIS: self.stock})
            p = usb / "reskin/payload" / E.APIS
            self.assertIn(f"reskin/payload/{E.APIS}", r.files_written)
            self.assertEqual(hashlib.md5(p.read_bytes()).hexdigest(), "0db20b428ce8d1dbf27a9d994b0d5679")
            self.assertEqual((usb / "reskin/mode").read_text().strip(), "install")
            self.assertIn("libapis.so.1:", (usb / "reskin/reskin.sh").read_text())
            self.assertTrue(any("Random shuffle" in s for s in r.summary_lines))
            # a later stick without it removes the payload (reskin.sh installs whatever is there)
            prepare_install_stick(usb, PatchSelection(False, False, False, wifi40=True), None)
            self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main()
