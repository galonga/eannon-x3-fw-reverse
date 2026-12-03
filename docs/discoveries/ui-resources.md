# UI resources and the reskin route
**Status:** analysed offline (2026-12-02). Stage 1 (amber Settings + list highlight) **installed on the unit 2026-12-02 and
working** (both libraries mapped from nvm after a cold boot; FINDINGS 19.1): `patches/reskin-amber.json`, `tools/reskin.py`, `tools/usb-patch/reskin/`, and the USB patcher GUI (v1.2.0,
"Amber Theme" cards; engine `tools/patcher/core/reskin_engine.py`). FINDINGS 19.

## What the UI is made of
- Qt Widgets (no QML, no `.qss` files). Screen 1024x600 (all five stock wallpapers). *parsed*
- **All images are Qt rcc resources compiled into the UI libraries**, stored uncompressed: a 4-byte big-endian
  length, then the raw PNG/JPEG. ~570 PNGs + 5 JPEGs across 19 libs. `spapp/resource/` holds only the boot
  logo. *parsed* (`tools/rcc_extract.py`)
- Colours not in images are inline stylesheet strings and `QColor`s in code, e.g. `rgba(15, 15, 15, 240)`
  panels in `libcomviews`. *strings*
- Stock look: dark panels, flat white line icons, **cyan-blue accent** (selected state, sliders, toggles).
  Home tiles are 130x130 circle icons (`_n` normal, `_d` pressed), clock digits are images. *parsed*
- Layout (positions, sizes, which tiles exist) is in code, not in resources.

## Who owns which images
| Library | Kind | rcc tree | Images | nvm override reaches it? |
| --- | --- | --- | --- | --- |
| `activity/default/libhomelauncher.so` | plugin | `image` | 41 PNG (home tiles, clock digits) + 5 wallpaper JPEGs | **no** (loaded by full path) |
| `activity/libradio.so`, `libbtphone.so`, `libdab.so`, … | plugin | per lib | radio 75, BT phone 65, CarLife 57, … | no |
| `libcomviews.so.1` | shared | `dialogimages`, `tipswidget`, `springframe` | 79 (dialogs, top bar tips) | yes (soname) |
| `libsetupviews.so.1` | shared | `setupres` | 97 (Settings) | yes |
| `libcomdspviews.so.1` | shared | `dspimages` | 68 (DSP page) | yes |
| `libcomeqviews.so.1` | shared | `images` | 26 (EQ) | yes |
| `libfileviews.so.1` | shared | `image` | 81 (media browser) | yes |
| `libwallpaperviews`, `libmediaviews`, `liblogoviews` | shared | 1 each | 1–2 each | yes |

"Yes" is inferred from the soname rule proven for `libinfomodule` and `libapis` (FINDINGS 10, 14); no view
library has been overridden on the unit yet.

## How a plugin's images can still be replaced without a reflash
- Qt 5.3.2 `QResourcePrivate::load` (`qresource.cpp:266`) walks the registered roots from index 0 and takes
  the **first** match; `qRegisterResourceData` appends. So the first library to register a path wins.
- `libcomviews` registers its three trees from `.init_array` (stubs at 0x41e08574/0x41e0859c/0x41e085c4 call
  `qInitResources_*`). *assembly*. Launcher links it directly, so this runs before any plugin is opened.
- So an nvm `libcomviews.so.1` whose resource tree also contains `:/images/home_btn_*.png` and
  `:/wallpaper/wallpaper/wallpaper_N.jpg` should shadow `libhomelauncher`'s copies. *runtime: confirmed for the Settings tile (below)*
- No append needed: `libcomviews`' springframe root (tree file 0x56d46, names +0x292, data +0xf12, ends 0xa688f) already
  has an `/images` directory, and re-encoding its own PNGs losslessly frees 33.5 KB (dialogimages 71 KB, tipswidget
  13.6 KB more). So the tree, names and data are rebuilt in place and only the two `addw r2/r3, r1, #imm` in
  `qInitResources_springframev` (file 0x2e20c/0x2e210) and `qCleanupResources_springframev` (0x2e228/0x2e22c) change.
  `tools/patcher/core/rcc.py`. *parsed*

