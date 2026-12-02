#!/usr/bin/env python3
"""List and dump the Qt rcc images embedded in X3 UI libraries (read-only).

The X3 UI libs carry their images as uncompressed Qt rcc entries: a 4-byte big-endian
length followed by the raw PNG/JPEG bytes. This finds them by signature and writes
each to <outdir>/<lib>/NNN_<fileoff>_<WxH>.<ext>.

Usage (run with python3 -I, outside the extracted tree):
    python3 -I tools/rcc_extract.py <outdir> <lib.so> [<lib.so> ...]
    python3 -I tools/rcc_extract.py --list <lib.so> [...]     # counts only
"""
import os
import re
import struct
import sys


def entries(d):
    """Yield (offset, length, kind, w, h) for each embedded PNG/JPEG with a valid rcc length prefix."""
    for m in re.finditer(rb'\x89PNG\r\n\x1a\n|\xff\xd8\xff', d):
        s = m.start()
        if s < 4:
            continue
        n = int.from_bytes(d[s - 4:s], 'big')
        if d[s] == 0x89:
            e = d.find(b'IEND\xaeB`\x82', s)
            if e < 0 or e + 8 - s != n:
                continue
            w, h = struct.unpack('>II', d[s + 16:s + 24])
            yield s, n, 'png', w, h
        else:
            if n <= 0 or s + n > len(d) or d[s + n - 2:s + n] != b'\xff\xd9':
                continue
            w = h = 0
            i = s + 2
            while i < s + n - 9:  # walk JPEG markers to the SOFn frame header
                if d[i] != 0xff:
                    break
                mk, ln = d[i + 1], int.from_bytes(d[i + 2:i + 4], 'big')
                if mk in (0xc0, 0xc1, 0xc2):
                    h, w = struct.unpack('>HH', d[i + 5:i + 9])
                    break
                i += 2 + ln
            yield s, n, 'jpg', w, h


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    listing = argv[0] == '--list'
    out = None if listing else argv[0]
    for path in argv[1:]:
        d = open(path, 'rb').read()
        lib = os.path.basename(path).split('.so')[0]
        found = list(entries(d))
        if out:
            od = os.path.join(out, lib)
            os.makedirs(od, exist_ok=True)
            for k, (s, n, kind, w, h) in enumerate(found):
                with open(os.path.join(od, f'{k:03d}_{s:06x}_{w}x{h}.{kind}'), 'wb') as f:
                    f.write(d[s:s + n])
        png = sum(1 for e in found if e[2] == 'png')
        print(f'{lib:24s} {png:4d} png {len(found) - png:3d} jpg {sum(e[1] for e in found) // 1024:5d} KiB')


if __name__ == '__main__':
    main(sys.argv[1:])
