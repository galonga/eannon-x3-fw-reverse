# Audio fixes: EQ User curve, filter off, DPS
**Status:** all three built and host-tested (patcher v1.9.0, card "Audio Fixes"); **not on the unit**. FINDINGS 22.
Code: `tools/patcher/core/eq_user.py` + cave `tools/patcher/asm/eq_user_cave.S` (EQ), `tools/patcher/core/apis.py`
(filter, DPS; shares `libapis.so.1` with the shuffle fix). Tests: `tools/patcher/tests/test_audio_fixes.py`.
Patch descriptions: `patches/eq-user-curve.json`, `patches/filter-off-through.json`, `patches/dps-off.json`.

## 1. EQ User curve lost after choosing a preset (ROADMAP Bug 3, FINDINGS 5.4)
**How stock works** *(assembly unless noted)*
- Two EQ views, same pattern: `ComEqView` (`libcomeqviews.so.1.0.0`, built by `SetupEqViewUI`/`ComEqViewUI`) and
  `DspEQView` (`libcomdspviews.so.1.0.0`, the DSP page's EQ tab). Both are soname-loaded, not prelinked (vaddr = file
  offset). Each keeps one curve per mode in a `QMap` (presets from `AudioControl::getEqGain(i)`, mode 7 = User read by
  `readEqSetting`) and saves **one** list, `audio.EQ.custom` (`SetupStrIdConst::setupAEQCustom`), from `saveEqSetting`.
- Choosing a preset saves the preset's curve to `audio.EQ.custom` (`ComEqView::btnEqRelseaseSlot` 0xacb6,
  `DspEQView::switchCurMode` 0x116f8). Moving a slider switches to User first, then saves (`updateEqDataSlot`).
- At boot `SetupModule::exeSetupEq` (`libsetupmodule.so` 0xa9d4) reads `audio.EQ.custom` (key GOT 0x198f0 at 0xaa1c,
  `readSettingData` 0xaa6e) and calls `AudioControl::setEqGain` (0xabba) with it, whatever the mode. So
  `audio.EQ.custom` is really "the current curve", and saving presets there is what makes a preset survive a restart.
- The DSP EQ page is created only when it is first opened (page switch case 1: `operator new(0x50)`, `DspEQView` ctor;
  *decompiler*), so the view cannot re-apply the preset at boot. Just not saving presets (the old ROADMAP idea) would
  make the DSP get the User curve after a restart while the screen says "Rock".
- The bug: `readEqSetting` fills User from the same key, so after a restart with a preset selected, User = that preset.

**Fix** (both libraries, same cave, 212 bytes in the zero padding after the text segment; PT_LOAD[0] grows over it):
| Site | ComEqView | DspEQView | Change |
| --- | --- | --- | --- |
| `saveEqSetting` entry | 0x8f4c | 0x1122c | `push.w {r4-r10,lr}` -> `b.w save_hook` |
| key load in `saveEqSetting` | 0x8fd8 | 0x112b8 | `ldr r3,[pc]; ldr r0,[r7,r3]` -> `ldr r0,[sp,#0x30]; nop` (key passed in) |
| `saveEqSetting` return | 0x8ff4 | 0x112d4 | `pop.w {r4-r10,pc}` -> `pop.w {r2,r3,r4-r10,pc}` |
| key load in `readEqSetting` | 0xa4c8 | 0x11352 | -> `nop; nop` (key comes in r1, untouched before) |
| User read (`initData`/`initEQData`) | 0xa94c | 0x1169c | `blx readEqSetting@plt` -> `bl read_user` |
| Reset (`resetEqDataDefault`) | 0xac8e | 0x11b0a | `blx readEqSetting@plt` -> `bl read_reset` |
| cave | 0x23848 | 0x6fd2c | `eq_user_cave.S` |

- `save_hook`: in mode 7 (view `+0x30` / `+0x48`) it also saves the list as `audio.EQ.user`, then always saves
  `audio.EQ.custom` as stock. The new key is a static `QString` in the cave (ref -1, like `QStringLiteral`).
- `read_user`: User = `audio.EQ.user` if that key exists (`DataSaveControl::readSettingData`, type != Invalid), else
  `audio.EQ.custom` (stock; also the first start after installing).
