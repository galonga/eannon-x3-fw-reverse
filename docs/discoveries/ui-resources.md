# UI resources and the reskin route
**Status:** analysed offline (2026-12-02); nothing built or run on the unit. FINDINGS 19.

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
  `:/wallpaper/wallpaper/wallpaper_N.jpg` should shadow `libhomelauncher`'s copies. *inferred, untested*
- Doing that means rebuilding one rcc tree (tree + names + data) into an appended blob and repointing the
  three pointers in its `qInitResources_*`, the same append-and-repoint method `strtab.py` uses for strings.

## Ways to reskin, least risky first
1. **Pick a stock dark wallpaper** (Settings): no change at all.
2. **Swap images in place** in a shared view lib (same path, new PNG no larger than the old one, update the
   length word). Deliver through nvm; undo = delete the file. Good for an amber accent in Settings/DSP/EQ.
3. **Patch inline colour strings** of the same length (e.g. panel `rgba`). Same delivery.
4. **Shadow plugin images** (home, radio, phone) through the `libcomviews` resource tree as above.
5. Layout changes (fewer/larger home tiles) need code changes in plugins, so a reflash (`repack.py`, not
   written yet) or a bind mount from the USB hook before Launcher starts.

## Not checked
- Whether any screen loads images from the filesystem at runtime (only `:/` paths were seen).
- Where the blue accent comes from in code-drawn widgets (`SpMaskBackground::setPainterColor` callers).
- QPixmapCache or other caching that could keep stock images.
- The home screen's layout code (`HomeWidget`), so how many tiles there are and whether they can be hidden.
