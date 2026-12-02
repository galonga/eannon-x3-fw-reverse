# Shuffle play is not random
**Status:** cause found, fix built and host-tested (patcher v1.8.0, card "Random Shuffle Play"); **not on the unit**.
Owner's report (2026-12-02): "shuffle play is not really random". FINDINGS 21.
Code: `tools/patcher/core/shuffle.py`, cave `tools/patcher/asm/shuffle_cave.S` -> `tools/patcher/core/shuffle_cave.py`,
tests `tools/patcher/tests/test_shuffle.py`. Patch description: `patches/shuffle-random.json`.

## Where shuffle lives
The music player's order comes from `MediaPlaylistNavigatorPrivate` in `spapp/lib/libapis.so.1.0.0` (prelinked at
0x41d10000, file offset = vaddr - 0x41d10000). *assembly*
- `updatePlayingInfo(bool)` 0x41d4dc84 calls `updateShuffle(bool)` 0x41d4d8f8 only when the playback mode
  (`this+0x10`) is 3, shuffle. It is reached with `true` from `MediaPlaylistNavigator::setPlaybackMode` (call at
  0x41d4dfb8) and from `_mediaCountChanged` 0x41d4dca0, and with `false` from `updateCurrentPos` 0x41d4dca8 (both
  tail-call the PLT stub at 0x41d351a8, `bx pc; nop` into the `updatePlayingInfo` stub 0x41d351ac). *assembly*
- So a new order is drawn when shuffle is switched on and when the list's song count changes; a track change keeps it.
- `nextItemPos` 0x41d4cb8c / `previousItemPos` 0x41d4cfba walk the shuffled list (`this+0x18`, a `QList<int>`) from
  the current position (`this+0x20`). *assembly*

## What is wrong (stock)
1. **Never seeded.** `updateShuffle` draws with `qrand()` (PLT 0x41d36428). No `qsrand`/`srand` import exists in
   `Launcher` or any `spapp` library (only QtNetwork seeds its own thread). *parsed (dynamic symbols)*. Qt documents an
   unseeded `qrand()` as seeded with 1, so the draws repeat after every start. *inferred*: other `qrand()` callers in the
   same thread could shift the sequence; not checked at runtime.
2. **Only 80 songs are shuffled.** `n = min(getCountPerPage(), mediaCount())`, and `LoadPlaylist::getCountPerPage`
   0x41d4e41a is `movs r0,#0x50`. `nextItemPos`/`previousItemPos` treat the list as pages of 80: one permutation of 0..79
   is applied inside every block of 80 songs, and the blocks play one after another in folder order. *assembly*
   With more than 80 songs this is what "not random" sounds like: the same songs keep coming in the same neighbourhood.
3. **Slow by design.** The draw loop removes `qrand() % size` from a local list and appends it (`QListData::remove`,
   O(n) each, so O(n^2)), which is probably why it was capped at a page. *assembly*

## The fix (`libapis.so.1`, same size, 157 bytes change)
| Site (vaddr) | Stock | Patched | Why |
| --- | --- | --- | --- |
| 0x41d4cdb8, 0x41d4d18e, 0x41d4d93a, 0x41d4db4e, 0x41d4db62 | `blx getCountPerPage` (PLT 0x41d35a24) | `blx mediaCount` (PLT 0x41d372bc) | the page is the whole list: `updateShuffle` shuffles all songs, next/previous take their existing single-page path (`count <= perPage`, 0x41d4cdbe) |
| 0x41d4d96a | `mov r0, r5` (`2846`) | `mov r0, r6` (`3046`) | the fill loop appends 0..n-1 straight into `this+0x18` |
| 0x41d4d97a..0x41d4da06 (0x8c bytes) | the draw loop | `mov r0,r6; bl shuffle; b.w 0x41d4da06` + `shuffle` + NOPs | in-place Fisher-Yates over the list's ints |
| 0x41d4da5a | `movs r3,#1` (`0123`) | `b 0x41d4db0c` (`57e0`) | skips the `qDebug()` of the whole list (it printed 80 ints, now it would be thousands); 0x41d4db0c destroys the (empty) local list as before |

`shuffle` (`shuffle_cave.S`): xorshift32 seeded from `QTime::currentTime()` (PLT 0x41d34fc0; `QTime` is one int, ms since
midnight, returned in r0, as at the existing call 0x41d474ac) XOR the list's heap address, times 0x9e3779b1, OR 1; then
for i = n-1..1: j = (x*(i+1)) >> 32, swap a[i], a[j]. No writable state, so nothing is appended to the RW segment
(its `.bss` is 0x1e260 bytes, too much to move). It runs once per rebuild; 5 000 songs take ~5 000 iterations.

Registers after `b.w 0x41d4da06` are what the stock code expects there: r4 = this, r6 = &list, r7 = n, r8 = count
(the cave saves r4-r6). The code after it (`this+0x1c` page base = index - index % n, `this+0x20` = position of the
current song in the list) works unchanged with n = count. *assembly*

## Checks (host)
- Build: stock md5 `6f02e18a787acf3ce0e5afda3b7bfec5` -> `0db20b428ce8d1dbf27a9d994b0d5679`, 719 728 bytes; every
  changed byte is at one of the sites above; all five calls decode to `mediaCount`, the cave's call to `QTime::currentTime`.
  *parsed (tests)*
- The cave's machine code is run by a small Thumb-2 interpreter in the tests (only the encodings it uses) and gives
  exactly the Python model's permutation, with callee-saved registers and stack restored. The model is a permutation for
  n = 0..5000, differs for different times, and passes a chi-square test for uniform positions. *host check*

## Delivery and undo
`/media/flash/nvm/libapis.so.1` through the nvm override, installed by `tools/usb-patch/reskin/reskin.sh` (it has the
stock md5, size check, temp copy + verify, and `uninstall`). The `libapis` override is proven on the unit: the
reverse-guideline test (2026-10-26, `reverse-camera-guide-lines.md`) had Launcher map only the nvm copy and the UI start
normally. *runtime*. The latest snapshot (2026-12-02) lists no `libapis.so.1` in nvm. *runtime*

Conflict: the guideline test script `tools/usb-patch/guideline/guideline.sh` installs the same file. Using both overwrites
one with the other (each saves the existing nvm copy to its stick first). Combine the two changes in one build if both
are wanted.

## Not verified
- On the unit at all: that shuffle sounds random, that next/previous behave, how long a rebuild takes with a large USB.
- That nothing else in `libapis` relies on the 80-entry page while shuffle is on (all five `getCountPerPage` calls in the
  library are in the navigator and are patched; callers in other libraries are not changed).
- That `_mediaCountChanged` fires once per scan rather than per song; each call reshuffles (stock did too).