- `read_reset`: as stock, Reset makes User the reset curve; it also stores it as `audio.EQ.user`.
- Results: libcomeqviews `785465922b4f8f09a923ca53893ae00d`, libcomdspviews `acd5c007b1ec6c3203a3b0520e2bd673`,
  same sizes, 199 bytes each. *parsed (tests)*
- **Limits:** a User curve already overwritten before installing cannot come back. If an exception were thrown inside
  `saveEqSetting`, its unwind entry no longer matches the changed push (only `bad_alloc` could do that).

## 2. High-/low-pass "off" never reaches the DSP (ROADMAP Bug 4, FINDINGS 5.9)
- The `APP_CMD_SET_EQ_ext 20band` garbage (fc 6, q -1.79e36, gain nan) is the unused bands: every builder first marks all
  20 bands type 6 and fills only its own (EQ bands 0-15 in `libapis` `initEqSystemVal16`/`initEqValue16`, VBass band 16
  in `libinfomodule`, filter band 18/19 in `AudioControl::setFilter`). Sends with that garbage succeed, so the DSP ignores
  type-6 bands. *assembly (subagent read of libadriver/libasclient) + runtime*
- The **8 `set eq failed`** at every boot (all three 2026-12-02 captures) are 4 channels x (HPF type 5 band 19,
  LPF type 4 band 18) with fc 0. *runtime*. They come from `SpeakerExec::onOffFilterSetting` (`libinfomodule`
  0x41efa604): when a filter's on/off byte is 0 (`cbz` 0x41efa620 / 0x41efa646) it keeps the filter type and stores
  fc 0 (`strh` 0x41efa650), then `AUDIF_Set_Filter` 0x41efa59c -> `SpeakerExec::AUDIF_AppCmd(1)` 0x41efa38c ->
  `AudioControl::setFilter` (call at 0x41efa3cc). *assembly*. The DSP refuses an HPF/LPF at 0 Hz, so "off" is not applied.
- **Fix (`libapis`):** in `setFilter` (0x41d4589c), the band is chosen from the type (r1: 1 -> band 19 type 5,
  0 -> band 18 type 4, else type 0 "through", fc 0). At 0x41d4591e `ldrsh.w r2,[r5]` -> `bl 0x41dbbb44`; there
  (12 bytes after the text segment) the load is redone and, if fc (`AudioFilter_t +0x10`) is 0, r1 = 2, so the stock
  code writes type 0 with fc 0 to the same band. Type 0 sends succeed in the captures. *assembly + runtime*
- **Not verified:** that the DSP takes type 0 on band 19 as "off" (only band 18 type 0 is seen succeeding); whether
  switching a filter off on the DSP page at runtime takes this path (it calls `setFilter` too, so it is covered either
  way). First check on the unit: no `set eq failed` at boot.

## 3. DPS (Bongiovi) (ROADMAP Bug 5)
- There is no DPS control in the UI: no "DPS"/"Bongiovi" string in the UI tables or `libcomdspviews` resources; the
  VBass page's on/off drives `exec_dspSwitch(0xaa)` (VBass). *strings/assembly*
- DPS is compiled out: `libadriver.so.2.9.0` `AUDIF_DpsCmd` 0x1dcd0 logs "plz check dps is enabled in DSP" and returns
  -16 without checking anything (0x1dd64, 0x1dd70). No config can enable it. *assembly*
- The calls come from `SetupModule::exeBongiovi` at boot (`setDpsEnable` 0x8b24, `setDpsUserGain` 0x8c02) and from the
  VBass page's `setDefault` -> `exeDpsSetting` (which also saves `setupDpsState`, default true in `libsysset`).
  Both ignore the result. *assembly*
- **Fix (`libapis`):** `AudioControl::setDpsEnable` 0x41d454c0 and `setDpsUserGain` 0x41d45760 start with `bx lr; nop`.
  Only removes the IPC round trips and error lines; nothing audible.

## Delivery and undo
All through `tools/usb-patch/reskin/reskin.sh` (nvm overrides; stock md5, size check, temp copy + verify, `uninstall`).
`libapis.so.1` with shuffle + filter + DPS: `9f6fd3478870939003b21b2fe69cab5e`; filter + DPS only:
`65e834055ea0920b53b7c29b50412467`; shuffle only stays `0db20b42…`. Still conflicts with `guideline.sh` (same file).
The EQ libraries are new nvm overrides (not yet proven on the unit, but loaded by soname like `libsetupviews`).