## Ways to reskin, least risky first
1. **Pick a stock dark wallpaper** (Settings): no change at all.
2. **Swap images in place** in a shared view lib (same path, new PNG no larger than the old one, update the
   length word). Deliver through nvm; undo = delete the file. Good for an amber accent in Settings/DSP/EQ.
3. **Patch inline colour strings** of the same length (e.g. panel `rgba`). Same delivery.
4. **Shadow plugin images** (home, radio, phone) through the `libcomviews` resource tree as above.
5. Layout changes (fewer/larger home tiles) need code changes in plugins, so a reflash (`repack.py`, not
   written yet) or a bind mount from the USB hook before Launcher starts.

## Home screen layout (`libhomelauncher`, `Ui_HomeViewForm::setupUi` @ Ghidra 0x246a4, file 0x146a4)
All geometry is immediate constants in code. *decompiler*
- Status bar: `ComTipsWidget` 1024x64 at the top (from `libcomviews`, so overridable).
- **Clock page:** image digits 72x114 at x=61/137/267/343, y=130 (colon 17x114 at x=229), AM/PM 55x25 at (452,212),
  two 201x51 text labels at y=290 (date, weekday), and a **dock of 5 buttons** at y≈391 (108x108, the middle one
  122x121) with 191x51 labels at y=499.
- **App grid page:** a 1024x427 area at y=112 with **4x2 `SpIconButton`s of 130x130** (x=100/331/563/794,
  y=0/246) and 191x51 labels under each.
- Tile lists in `.data` (file 0x68ea4 and 0x68ec8, NULL-terminated pointers to 12-byte `{id,0,0}` entries).
  `HomeWidgetBase::_app_name` (file 0x129e8, `tbh` table) maps ids to UI strings: 1 Phone, 3 USB, 4 SD, 6 AV In,
  7 Setup, 9 MirrorLink, 0xa Android Auto, 0xb CarPlay, 0xc AirPlay, 0xf Camera, 0x13 Radio, 0x18 Home.
  List 1 (8 entries): 9, 0xc, 1, 3, 4, 0xf, 6, 7. List 2 (5 entries): 0xa, 0xb, one filled at runtime (.bss
  0x68ee8), 0x13, 0x18. That 8 and 5 match the grid and the dock is *inferred*; which list feeds which, and how
  unavailable sources are filtered (`_app_valid`, `updateActivityList`), is not read yet.
- Label colours: text `#ffffff`, disabled `#a4a6a8` (QPalette in setupUi).

## Where the blue accent comes from
- Mostly **images** (slider heads/fills, toggles, selected icons, 40x40-ish highlight PNGs). *parsed*
- In code only a few `QColor::setRgb` constants (scan of all `QColor` calls in libcomviews, libcomwidgets,
  libsetupviews, libcomdspviews, libcomeqviews, libradio). *decompiler*:
  | Colour | Where | Encoding |
  | --- | --- | --- |
  | `#41d4eb` | `libcomwidgets` `styleDelegate::paint` (list item highlight) | `movs r1,#0x41; movs r2,#0xd4; movs r3,#0xeb` at file **0x1fd32** (6 bytes). *assembly* |
  | `#40a1bf` | `libcomviews` `Ui_ComTipsWidget::setupUi`, `Ui_ComDeviceSelectForm::setupUi` | not read |
  | `#81eefc` | `libcomviews` `Ui_ComLoadingForm::setupUi`, `Ui_ComPowerOnForm::setupUi` | not read |
- The DSP and EQ libs use no blue in code: white, grey `#a4a6a8`, red `#ff0000` only.
- Stylesheet colours are few: `rgba(46, 61, 60,255)` (libsetupviews, libfileviews, libbtphone), `#5DCCFF` and
  `#4A708B` (libfileviews).

