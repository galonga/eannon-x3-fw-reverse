#!/usr/bin/env python3
"""Offline reskin of X3 UI libraries (recolour embedded rcc images, patch code colours).

Never modifies its input. Writes a new library and a JSON report. Needs Pillow
(e.g. `python3 -m venv fw/.venv-reskin && fw/.venv-reskin/bin/pip install pillow`).

  recolor  <in.so> <out.so> [--accent RRGGBB] [--skip OFF,OFF..] [--report r.json] [--dump DIR]
      Recolours every embedded PNG with blue/cyan pixels: bright blues become the accent hue
      (keeping their saturation and brightness), dark navies become neutral charcoal, with a
      smooth blend between. Each PNG is replaced in place (rcc length word + bytes); a PNG that
      would grow is quantised, and skipped if it still does not fit. Nothing else changes.
      --skip takes PNG file offsets to leave alone (e.g. colour swatches that mean a colour).
      --dump writes before/after PNGs for review.

  movs-rgb <in.so> <out.so> OFF=RRGGBB [OFF=RRGGBB ...]
      Rewrites a `movs r1,#R; movs r2,#G; movs r3,#B` triple (Thumb, 6 bytes) at file offset
      OFF, after checking the opcodes are exactly that.

Run with the venv python and -I, outside the extracted tree.
"""
import colorsys
import hashlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rcc_extract import entries  # noqa: E402

BLUE_HUE = (165 / 360, 265 / 360)   # cyan .. blue-violet
MIN_SAT = 0.15
DARK, BRIGHT = 0.62, 0.88            # V ramp: <=DARK -> neutral graphite, >=BRIGHT -> accent


def smooth(a, b, x):
    t = min(1.0, max(0.0, (x - a) / (b - a)))
    return t * t * (3 - 2 * t)


def recolor_pixel(r, g, b, acc_h):
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    if s < MIN_SAT or not (BLUE_HUE[0] <= h <= BLUE_HUE[1]):
        return None
    # how "blue" this pixel is: fade in over the first bit of saturation
    k = smooth(MIN_SAT, MIN_SAT + 0.12, s)
    w = smooth(DARK, BRIGHT, v)
    ar, ag, ab = colorsys.hsv_to_rgb(acc_h, s, v)
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    nr = w * ar * 255 + (1 - w) * lum
    ng = w * ag * 255 + (1 - w) * lum
    nb = w * ab * 255 + (1 - w) * lum
    out = (round(k * nr + (1 - k) * r), round(k * ng + (1 - k) * g), round(k * nb + (1 - k) * b))
    return out if out != (r, g, b) else None


def recolor_png(data, acc_h):
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    mode = im.mode
    rgba = im.convert('RGBA')
    px = rgba.load()
    changed = 0
    for y in range(rgba.height):
        for x in range(rgba.width):
            r, g, b, a = px[x, y]
            if a == 0:
                continue
            n = recolor_pixel(r, g, b, acc_h)
            if n:
                px[x, y] = (*n, a)
                changed += 1
    if not changed:
        return None, 0, mode
    out = rgba if mode == 'RGBA' else rgba.convert(mode if mode in ('RGB', 'L', 'LA') else 'RGBA')
    return out, changed, mode


def encode(img, limit):
    """Smallest encoding we can get, preferring lossless; None if nothing fits."""
    buf = io.BytesIO()
    img.save(buf, 'PNG', optimize=True)
    if buf.tell() <= limit:
        return buf.getvalue(), 'lossless'
    for colors in (256, 128, 64, 32):
        q = img.convert('RGBA').quantize(colors, method=2)  # FASTOCTREE keeps alpha
        buf = io.BytesIO()
        q.save(buf, 'PNG', optimize=True)
        if buf.tell() <= limit:
            return buf.getvalue(), f'palette{colors}'
    return None, 'too-big'


def cmd_recolor(argv):
    src, dst = argv[0], argv[1]
    opts = dict(zip(argv[2::2], argv[3::2]))
    acc = opts.get('--accent', 'ffa000')
    acc_h = colorsys.rgb_to_hsv(*(int(acc[i:i + 2], 16) / 255 for i in (0, 2, 4)))[0]
    d = bytearray(open(src, 'rb').read())
    report = {'input': src, 'input_md5': hashlib.md5(d).hexdigest(), 'accent': acc, 'images': []}
    dump = opts.get('--dump')
    skip = {int(x, 0) for x in opts.get('--skip', '').split(',') if x}
    report['skip'] = sorted(hex(x) for x in skip)
    for k, (s, n, kind, w, h) in enumerate(list(entries(bytes(d)))):
        if kind != 'png':
            continue
        rec = {'index': k, 'offset': hex(s), 'size': n, 'dims': f'{w}x{h}'}
        if s in skip:
            rec['result'] = 'skipped'
            report['images'].append(rec)
            continue
        img, changed, mode = recolor_png(bytes(d[s:s + n]), acc_h)
        rec['pixels_changed'] = changed
        if img is None:
            rec['result'] = 'unchanged'
        else:
            new, how = encode(img, n)
            rec['result'] = how
            if new:
                d[s - 4:s] = len(new).to_bytes(4, 'big')
                d[s:s + len(new)] = new
                rec['new_size'] = len(new)
                if dump:
                    os.makedirs(dump, exist_ok=True)
                    open(os.path.join(dump, f'{k:03d}_{s:06x}_a.png'), 'wb').write(open(src, 'rb').read()[s:s + n])
                    open(os.path.join(dump, f'{k:03d}_{s:06x}_b.png'), 'wb').write(new)
        report['images'].append(rec)
    # sanity: the same set of entries must still parse, at the same offsets
    after = [(e[0], e[2]) for e in entries(bytes(d))]
    before = [(e[0], e[2]) for e in entries(open(src, 'rb').read())]
    assert after == before, 'entry table changed after rewrite'
    assert len(d) == os.path.getsize(src)
    open(dst, 'wb').write(d)
    report['output_md5'] = hashlib.md5(d).hexdigest()
    by = {}
    for r in report['images']:
        by[r['result']] = by.get(r['result'], 0) + 1
    report['summary'] = by
    if '--report' in opts:
        json.dump(report, open(opts['--report'], 'w'), indent=1)
    print(json.dumps({'output': dst, 'md5': report['output_md5'], 'summary': by}))


def cmd_movs_rgb(argv):
    src, dst = argv[0], argv[1]
    d = bytearray(open(src, 'rb').read())
    for spec in argv[2:]:
        off, rgb = spec.split('=')
        off = int(off, 0)
        for i, reg in enumerate((0x21, 0x22, 0x23)):  # movs r1/r2/r3, #imm8 -> imm8, 0x2N
            if d[off + 2 * i + 1] != reg:
                sys.exit(f'{hex(off + 2 * i)}: expected movs r{i + 1},#imm (0x{reg:02x}), found {d[off + 2 * i + 1]:#04x}')
        old = bytes(d[off:off + 6:2]).hex()
        for i in range(3):
            d[off + 2 * i] = int(rgb[2 * i:2 * i + 2], 16)
        print(f'{hex(off)}: #{old} -> #{rgb}')
    open(dst, 'wb').write(d)
    print('md5', hashlib.md5(d).hexdigest())


if __name__ == '__main__':
    if len(sys.argv) < 4 or sys.argv[1] not in ('recolor', 'movs-rgb'):
        sys.exit(__doc__)
    {'recolor': cmd_recolor, 'movs-rgb': cmd_movs_rgb}[sys.argv[1]](sys.argv[2:])
