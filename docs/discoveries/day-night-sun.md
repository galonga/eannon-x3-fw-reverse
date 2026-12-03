# Day/night by sunrise & sunset ("sun only")
**Status:** built and host-tested; installed 2026-12-02 (Berlin, B + strings + sun, no patch C, `f1cc408d…`), loaded from nvm. Night was set at the 18:40 snapshots as expected, but it was already night before, so no switch has been observed yet (FINDINGS 20). Owner's request: tie day/night to real
daylight; the location should come from the unit if possible, else from a country/place choice. FINDINGS 20.
Builder: USB patcher card "Day / Night by Sunrise & Sunset" (v1.4.0), CLI `tools/sun_daynight.py`; code
`tools/patcher/asm/sun_cave.S` -> `tools/patcher/core/sun_cave.py`, tables `tools/patcher/core/sun.py`.

## Can the unit find its location? No.
- `init.rc` defines `gpsserver` (`/usr/local/bin/gps_server -r`), `gpsmain`, `locserver` and a `gps_start` trigger that
  loads `/usr/local/drivers/gps.ko`, but nothing fires `gps_start`, and `gps_server`, `gps_main`, `location_server` and
  `gps.ko` are **not in the image** (`/usr/local` is `spsdk`; its `bin` and `drivers` have no gps file). *parsed*
- The NMEA strings (`GPRMC` etc.) are in the iAP2 configs and `libnmea`: that is the accessory *sending* location to an
  iPhone, not receiving one. *strings*
- The phone does not give a location either: CarPlay's iAP2 `deviceTimeUpdate` (time zone only) is just logged, Android
  Auto has no time/location channel, Bluetooth HFP gives only the phone's local time (`auto-dst-region.md` 5). No
  internet on the unit (it is the Wi-Fi AP).
- So the place is chosen in the patcher: a list of ~90 cities (each with winter UTC offset and summer-time rule), or
  latitude/longitude/offset typed in. The default is a city whose offset matches the PC's (offline guess, nothing sent
  anywhere).

## Clock
The MCU RTC holds local wall time; the SoC has no `TZ`, so `QDateTime::currentDateTime().toTime_t()` is local wall time
counted as if UTC (`auto-dst-region.md` 2). The unit has no summer time, so the table follows whatever the owner does: the
"I set the car clock to summer time" option (default on) shifts the summer part of the table by an hour. Summer-time
boundaries are placed on their average date (e.g. EU 28 Mar / 28 Oct), so in up to 3-4 days a year around a change the
switch is an hour off.

## How it works on the unit
- **Heartbeat:** `KeyTimer::handleTimeout` (libinfomodule 0x41ef83b4) runs on a 50 ms `QTimer` (`QTimer::start(0x32)` in
  `KeyTimer::KeyTimer` 0x41ef8316) for keys/wheel/IR, always. Its epilogue `add sp,#0xc; pop {r4,r5,pc}` (0x41ef8436, also
  the `cbz` target at 0x41ef842e) becomes `b.w sun_tick`. *assembly*
- **sun_tick** counts 200 ticks (~10 s), then **sun_check**: wall-clock seconds via `currentDateTime`/`toTime_t`/
  `~QDateTime` (PLT 0x41ee4344 / 0x41ee5ad8 / 0x41ee4048, GOT slots decoded and matched to `objdump -R`), skip if before
  2023 (clock not set yet: after an MCU reset the SoC starts at 2022-01-01, FINDINGS 18), day index =
  `((days*4+2) mod 1461)/4` (leap-year numbering, at most a day off in common years), minute of day, then night =
  `minute < sunrise || minute >= sunset` from the table. No divide instruction: reciprocal multiplies, each checked
  exhaustively over its whole input range. *host check*
- **Switching** calls `McuCallback::updateSystemILLActivation(want)` (0x41ef35d0), i.e. exactly what a headlight change
  does: `exec_dimmer_state(0xa6/0xa5)`, `send_mcu_ill`, key light, and the CarPlay/Android Auto night signals when one is in
  front (FINDINGS 15.2). `this` is not used by the function body; the cave passes `*McuCallback::mcuCallback` via its GOT
  slot 0x41f39554 anyway. *decompiler*
- **Only on change:** it switches when the wanted state changes, so a tap on the backlight icon holds until the next
  sunrise/sunset. For the first 6 checks after start (~1 min) it always applies, because the boot code
  (`loadSystemSettings` tail) may set night from the live ILL.
- **Headlights ignored ("sun only", owner's choice):** the first instruction of `updateSystemILLActivation`
  (`push.w {r4-r11,lr}`) becomes `b.w ill_filter`; real ILL events return at once; only sun_check's own call runs the
  original body. Since v1.9.1 it is recognised by its return address (`lr == ret_ill|1`), not by a shared `from_sun`
  byte, so an MCU event on another thread during the sun's call is still dropped (the installed `f1cc408d…` build
  still uses the byte). Note this also stops the headlight edge from re-sending the key-light colour.
- **Where:** code (228 bytes; 244 before v1.9.1) at 0x41ef1d44, after patch C's 24-byte cave, in the MCU-reset branch patch B makes dead
  (0x41ef1d2c..0x41ef1f24, 480 bytes; no branch from outside lands inside it). So it **needs patch B**; patch C is optional.
  State (flags, tick, boot counter) and the 366 x (sunrise, sunset) table (1472 bytes) are appended to the RW segment
  after `.bss`, the same way the language strings are (shared helper `_rw_append`).

## What a test on the unit should show
1. After install and a cold boot, during the day: day mode, also with the headlights on.
2. Leave it on (or come back) across sunset: night within ~10 s of the table's sunset minute; CarPlay/AA maps go dark if
   in front. The `DimmerState`/`DimmerLevel` keys in the diag snapshot (`daynight_keys.txt`) follow (true/16 at night).
3. Tap the backlight icon: it stays as tapped until the next sunrise/sunset.
4. Headlights on/off by day: nothing changes.
If nothing ever switches, the likely cause is that the stock copy of `libinfomodule` owns the `KeyTimer` (both copies are
mapped, `nvm-library-override.md`); then the hook needs another anchor.

## Not checked
- Which thread runs `KeyTimer`; the real ILL callback already comes from the MCU callback path, so calling the same
  function from the timer is assumed equally safe. *inferred*
- Whether CarPlay/Android Auto pick up night mode when connected after sunset (stock has the same edge-only limit).
- X3_20250812: not ported (addresses differ); the patcher refuses the card for it.