## Not checked
- Whether any screen loads images from the filesystem at runtime (only `:/` paths were seen).
- QPixmapCache or other caching that could keep stock images.
- Which screens use `styleDelegate` (so where the `#41d4eb` highlight shows).
- Whether the USB hook runs before Launcher opens `libhomelauncher` (it runs after Launcher starts, FINDINGS 19.1).
  `reskin.sh` now logs whether the plugin is mapped. If it isn't yet, a bind mount of a patched plugin from nvm
  could deliver layout changes without a reflash.

## Stage 1 build (2026-12-02)
- `libsetupviews`: 39 of 97 PNGs recoloured (33 lossless, 6 re-encoded as palette PNGs to fit), 55 had no blue, 3 left
  alone on purpose: the key-light colour swatches (blue 0x58b77, cyan 0x68822) and the colour wheel (0x63d42), because
  they show a real colour. Bright blue -> amber (hue of `#ffa000`), mid/dark navy -> neutral graphite. *parsed*
- `libcomwidgets`: list highlight `#41d4eb` -> `#ffa000` (3 immediates). *assembly*
- Untouched on purpose: `rgba(46, 61, 60,255)` stylesheet panels, the code colours in `libcomviews`, the DSP/EQ/home images.

## Home icon shadow test (2026-12-02, **works on the unit**)
- `tools/rcc_tree.py` dumps every rcc root of a library (follows the PC-relative arithmetic before
  `blx qRegisterResourceData`). Across all `spapp` libraries: 636 files, every name hash matches `qt_hash`, and **no path
  is used twice**, so a shadow only hits the plugin it targets. *parsed*
- The home icons (`:/images/home_btn_*_n|d.png`, 108 or 130 px) are pure white with alpha: the disc is alpha 38, the
  glyph 240 (`_n`) or 98 (`_d`). The amber version tints by alpha, so the glyph becomes `#ffa000` and the disc stays.
- Test payload: `libcomviews.so.1` with `home_btn_setup_n.png` and `home_btn_setup_d.png` (the Settings tile) added to
  the springframe root. 3 springframe PNGs re-encoded to make room (pixel-identical, also checked with Pillow); 76 of 79
  stock entries in the library keep their bytes; md5 `1d6fe68e…` with zlib 1.2.12. The rebuilt tree has the same shape
  and hash order as the stock trees `rcc` wrote (its names/data tables are in `.qrc` order, which nothing depends on). *parsed*
- Patcher card "Amber Theme: Home Screen Settings Tile (test)" (v1.3.0, now "Home Screen Icons"); `reskin.sh` installs it as a third library and saves
  `libhomelauncher.so` (read only, source of the icons) to `reskin/stock/`.
- **Result:** installed 2026-12-02 18:38 (unit clock), cold boot 18:40: Launcher pid 711 maps `libcomviews.so.1` from `/media/flash/nvm` (`1d6fe68e…`) while `libhomelauncher.so` stays the stock file; owner reports the home Settings gear is amber. So the first-registered resource wins over the plugin's own copy. *runtime (reskin/log.txt) + owner*

## All home tiles (2026-12-02, built, not yet on the unit; FINDINGS 19.3)
- 22 icons: the `_n`/`_d` pair of airplay, autolink, auxin, bt, btphone, camera, menu, radio, sd, setup, usb. Android
  Auto and CarPlay keep their brand colours; `home_btn_dab_*` is a coloured picture (no white glyph), left alone.
- They need ~45 KB; springframe alone can free 33.5 KB, so they are spread over all three `libcomviews` roots
  (springframe 15, dialogimages 5, tipswidget 2). Qt looks a path up in every registered root, so the root does not
  matter. The three roots' tables are one contiguous block (0x330b8 / 0x517b5 / 0x56d46 .. 0xa688f) that nothing
  else points into (no relocation or stored pointer from outside). *parsed*
