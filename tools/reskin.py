#!/usr/bin/env python3
"""Offline reskin of X3 UI libraries: CLI over tools/patcher/core/reskin_engine.py.

Pure Python (no Pillow); the USB patcher GUI uses the same engine, so both give the same bytes
for the same zlib build. Never modifies its input.

  build    <stock libsetupviews.so.1.0.0> <stock libcomwidgets.so.1.0.0> <outdir> [--accent RRGGBB]
           [--comviews <stock libcomviews.so.1.0.0> --homelauncher <stock libhomelauncher.so>] [--no-icons] [--clock]
           [--apis <stock libapis.so.1.0.0> [--no-shuffle] [--dps-off] [--filter-off]]
           [--comeqviews <stock libcomeqviews.so.1.0.0> --comdspviews <stock libcomdspviews.so.1.0.0>]
      Stages md5-checked against X3_20250718; writes <soname>, <soname>.md5 and BUILD.txt.
      Pass '-' for a library to skip its stage. --comviews/--homelauncher add the home icon
      stage (22 white home tiles shadowed in the accent through libcomviews; libhomelauncher is only read).
      --accent: RRGGBB (default ffa000) or a preset name (Amber Orange Red Green Teal Blue Violet White).
      --clock adds the home clock digits, --no-icons leaves the tiles out.
      --apis builds libapis.so.1 (core/apis.py): the random-shuffle fix unless --no-shuffle, plus
      --dps-off / --filter-off. --comeqviews/--comdspviews add the EQ User curve fix (core/eq_user.py).

  recolor  <in.so> <out.so> [--accent RRGGBB] [--skip OFF,OFF..] [--report r.json] [--dump DIR]
      Any library: recolour every embedded PNG with blue/cyan pixels in place (bright -> accent
      hue, dark/mid navy -> graphite). --dump writes before/after PNGs for review.

  movs-rgb <in.so> <out.so> OFF=RRGGBB [OFF=RRGGBB ...]
      Rewrite a `movs r1,#R; movs r2,#G; movs r3,#B` triple (Thumb, 6 bytes) at file offset OFF.

Run with python3 -I, outside the extracted firmware tree.
"""
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools.patcher.core import reskin_engine as E  # noqa: E402


def opts_of(argv):
    return dict(zip(argv[::2], argv[1::2]))


def cmd_build(argv):
    flags = {a for a in argv if a in ('--clock', '--no-icons', '--no-shuffle', '--dps-off', '--filter-off')}
    argv = [a for a in argv if a not in flags]
    sv, cw, out = argv[:3]
    o = opts_of(argv[3:])
    accent = o.get('--accent', E.DEFAULT_ACCENT)
    home = '--comviews' in o or '--homelauncher' in o
    stock = {}
    if home:
        stock[E.COMVIEWS] = open(o['--comviews'], 'rb').read()
        stock[E.HOMELAUNCHER] = open(o['--homelauncher'], 'rb').read()
    if sv != '-':
        stock[E.SETUPVIEWS] = open(sv, 'rb').read()
    if cw != '-':
        stock[E.COMWIDGETS] = open(cw, 'rb').read()
    if '--apis' in o:
        stock[E.APIS] = open(o['--apis'], 'rb').read()
    eq = '--comeqviews' in o or '--comdspviews' in o
    if eq:
        stock[E.COMEQVIEWS] = open(o['--comeqviews'], 'rb').read()
        stock[E.COMDSPVIEWS] = open(o['--comdspviews'], 'rb').read()
    p = E.build_reskin(stock, settings=sv != '-', highlight=cw != '-', accent=accent,
                      home=home and '--no-icons' not in flags, clock=home and '--clock' in flags,
                      random_shuffle='--apis' in o and '--no-shuffle' not in flags,
                      dps_off='--apis' in o and '--dps-off' in flags, filter_off='--apis' in o and '--filter-off' in flags,
                      eq_user=eq)
    os.makedirs(out, exist_ok=True)
    for name, data in p.files.items():
        open(os.path.join(out, name), 'wb').write(data)
        open(os.path.join(out, name + '.md5'), 'w', newline='\n').write(p.md5s[name] + '\n')
    open(os.path.join(out, 'BUILD.txt'), 'w', newline='\n').write(p.build_txt)
    sys.stdout.write(p.build_txt)


def cmd_recolor(argv):
    src, dst = argv[0], argv[1]
    o = opts_of(argv[2:])
    skip = tuple(int(x, 0) for x in o.get('--skip', '').split(',') if x)
    data = open(src, 'rb').read()
    new, report = E.recolor_library(data, E.normalize_accent(o.get('--accent', E.DEFAULT_ACCENT)), skip)
    open(dst, 'wb').write(new)
    if o.get('--dump'):
        os.makedirs(o['--dump'], exist_ok=True)
        for k, r in enumerate(report):
            if 'new_size' in r:
                s = r['offset']
                open(os.path.join(o['--dump'], f'{k:03d}_{s:06x}_a.png'), 'wb').write(data[s:s + r['size']])
                open(os.path.join(o['--dump'], f'{k:03d}_{s:06x}_b.png'), 'wb').write(new[s:s + r['new_size']])
    summary = {}
    for r in report:
        summary[r['result']] = summary.get(r['result'], 0) + 1
    if o.get('--report'):
        json.dump({'input': src, 'input_md5': hashlib.md5(data).hexdigest(), 'output_md5': hashlib.md5(new).hexdigest(),
                   'images': [dict(r, offset=hex(r['offset'])) for r in report]}, open(o['--report'], 'w'), indent=1)
    print(json.dumps({'output': dst, 'md5': hashlib.md5(new).hexdigest(), 'summary': summary}))


def cmd_movs_rgb(argv):
    src, dst = argv[0], argv[1]
    d = open(src, 'rb').read()
    for spec in argv[2:]:
        off, rgb = spec.split('=')
        d = E.patch_movs_rgb(d, int(off, 0), rgb)
        print(f'{off}: -> #{rgb}')
    open(dst, 'wb').write(d)
    print('md5', hashlib.md5(d).hexdigest())


if __name__ == '__main__':
    cmds = {'build': cmd_build, 'recolor': cmd_recolor, 'movs-rgb': cmd_movs_rgb}
    if len(sys.argv) < 4 or sys.argv[1] not in cmds:
        sys.exit(__doc__)
    try:
        cmds[sys.argv[1]](sys.argv[2:])
    except E.ReskinError as e:
        sys.exit(f'error: {e}')
