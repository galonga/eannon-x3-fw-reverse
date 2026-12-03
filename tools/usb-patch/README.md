# usb-patch: library override via /media/flash/nvm

Installs a replacement `libinfomodule.so` into `/media/flash/nvm`, which is first in
`LD_LIBRARY_PATH` (`init.gui.rc:4`). The stock file in `/application` is never
modified. Background: `docs/FINDINGS.md` sections 7 and 9.

## Stick layout
```
gemn_auto.sh            (tools/usb-diag, calls x3patch/patch.sh first)
x3patch/patch.sh
x3patch/mode            install | uninstall | status
x3patch/payload/libinfomodule.so
x3patch/payload/wallpaper/wp3.png (+ .md5)   optional: wallpaper files the build points at (FINDINGS 19.5)
x3patch/log.txt         written by the unit
```
With `payload/wallpaper/`, `install` first copies each missing or changed file (md5 checked against its `.md5`, via a
temp file) to `/media/flash/nvm/wallpaper/`; any failure aborts before the library is touched. Files the payload no
longer has are removed only after the new library is in place (a failed library copy leaves the old one with its
pictures). One free-space check covers the wallpapers and the library, counting only files not already installed.
A payload without the folder removes `/media/flash/nvm/wallpaper/`, and `uninstall` removes it too.
`patch.sh` refuses to install unless the unit's stock library matches a supported firmware
and matches the payload's target stock build (`payload/libinfomodule.so.stock_md5`, defaulting
to `X3_20250718` for legacy sticks):

### `X3_20250718` (stock `f00b52a739bb333307ee9a841bd02369`)

| Payload | md5 |
| --- | --- |
| stock copy (proof run) | `f00b52a739bb333307ee9a841bd02369` |
| patch B (Emperor restore, FINDINGS 9) | `fae35255cfc28d530fa100af5cab4c4d` |
| string fixes only (FINDINGS 11) | `c8fceef18c51ab983634744470663672` |
| patch B + string fixes | `573843500395e13431fde51d2d5f1422` |
| patch C (day/night, FINDINGS 15.8) on the installed B + strings payload | `13dc16cefa948c1cc9914a15ef6560b2` (accepted via its `.md5` sidecar; build with `tools/apply_daynight.py`). The md5 depends on the string tables: a from-stock build with `tools/build_payload.py --daynight` and `tables_final.json` gives `cf3cb416b72f7fb4d576e95095c2b7a7` (same code, different string bytes). The language build is a separate task |
| B + strings + C + day/night by sun (FINDINGS 20; `tools/sun_daynight.py` or the patcher card) | depends on place and options (Berlin, defaults: `c830ac838bdd59641db9b35d0eb3da86`; `050b2630…` before v1.9.1); accepted via its `.md5` sidecar. *Not run on the unit* |

### `X3_20250812` / Aug 12 2025 `7047-XBB_UI02` (stock `6a5ce057b32f19576dfd8b60645d3923`, FINDINGS 18.2; *assembly, untested on unit*)

| Payload | md5 |
| --- | --- |
| stock copy | `6a5ce057b32f19576dfd8b60645d3923` |
| patch B (Emperor restore) | `b6e16e0272070e2bbe0cbd4f2ee8cc9d` |
| patch B + `tables_final.json` string fixes | `e86ad71d591090a4bed9becb41f9f3ca` |
| patch B + `tables_final.json` + patch C | `e55d9270791f0402fa85975c6776dca0` |

String builds come from `tools/strings/strtab.py build <stock or patch B lib>
tools/strings/overrides.json <out>`. If `overrides.json` changes, the md5 changes too:
update this table and `KNOWN_MD5` in `patch.sh`.

## Procedure
1. **Proof run:** payload = *unmodified* stock copy, `mode` = `install`. Plug in, wait
   for `log.txt` to say `install: OK`, then do a full car off/on and plug in again.
   `log.txt` should show `Launcher … has libinfomodule.so from:
   /media/flash/nvm/libinfomodule.so`, and the unit should behave exactly as before.