- Only plain PNGs are re-encoded (65 of them, pixel-identical); `dialog_loading_animation.apng` keeps its bytes.
- `libcomviews.so.1` `ce5f076813eefc66c3822cd6a1123513` (zlib 1.2.12). The v1.3.0 test still builds `1d6fe68e…`.
- Not done yet: DAB tile, radio/phone plugin images.

## Home clock digits (2026-12-02, built, not yet on the unit; FINDINGS 19.4)
- `:/images/time/home_time_num_0..9.png`, `_colon`, `_am`, `_pm`: white with alpha only. `amber_solid` sets every
  visible pixel to the accent and keeps alpha; palette PNG when smaller (all 13 are, 8.3 KB). Same libcomviews shadow
  (tipswidget root). Optional in the patcher (checkbox on the home icons card), CLI `--clock`.
- `libcomviews.so.1` icons + clock `73de3727cfc390bbe5df3eef79092f96`; clock only `ac4f34cd…`.

## Charcoal wallpapers (2026-12-02, built, not yet on the unit; FINDINGS 19.5)
- The picker's five slots are five path strings in `libinfomodule` (count fixed at 5). Rewriting a string to a file
  path makes that slot load the file; nothing else changes, and every screen that draws the shared background
  (`getBackupPixmap`) follows the chosen wallpaper.
- Slots 3 (pastel gradient) and 4 (colour bokeh) clash with amber, so they become **Charcoal** (`#1e1e20`, vignette to
  ~`#121214`) and **Amber horizon** (same, faint `#ffa000` glow from the bottom edge); 1 (blue feather), 2 (car
  outline) and 5 (dark wave) stay stock. Slot 4 can be the owner's own 1024x600 JPEG/PNG instead (checked, not
  re-encoded). Generated in pure Python (`tools/patcher/core/wallpaper.py`, 4x4 ordered dither against banding),
  ~29 KB and ~99 KB.
- Delivery: part of the `libinfomodule` build (patcher card "Charcoal Wallpapers"); the PNGs ride in
  `x3patch/payload/wallpaper/` with `.md5` files and `patch.sh` installs them into `/media/flash/nvm/wallpaper/`
  before the library, removes files a newer payload lacks, and deletes the folder on uninstall.
- After install: Settings → Wallpaper, pick slot 3 or 4.


## Theme colour chosen per stick (2026-12-03, patcher v1.10.0, host-tested only)
- One accent for all theme stages and the wallpaper glow (`PatchSelection.theme_accent`, GUI row "Theme colour",
  `tools/reskin.py --accent`): presets Amber `ffa000` (default, the one on the unit), Orange `ff6d00`, Red `e53935`,
  Green `43a047`, Teal `00bfa5`, Blue `2979ff`, Violet `9c6ade`, White `e0e0e0`, or any `rrggbb` with HSV value >= 0.45.
- Settings images: hue from the accent as before; saturation times the accent's, brightness times
  `0.55 + 0.45 * saturation`, so White gives mid-grey buttons whose white glyphs stay readable. Both factors are 1 for amber.
- Home icons: other hues compress worse than amber; with icons + clock the RGBA set no longer fits libcomviews' three
  roots (Teal, Red: "no room"). The shadow then uses indexed PNGs for the glyph tiles (exact palette, <= 221 colours,
  ~7 KB smaller in total). Amber still fits as RGBA, so its build stays `73de3727…`.
- Amber builds are byte-identical to v1.9.1 (`a8a4c10f…`, `82da33e0…`, `73de3727…`, wallpapers `7ece58c3…` / `bed992e3…`),
  checked against the stock libraries in `fw/fs`. All eight presets and `80c0ff` build with no "too-big" image.
- The stick scripts need no change: they accept any build through its `.md5` sidecar.
- **Not verified:** any colour other than amber on the unit.
