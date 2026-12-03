#!/usr/bin/env python3
"""Dump the Qt rcc resource trees compiled into an ARM32 (Thumb) ELF library.

  rcc_tree.py <lib.so> [--json out.json]

Finds every exported qInitResources_* function, follows the PC-relative arithmetic that
builds r1-r3 before `blx qRegisterResourceData` to get the tree, names and data tables, then
walks the tree (Qt 5 rcc format version 1:
14-byte nodes; names are u16 length + u32 qt_hash + UTF-16BE; data is u32 length + bytes).
Prints one line per file: path, flags, data file offset, size, name hash.

Needs LLVM objdump on PATH. Run with python3 -I; it only reads the file.
"""
import json
import re
import struct
import subprocess
import sys


def load_segments(d):
    """[(vaddr, offset, filesz)] of PT_LOAD segments (ELF32 LE)."""
    phoff, = struct.unpack_from('<I', d, 0x1c)
    phentsize, phnum = struct.unpack_from('<HH', d, 0x2a)
    segs = []
    for i in range(phnum):
        p_type, p_off, p_vaddr, _, p_filesz = struct.unpack_from('<IIIII', d, phoff + i * phentsize)
        if p_type == 1:
            segs.append((p_vaddr, p_off, p_filesz))
    return segs


def v2f(segs, va):
    for v, o, n in segs:
        if v <= va < v + n:
            return va - v + o
    raise ValueError(hex(va))


def init_functions(path):
    out = subprocess.run(['objdump', '-T', path], capture_output=True, text=True, check=True).stdout
    funcs = []
    for line in out.splitlines():
        m = re.match(r'([0-9a-f]+)\s.*\.text\s+\S+\s+(\S*qInitResources_\S+)$', line.strip())
        if m:
            funcs.append((int(m.group(1), 16) & ~1, m.group(2)))
    return funcs


def tables_of(path, d, segs, addr):
    """(tree, names, data) file offsets, and vaddrs, passed to qRegisterResourceData by the
    qInitResources at vaddr addr. Tracks r1-r3 through `ldr rX,[pc,#]`, `add rX,pc` and
    `add(w) rD,rS,#imm` up to the call."""
    out = subprocess.run(['objdump', '-d', '--triple=thumbv7-linux-gnueabi', f'--start-address={addr:#x}',
                          f'--stop-address={addr + 0x28:#x}', path], capture_output=True, text=True, check=True).stdout
    regs = {}
    for line in out.splitlines():
        m = re.match(r'\s*([0-9a-f]+):\s+(?:[0-9a-f]{4}\s?)+\s+(\S+)\s+(.*)', line)
        if not m:
            continue
        at, op, args = int(m.group(1), 16), m.group(2), m.group(3).replace(' ', '')
        if op == 'ldr' and re.match(r'r[123],\[pc', args):
            lit_addr = int(re.search(r'@0x([0-9a-f]+)', args).group(1), 16)
            regs[args[:2]] = struct.unpack_from('<I', d, v2f(segs, lit_addr))[0]
        elif op == 'add' and re.fullmatch(r'r[123],pc', args):
            regs[args[:2]] = (regs[args[:2]] + at + 4) & 0xffffffff
        elif op in ('add.w', 'addw', 'adds', 'add') and re.match(r'r[123],r[123],#', args):
            regs[args[:2]] = (regs[args[3:5]] + int(re.search(r'#(0x[0-9a-f]+|\d+)', args).group(1), 0)) & 0xffffffff
        elif op == 'blx' and 'ResourceData' in args:  # qRegister... or qUnregister...
            va = (regs['r1'], regs['r2'], regs['r3'])
            return tuple(v2f(segs, x) for x in va), va
    raise ValueError(f'unexpected qInitResources shape at {addr:#x}')


def qt_hash(name):
    """QtCore qt_hash (qhash.cpp, Qt 5.3) over UTF-16 code units."""
    h = 0
    for ch in name:
        h = ((h << 4) + ord(ch)) & 0xffffffff
        h ^= (h & 0xf0000000) >> 23
        h &= 0x0fffffff
    return h


def walk(d, tree, names, data):
    def name_at(off):
        n, h = struct.unpack_from('>HI', d, names + off)
        return d[names + off + 6:names + off + 6 + 2 * n].decode('utf-16-be'), h

    entries = []

    def node(i, prefix):
        no, flags = struct.unpack_from('>IH', d, tree + 14 * i)
        name, h = name_at(no) if i else ('', 0)
        path = prefix + '/' + name if i else ''
        if flags & 2:
            count, first = struct.unpack_from('>II', d, tree + 14 * i + 6)
            for c in range(first, first + count):
                node(c, path)
        else:
            _, _, doff = struct.unpack_from('>HHI', d, tree + 14 * i + 6)
            size, = struct.unpack_from('>I', d, data + doff)
            entries.append({'path': ':' + path, 'node': i, 'flags': flags, 'hash': h,
                            'data_off': data + doff, 'size': size})
    node(0, '')
    return entries


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    path = sys.argv[1]
    d = open(path, 'rb').read()
    segs = load_segments(d)
    result = []
    for addr, fn in init_functions(path):
        (tree, names, data), va = tables_of(path, d, segs, addr)
        ents = walk(d, tree, names, data)
        print(f'# {fn} @ {addr:#x}: tree file {tree:#x} names {names:#x} data {data:#x} ({len(ents)} files)')
        for e in ents:
            print(f"  {e['path']}  flags={e['flags']} data@{e['data_off']:#x} size={e['size']} hash={e['hash']:#x}")
        result.append({'function': fn, 'tree': tree, 'names': names, 'data': data, 'entries': ents})
    if '--json' in sys.argv:
        json.dump(result, open(sys.argv[sys.argv.index('--json') + 1], 'w'), indent=1)


if __name__ == '__main__':
    main()