2. Only after that works: payload = patch B, `mode` = `install`, same check.
3. Confirm the fix with an overnight off (diag snapshot at boot).

## Recovery
- Set `mode` to `uninstall`, plug in, wait for `uninstall: removed`, and reboot. The USB hook
  runs from mdev, independent of the UI, so this works even if Launcher doesn't come up.
- A full stock reflash (`ISPBOOOT.BIN`, `nand erase.chip`) also wipes nvm.

## guideline: reverse guide-line position test (nvm `libapis` override)
`guideline/guideline.sh` installs a patched `libapis` as `/media/flash/nvm/libapis.so.1` (same mechanism as above, own
`mode`/`log.txt`). Background and evidence: `docs/discoveries/reverse-camera-guide-lines.md`. Build the payload on the host:
`python3 -I tools/build_guideline.py <stock libapis.so.1.0.0> tools/usb-patch/guideline/payload --up 40` (also `--down N`).
Stock md5 `6f02e18a787acf3ce0e5afda3b7bfec5`; the `--up 40` test build is `03476349f1048a635b5d19fb0203f9a2` (one byte,
file 0x5065a `6f`→`47`). The script aborts unless stock md5, payload md5, payload size and free space check out, and keeps a
copy of the stock library on the stick. Needs a `gemn_auto.sh` line: `[ -f "$USB/guideline/guideline.sh" ] && sh "$USB/guideline/guideline.sh"`.
Test: set "Reversing Guidance Line" ON, `mode`=`install`, plug in, cold boot, plug in again (log shows which `libapis`
Launcher mapped), look at the reverse view: lines should sit 40 px higher. Revert: `mode`=`uninstall`, plug in, reboot.
**Do not run it together with another nvm-override test** (e.g. `datefmt`): a UI change would not be attributable.

## reskin: amber UI test (nvm `libsetupviews` / `libcomwidgets` / `libcomviews` override)
`reskin/reskin.sh` installs recoloured UI libraries as `/media/flash/nvm/libsetupviews.so.1`,
`/media/flash/nvm/libcomwidgets.so.1` and `/media/flash/nvm/libcomviews.so.1` (own `mode`/`log.txt`). It also saves
`libhomelauncher.so` to `reskin/stock/` (read only: the home icons are built from it) and logs whether Launcher has it mapped. Background: `docs/discoveries/ui-resources.md`,
descriptor `patches/reskin-amber.json`. The stick's `payload/` is the wanted state: install copies what is there and removes
our nvm copies of the libraries that are not (options turned off), so test in stages by putting only one payload there.
The two EQ libraries are installed together or not at all (a failed second copy rolls the first back).
The same script also carries the random-shuffle fix, `/media/flash/nvm/libapis.so.1` (code only, `patches/shuffle-random.json`,
`docs/discoveries/shuffle.md`); `guideline/guideline.sh` installs the same file, so use one or the other; `reskin.sh` never replaces or removes an nvm
`libapis.so.1` that is not its own (it logs an ABORT / "left in place"). Its own = the md5 recorded in
`/media/flash/nvm/reskin.owned` (one `<soname> <md5>` line per library it installed, cleared on removal) or one of
the patcher's builds listed in the script (for installs made before the record existed). It also carries
the audio fixes (`docs/discoveries/audio-fixes.md`): filter off and DPS off in the same `libapis.so.1`, and the EQ User
curve in `libcomeqviews.so.1` + `libcomdspviews.so.1`.
The USB patcher GUI (`tools/patcher`, Step 2 "Amber Theme" cards) builds and writes these too, with the same engine.

