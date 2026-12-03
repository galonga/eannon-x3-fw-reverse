# Roadmap: what to do next

> **Top item (2026-10-25):** FINDINGS 9. Emperor = DSP master. Its saved state is
> skipped at boot whenever the MCU reports a memory reset (`loadSystemSettings`
> 0x41ef1d28). Patch B (1 byte, `libinfomodule.so` @0x41d2b) plus the language strings
> were installed through the nvm override by the 21:04 USB run (FINDINGS 12).
> **Status:** installed, not yet confirmed loaded. Next: cold boot, check `x3patch/log.txt`
> shows the nvm copy mapped, then the overnight Emperor test. wifi40 is done (FINDINGS 12).

> **Update (2026-10-26):** patch B's `libinfomodule` is confirmed mapped from nvm (FINDINGS 14); overnight Emperor test still pending.
> Explorations merged: Home date (parked: nvm override does not reach plugins), auto DST, AA identity (bind-mount route),
> reverse guide lines (`libapis` nvm override, test script ready). See `docs/discoveries/`. The reflash path (`repack.py`) now unlocks
> the date and AA-XML fixes, so it moves up.

> **Update (2026-11-23, issue #6):** the diag `extras` block reboots units 3 of 3 times at the mcusrv/`/proc/tty/driver` step
> (FINDINGS 8). **Fixed in patcher v1.0.1:** block removed, `/proc/tty/driver/*` sampling dropped from the capture window, and an
> `extras.running` guard skips extras after an interrupted run. The reporter's firmware
> differs from X3_20250718 (libinfomodule md5 `6a5ce057…`), so get their image before offering patches.

> **Update (2026-11-28, issue #6 round 2, FINDINGS 18):** v1.0.1 extras ran clean. The driving restart was an MCU **and** SoC power loss
> (MCU clock back to 00:00, no shutdown save, defaults written), so it's a supply/wiring problem, not software; next step is a voltage/wiring check
> on the car. The user's Aug 12 2025 `libinfomodule` matches X3_20250718 apart from a +8 shift and one `powerOn()` store. B/C/strings port
> coordinates are verified and added to the per-firmware registry (`patcher v1.1.0`, `build_payload.py`, `strtab.py`, `apply_daynight.py`, `patch.sh` with `stock_md5` binding); untested on hardware yet.

> **Update (2026-12-02, UI redesign is now the owner's priority, FINDINGS 19):** UI images are uncompressed rcc entries inside the
> libraries. Shared view libs (Settings, DSP, EQ, dialogs) are soname-loaded, so they can take the nvm override; home/radio/phone
> plugins cannot, but their images may be shadowed through an nvm `libcomviews` resource tree (Qt takes the first registration).
> Step (1) done (FINDINGS 19: home layout is code constants; code accents are `#41d4eb` in libcomwidgets plus two in libcomviews,
> the rest is images). Step (2) built: `patches/reskin-amber.json`, `tools/usb-patch/reskin`
> (installed 2026-12-02, works; FINDINGS 19.1). (3) The `libcomviews` shadow test for one home icon is built
> (FINDINGS 19.2; patcher card) and **works on the unit** (2026-12-02). All white home tiles (19.3) and the clock digits (19.4, patcher v1.6.0) are built, and charcoal wallpapers for picker slots 3/4 (19.5, v1.7.0); next: test all three on the unit, then the radio/phone screens. Layout changes wait for `repack.py`, unless a diagnostic shows the USB hook
> runs before Launcher opens `libhomelauncher` (then a bind mount could deliver them).

> **Update (2026-12-02, FINDINGS 20):** day/night by sunrise & sunset is built (patcher card, `tools/sun_daynight.py`) and installed (Berlin, no patch C), loaded from nvm.
> The unit has no location source, so the place is picked in the patcher. Next: a snapshot shortly before and after a sunset or sunrise (see `day-night-sun.md`).
> If nothing switches, the stock `KeyTimer` owns the timer and the hook needs another anchor. Port to X3_20250812 only on request.

> **Update (2026-12-02, FINDINGS 21):** shuffle play is unseeded and only shuffles blocks of 80 songs. Fix built (`libapis`
> nvm override through `reskin.sh`, patcher v1.8.0 card "Random Shuffle Play"), host-tested, **not on the unit**. Next: install
> with an uninstall stick ready, then listen; plug the stick in again to confirm Launcher maps `nvm/libapis.so.1`.
> Cover art / tags for the audio player: not a bug (owner, 2026-12-03: the MP3 player shows cover art and tags).

> **Update (2026-12-03, FINDINGS 22):** audio fixes built (patcher v1.9.0, card "Audio Fixes"), host-tested, **not on the unit**:
> EQ User curve kept when a preset is chosen (Bug 3; `libcomeqviews` + `libcomdspviews`, new key `audio.EQ.user`), HPF/LPF "off"
> sent as through (Bug 4 turned out to be this; `libapis`), dead DPS calls skipped (Bug 5; `libapis`). Next: install with an uninstall
> stick; check logcat has no `set eq failed` at boot, and that User survives a restart with a preset selected.
> **Update (2026-12-03, FINDINGS 25):** the full set is on the unit and loaded from nvm: home icons + clock (`73de3727`), wallpapers
> (`de39b05d`, no patch C), `libapis` (shuffle + filter + DPS) and the EQ pair. Owner: wallpaper and icons work. `set eq failed` at boot
> went from 8 to 0 (filter fix works). Still to check: shuffle (listen), EQ User curve (edit User, pick a preset, restart), sun switch.
> **Update (2026-12-03, patcher v1.10.0):** the theme colour is chosen when the stick is made (presets or any `rrggbb`;
> amber stays the default and builds byte-identical). Other colours are host-tested only (`ui-resources.md`, "Theme colour").
> HT40 for the Wi-Fi AP has been installed and working since 2026-10-25 (FINDINGS 12); the section below is kept for reference.

Ordered by value and risk. Each item points to its evidence in `FINDINGS.md`.

## Bug 1: Emperor / DSP settings not remembered (top priority)

**Cause:** the DSP page never writes Emperor (time alignment), Filter, Loudness, VBass
or DSP balance to `SETUPMENU.ini` (FINDINGS 5.3, 5.8). Boot restores defaults
(`audio.delay=0,…`, confirmed at runtime in 5.7).

**Step 0: pin down where Emperor actually goes (in progress).** Two persistence paths
exist (FINDINGS 5.9):
- `SETUPMENU.ini` (saved on change): EQ, EQ mode, DPS key, but **not** Emperor
  (`DspEmperorView::saveSetting` is dead), Filter, Loudness, VBass.
- SpeakerExec blob in `ResumeInfo.ini` (saved **only at shutdown**): Loudness
  (+0xb/+0xd), DSP switches, and Emperor fields (+0x6..0x9).

Next USB run: change only Emperor → snapshot → full off/on → snapshot. Read
`audio_events.txt` (any `setSpeakerDelay`?) and the `ResumeInfo.ini` diff at +0x6..0x9.
That decides whether the fix belongs in `libcomdspviews` (call `saveSetting`) or in the
shutdown path (make the blob save happen on change, not just at power-off).

### Fix delivery options (least risky first)

| # | Approach | Reflash? | Revert | Notes |
| --- | --- | --- | --- | --- |
| A | **Library override via nvm.** Put a patched `libcomdspviews.so.1` in `/media/flash/nvm` (first in `LD_LIBRARY_PATH`, `init.gui.rc:4`), installed by a USB `gemn_auto.sh` | no | delete the file | *Inferred* to work: soname load, no RPATH. **Test first with an unmodified copy** plus a marker (e.g. logcat or a file write) |
| B | **Shim library** (`LD_PRELOAD`-style, or as a fake `NEEDED` dependency) that wraps `AudioControl::setSpeakerDelay` / filter / loudness setters and saves them through `DataSaveControl::saveSettingData` | no | delete the file | Needs an ARM cross-compiler matching glibc / GCC 4.8 ABI and Qt 5.3.2 headers |
| C | Repack `spapp` with the patched lib and reflash `ISPBOOOT.BIN` | yes | reflash stock | Needs the repack tool (md5s in ISP script + uImage CRC, FINDINGS 2.4/2.5); about 0.9 KB slack in spapp |

### Patch content for `libcomdspviews` (for A or C)
- Emperor: make `saveSetting()` (0x2e476) run after changes, e.g. hook the tail of
  `DspEmperorView::updataEmperorData` (0x2ec78) / `switchEmperorCurMode` (0x2e9d6)
  to also `bl saveSetting`. Needs a few bytes of code cave. `saveSetting` already
  skips the write when nothing changed.
- Filter / Loudness / VBass / Balance: no save functions exist, so new code is
  needed. That tips these toward option B (shim) over byte patching.
- Restore side already exists for delay (`SetupModule::exeDelay`) and filter
  (`exeFilter`). Check loudness/VBass/balance restore before relying on it.

## Bug 2: day/night mode stale vs headlights (new, FINDINGS 15)
Static root cause hypothesis: persisted night is restored on short-off boots and nothing moves night to day; the ILL detector only fires on an exact `^ == 4` edge.
Next: (1) add the read-only diagnostic from FINDINGS 15.6 and capture a lights-on / lights-off short-stop repro; (2) read the 0x37 bit layout from a capture;
(3) design the libapis `& 4` patch (nvm override) and/or the `loadSystemSettings` tail day branch; (4) find the real UI-theme consumer (Launcher/homelauncher).
**Status: patch C installed and working (FINDINGS 15.8, 15.9).** Remaining: overnight check, keep the libapis `& 4` change in reserve. Then Test 1 and Test 2; Test 2 decides the libapis change. Needs the owner's go-ahead before anything is written to the unit.

## Bug 2: EQ reset "next day" (only if it recurs)
- The user reports EQ is remembered, and the capture shows it saved (5.7).
- The restore is still gated on the MCU RstMemory flag (5.2). If EQ is ever seen
  reset while `audio.EQ.custom` is intact on flash, apply **patch A**:
  `libsetupmodule.so` file 0xaa1e `90 b1` → `12 e0`. Ship it through override
  option A above (copy patched `libsetupmodule.so` to its normal path? No, it's a
  plugin loaded by path; check how `directstage` modules are loaded first).

## Bug 3: classic EQ preset cycling overwrites the custom curve (fix built, FINDINGS 22.1)
- `ComEqView::btnEqRelseaseSlot` 0x1acb6 (5.4); same in `DspEQView`. "Only save in mode 7" would break presets after a
  restart (boot applies `audio.EQ.custom` whatever the mode, the DSP EQ page is built lazily). Built instead: User saved
  separately as `audio.EQ.user` (`patches/eq-user-curve.json`). Next: test on the unit.

## Bug 4: `set eq failed` at every boot (fix built, FINDINGS 22.2)
- The garbage params are unused type-6 bands and harmless. The failures are HPF/LPF "off" sent as a 0 Hz filter, which
  the DSP refuses. Built: `setFilter` sends those as type 0 through (`patches/filter-off-through.json`). Next: test on the
  unit (no `set eq failed` at boot; switching a filter off on the DSP page takes effect).

## Bug 5: DPS (Bongiovi) errors (not fixable; cosmetic fix built, FINDINGS 22.3)
- There is no DPS control in the UI, and DPS is compiled out of `libadriver` (`AUDIF_DpsCmd` always fails), so no
  config can enable it. Built: the two `AudioControl` DPS setters return at once (`patches/dps-off.json`).

## Bug 6: screen brightness "not saved" (analysed, FINDINGS 23; no fix built)
- Saving and restoring work; the saved level is rescaled (/2 night, x2 capped 32 day) and re-saved at each day/night switch.
- Candidate fix (libinfomodule, nvm copy with B + sun): keep the user's day level in `panel.DimmerLevel` and derive night
  as level/2 without saving it in `exec_dimmer_state`/`change_dimmer_state`. Needs the owner's choice first.
- First check on the unit: set a level, wait 10 s, power cycle, read `panel.DimmerLevel`/`DimmerState` from a snapshot.

## Wireless Android Auto link quality (HT40 done, FINDINGS 12)
Evidence: FINDINGS 8.5. The AP runs 5 GHz ch149 at **HT20** (802.11n, 72 Mbps PHY).
802.11ac isn't available: the shipped hostapd lacks `CONFIG_IEEE80211AC`, and putting
`ieee80211ac`/`vht_*` keys in the config would stop the AP from starting.
1. **Read-only first:** add `hostapd_cli -p /var/run/hostapd status` and `get_config`
   plus a redacted copy of `/media/flash/nvm/softap.conf` to the diag script. Confirms
   the live config, and whether the nvm copy exists yet.
2. **HT40 (cheap, no reflash):** add `ht_capab=[HT40+][SHORT-GI-20][SHORT-GI-40]` to
   `/media/flash/nvm/softap.conf` via USB script (back up first, undo = restore the
   backup), then reboot. Check hostapd came up (`status` shows `secondary_channel=1`)
   and wireless AA connects. If hostapd rejects it (driver lacks HT40 on 5G), the AP
   is down until the undo runs, so ship the undo on the same stick.
3. **Real 802.11ac (big):** cross-build hostapd 2.10 with `CONFIG_IEEE80211AC=y`
   (+ nl80211/libnl matching the unit), drop it on nvm and `mount --bind` it over
   `/usr/local/bin/hostapd` from the USB script before `networkmanager` starts it (or
   restart the AP), with `ieee80211ac=1`, `vht_oper_chwidth=1`,
   `vht_oper_centr_freq_seg0_idx=155`. Driver already has `rtw_vht_enable=2`.
   Only worth it if HT40 still stutters; AA video at 480p/720p30 needs well under
   20 Mbps.

## Investigations
- Identify `nvm/isp_part.bin` (2.4 MB) and the garbled-name 4,918-byte file in nvm
  (FINDINGS 11.4). Use the snapshot copies on the stick only; touch nothing on the unit.
- Does the shutdown save always run? Loudness/DSP-switch persistence depends on
  `McuCallback::updateSystemPowerState` → `DSPDataSave` before power-cut (5.5). Compare
  the blob before and after a hard power-off.
- Next-day USB capture with the stick left in overnight (new boot_id? flags in logcat?).
- `mcusrv` UART protocol (`libmcusrv.so`): unlocks MCU-side behaviour (RstMemory,
  power).
- MCU firmware is decrypted and first-pass analysed (FINDINGS 17): key light is 3 GPIO bits (no custom colours); RstMemory is a once-per-MCU-reset RAM flag
  cleared on send. Next: hardware capture across an ACC cycle (RstMemory value, unit date), what SoC sends cmd 0x77, then decide on the SoC-side clamp. Read-only; no flashing.

## Tooling to build
1. `tools/usb-diag/`: done (v3: background logcat recorder with `-r2048 -n4`,
   timestamp windows, `window.log`, `changes.txt` diff, seeded `diag/last` baseline).
2. USB **installer/uninstaller** script for nvm overrides (copy lib, `sync`, log, and a
   `remove` mode). Always keep an uninstall path on the same stick.
3. `tools/extract.py`: carve partitions + unsquash (the commands live in FINDINGS 4).
4. `tools/repack.py`: only when option C is needed.
5. ARM toolchain for shims (option B): target `arm-linux-gnueabi`, EABI5, glibc
   (`/lib/ld-linux.so.3`), GCC 4.8.3 ABI, Qt 5.3.2.
