#!/usr/bin/env python3
"""Day/night by sunrise & sunset for libinfomodule.so (CLI over the USB patcher engine).

  places
      List the built-in places (winter UTC offset, summer-time rule).
  table   (--place NAME | --lat X --lon Y --utc MIN [--dst RULE]) [--no-clock-dst]
      Print the 366-day sunrise/sunset table in local clock minutes.
  build   <stock libinfomodule.so> <outdir> (--place NAME | --lat ...) [--no-clock-dst] [--no-strings] [--no-patch-c]
      Build the x3patch payload: patch B + (strings) + (patch C) + day/night by sun. Writes
      libinfomodule.so, .md5, .stock_md5 and BUILD.txt as tools/usb-patch/x3patch expects.

--utc is the place's standard (winter) offset in minutes, --dst one of: none eu na au nz cl.
--no-clock-dst: the car clock stays on standard time all year.
Design: docs/discoveries/day-night-sun.md. Run with python3 -I.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools.patcher.core import sun as S  # noqa: E402
from tools.patcher.core.patch_engine import PatchError, PatchSelection, SunConfig, build_libinfomodule  # noqa: E402


def config(argv):
    o = dict(zip(argv[::2], argv[1::2]))
    clock_dst = '--no-clock-dst' not in sys.argv
    if '--place' in o:
        p = S.place_by_name(o['--place'])
        return SunConfig(p.name, p.lat, p.lon, p.utc_offset_min, p.dst, clock_dst)
    return SunConfig('Custom location', float(o['--lat']), float(o['--lon']), int(o['--utc']),
                     o.get('--dst', 'none'), clock_dst)


def main():
    args = [a for a in sys.argv[1:] if a not in ('--no-clock-dst', '--no-strings', '--no-patch-c')]
    if not args:
        sys.exit(__doc__)
    cmd = args[0]
    if cmd == 'places':
        for p in S.PLACES:
            print(f'{p.name:32s} {p.lat:7.2f} {p.lon:8.2f}  UTC{p.utc_offset_min:+5d} min  {p.dst}')
    elif cmd == 'table':
        cfg = config(args[1:])
        cfg.validate()
        print(cfg.describe())
        for i, (r, s) in enumerate(cfg.table()):
            print(f'{i:3d} {r // 60:02d}:{r % 60:02d} {s // 60:02d}:{s % 60:02d}')
    elif cmd == 'build':
        stock, out = args[1], args[2]
        sel = PatchSelection(emperor_restore=True, daynight_ill='--no-patch-c' not in sys.argv,
                             ui_strings='--no-strings' not in sys.argv, daynight_sun=True, sun=config(args[3:]))
        b = build_libinfomodule(open(stock, 'rb').read(), sel)
        os.makedirs(out, exist_ok=True)
        open(os.path.join(out, 'libinfomodule.so'), 'wb').write(b.binary)
        for name, text in (('libinfomodule.so.md5', b.md5), ('libinfomodule.so.stock_md5', b.stock_md5)):
            open(os.path.join(out, name), 'w', newline='\n').write(text + '\n')
        open(os.path.join(out, 'BUILD.txt'), 'w', newline='\n').write(b.build_txt)
        sys.stdout.write(b.build_txt)
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    try:
        main()
    except (PatchError, KeyError, ValueError) as e:
        sys.exit(f'error: {e}')