| Library | Stock md5 | Payload md5 (zlib 1.2.12) |
| --- | --- | --- |
| `libsetupviews.so.1` | `89aaa1ea3fb53adf6172592a89f29588` | `a8a4c10f6478307808ee1126e8cd1200` |
| `libcomwidgets.so.1` | `3672ff479db9e74d0a34172ec65268bd` | `82da33e0f9179d72b1cf6d638447c68b` |
| `libcomviews.so.1` (home icons, patcher v1.5.0+) | `7386051092f69dcdae9a59ac74ac56bb` | `ce5f076813eefc66c3822cd6a1123513` |
| `libcomviews.so.1` (home icons + clock, v1.6.0+) | `7386051092f69dcdae9a59ac74ac56bb` | `73de3727cfc390bbe5df3eef79092f96` |
| `libcomviews.so.1` (clock only) | `7386051092f69dcdae9a59ac74ac56bb` | `ac4f34cdf3c7df4fe78a99b65a156621` |
| `libcomviews.so.1` (v1.3.0 Settings-tile test) | `7386051092f69dcdae9a59ac74ac56bb` | `1d6fe68eb4832a2e0605db511106f7d1` |
| `libapis.so.1` (random shuffle, v1.8.0+) | `6f02e18a787acf3ce0e5afda3b7bfec5` | `0db20b428ce8d1dbf27a9d994b0d5679` |
| `libapis.so.1` (shuffle + filter off + DPS off, v1.9.0+) | `6f02e18a787acf3ce0e5afda3b7bfec5` | `9f6fd3478870939003b21b2fe69cab5e` |
| `libapis.so.1` (filter off + DPS off, no shuffle) | `6f02e18a787acf3ce0e5afda3b7bfec5` | `65e834055ea0920b53b7c29b50412467` |
| `libcomeqviews.so.1` (EQ User curve, v1.9.0+) | `8e716bc40c99b5516faf4532d9758668` | `785465922b4f8f09a923ca53893ae00d` |
| `libcomdspviews.so.1` (EQ User curve, v1.9.0+) | `12a364db02859b1e72df7e68b617fea6` | `acd5c007b1ec6c3203a3b0520e2bd673` |

The md5s above are for the default accent `#ffa000`. Another theme colour (`--accent`, or the patcher's "Theme colour") gives
other md5s; the stick accepts them through the `.md5` sidecar like any build, and `BUILD.txt` records the colour.
The `libsetupviews` md5 depends on the zlib build (CPython on Windows may ship zlib-ng): the stick checks the `.md5`
sidecar written with each build, and an image that would not fit its slot stays stock. `libcomwidgets` is the same everywhere.

Build (host, pure Python, no extra packages): `python3 -I tools/reskin.py build <stock libsetupviews.so.1.0.0>
<stock libcomwidgets.so.1.0.0> <outdir> [--comviews <stock libcomviews.so.1.0.0> --homelauncher <stock libhomelauncher.so>]`
(pass `-` to leave a stage out; the two options add the home icons; `--apis <stock libapis.so.1.0.0>` builds libapis with the shuffle fix, `--no-shuffle`/`--dps-off`/`--filter-off` choose its fixes; `--comeqviews`/`--comdspviews` add the EQ User curve fix). It checks the stock md5s and writes each
`<soname>`, `<soname>.md5` and `BUILD.txt`; copy them to `<stick>/reskin/payload/`. For review, `tools/reskin.py recolor
<lib> <out> --skip 0x58b77,0x68822,0x63d42 --dump <dir>` also writes before/after PNGs.
Stages (each: `mode`=`install`, plug in, wait for `install: OK`, car off/on, plug in again; the log shows which copy
Launcher maps):
1. `payload/` holds only `libsetupviews.so.1` + `.md5`. Affects Settings (and `libmediaviews`). Look at Settings.
2. Add `libcomwidgets.so.1` + `.md5`. Launcher itself links it, so check the UI comes up; list highlights turn amber.
3. Add `libcomviews.so.1` + `.md5` (home icons). Launcher links it too; the white home tile symbols should be amber.
Revert: `mode`=`uninstall`, plug in, reboot. To remove only some libraries, list their sonames (one per line) in
`reskin/uninstall.list`; the patcher's Undo page writes it (groups: amber theme = the three UI libraries, `libapis.so.1`,
the EQ pair, which always goes together). Needs the `gemn_auto.sh` line `[ -f "$USB/reskin/reskin.sh" ] && sh "$USB/reskin/reskin.sh"`
(already in `tools/usb-diag/gemn_auto.sh`). **Do not combine with another new nvm-override test**, so a problem can be pinned on one change.
