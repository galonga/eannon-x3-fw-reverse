# Eanon X3 USB Patcher (GUI)

A friendly, step-by-step desktop app for preparing Eanon X3 (`X3_20250718` and `X3_20250812` / Aug 12 2025) patch, diagnostic, and recovery USB sticks — **no Python, command line, or coding needed**.

## For Windows Users (Standalone `.exe`)

1. Download **`EanonX3-Patcher-Windows-x64.exe`** from the GitHub **Releases** page (or from the **Build Eanon X3 Patcher** GitHub Actions artifact).
   > **Note:** Because the executable is not code-signed, Windows SmartScreen may show *"Windows protected your PC"*. Click **More info → Run anyway** (or build it yourself from source below).
2. Plug a **FAT32 (MBR)** USB flash drive into your PC.
3. Double-click `EanonX3-Patcher-Windows-x64.exe` and follow the 4 steps:
   - **Step 1 — USB & Firmware:** Pick your USB drive, then either:
     - Select your `X3_20250718.zip` / `ISPBOOOT.BIN` file (extracted automatically — no extra tools required), **OR**
     - Click **Prepare Read-Only Car Stick** if you don't have the firmware file (plug into your car for ~60 s, bring it back to your PC, and the app automatically reads your unit's stock library and logs).
   - **Step 2 — Select Patches:** Toggle the fixes you want:
     - **Emperor / DSP Restore Fix (Patch B)** — keeps DSP/Emperor settings after cold boots & MCU resets.
     - **Day / Night Follows Headlights (Patch C)** — stops the screen from starting stuck in dim night mode (requires Patch B).
     - **UI Language & Translation Fixes** — fixes broken/untranslated labels across 20 languages.
     - **Wi-Fi 40 MHz (`wifi40`)** — upgrades the 5 GHz wireless AA/CarPlay AP to HT40, with automatic self-undo if Wi-Fi doesn't start.
     - **Theme colour** *(v1.10.0+)* — one colour for the four theme items below and the wallpaper glow, chosen when the stick is made: Amber (default, the one tested on a unit), Orange, Red, Green, Teal, Blue, Violet, White, or any `rrggbb` (too-dark colours are refused). To switch colours later, make a new stick with the same cards ticked; the unit gets the new libraries.
     - **Colour Theme: Settings Screens** *(experimental, X3_20250718 only, works on one unit)* — recolours the blue accents in Settings to the theme colour and the steel-blue panels to graphite (`libsetupviews.so.1` nvm override). Needs the firmware ZIP / `ISPBOOOT.BIN`, or a read-only car stick that has been plugged in once (it copies the stock UI libraries to `reskin/stock/`).
     - **Colour Theme: List Highlight** *(experimental, works on one unit)* — the theme colour instead of cyan for selected list rows (`libcomwidgets.so.1`, 3 bytes). The Launcher loads this library, so add it only after the Settings theme worked.
     - **Colour Theme: Home Screen Icons** *(experimental; amber works on one unit)* — symbols in the theme colour on all white home tiles (Android Auto and CarPlay keep their brand colours, the DAB picture is left alone). The home plugin can't be overridden from nvm, so the icons are added to `libcomviews.so.1`'s resources, which the Launcher registers first. A checkbox on the card also colours the home clock digits. Colours other than amber need slightly more room and are stored as indexed PNGs (same pixels). Needs the firmware ZIP / `ISPBOOOT.BIN`, or a car stick plugged in once with this version (it also saves `libcomviews` and `libhomelauncher.so`).
     - **Charcoal Wallpapers** *(experimental, works on one unit, X3_20250718 only)* — replaces the two colourful wallpapers in the picker (slots 3 and 4) with *Charcoal* and a horizon glow in the theme colour (*Amber horizon* by default), or puts your own exactly-1024×600 JPEG/PNG in slot 4. Built into `libinfomodule.so` (keep your other library patches ticked); the images are installed to `/media/flash/nvm/wallpaper` and removed again by the Undo stick. Pick it afterwards in Settings → Wallpaper.
     - **Random Shuffle Play** *(experimental, untested, X3_20250718 only)* — stock shuffle is never seeded (same order after every start) and only mixes songs inside blocks of 80 that play one after another. This shuffles the whole list in a new order each time shuffle is switched on or the song list changes (`libapis.so.1` nvm override, installed by the same `reskin/` script; the Launcher loads it, so keep an Uninstall stick handy). Needs the firmware ZIP / `ISPBOOOT.BIN`, or a car stick plugged in once with this version (it saves `libapis.so.1.0.0` to `reskin/stock/`). Don't combine with the separate reverse-guideline test script, which replaces the same file.
     - **Audio Fixes** *(experimental, untested, X3_20250718 only)* — three ticks: keep the EQ User curve when a preset is chosen (stored separately as `audio.EQ.user`; `libcomeqviews.so.1` + `libcomdspviews.so.1`), send a high-/low-pass "off" as *through* (stock sends a 0 Hz filter the DSP refuses: the 8 `set eq failed` at every boot), and skip the DPS/Bongiovi calls (DPS is not in this audio driver; there is no DPS control in the UI). The last two go into the same `libapis.so.1` as Random Shuffle Play. Same `reskin/` script and stock-library needs as above.
     - **Day / Night by Sunrise & Sunset** *(experimental, untested, X3_20250718 only, requires Patch B)* — switches day/night at the real sunrise and sunset for a place you pick (city list, or latitude/longitude/UTC offset; the unit has no GPS, so it can't find its location itself). Headlights no longer switch day/night; a tap on the backlight icon holds until the next sunrise or sunset. The car clock must be set correctly; tick *I set the car clock to summer time* to match what you do.
     - **Diagnostics & Logging** — automatically saves redacted logs to `diag/` (with an optional deep hardware/input capture toggle for developers; for random reboot reports, leave it off and just export the normal logs).
   - **Step 3 — Car Guide & Status:** Follow the numbered in-car checklist, then plug the stick back into your PC and click **Inspect USB Stick Now** or **Export Safe Diagnostics (.zip)** to share privacy-scrubbed logs on GitHub.
   - **Step 4 — Undo / Restore:** uninstall/recovery stick with one checkbox per removable file group: library patches in `libinfomodule.so` (B, C, sun, UI strings, wallpapers; one file, so they go together), Wi-Fi 40 MHz, colour theme (Settings, highlight, home icons and clock), shuffle + DSP filter + DPS fixes (`libapis.so.1`; a guideline copy is left alone) and the EQ User curve (both EQ libraries).

## Safety Guarantees

- Stock firmware on `/application` is **never modified**. Library patches live in `/media/flash/nvm` and can be removed at any time.
- Every stock binary is MD5-verified against supported builds (`f00b52a739bb333307ee9a841bd02369` for `X3_20250718`, `6a5ce057b32f19576dfd8b60645d3923` for `X3_20250812`) before patching, and `x3patch/patch.sh` enforces a matching `libinfomodule.so.stock_md5` on the unit; unsupported firmware versions are refused safely.
- All shell scripts and mode files are written with Unix LF (`\n`) line endings so they work reliably from Windows.
- **Export Safe Diagnostics (.zip)** excludes raw `nvm/*.ini` backups and binary `.so` files, and redacts Wi-Fi passphrases, SSIDs, device names, serials, and MAC suffixes.

## Running or Building from Source (Windows / macOS / Linux)

Requires Python 3.10+ with `tkinter` support (included by default in official Windows Python installers).

```bash
pip install -r tools/patcher/requirements.txt
python tools/patcher/main.py
```

### Build the Windows `.exe` locally

```bash
pip install -r tools/patcher/requirements-build.txt
pyinstaller --clean --noconfirm tools/patcher/x3_patcher.spec
# Output: dist/EanonX3-Patcher.exe
```

### Run tests

```bash
python3 -m unittest discover -s tools/patcher/tests -v
```
