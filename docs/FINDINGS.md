# Eanon X3: firmware reverse-engineering notes

Running notes for patching bugs on the Eanon X3 head unit. Every claim carries a
coordinate (file offset, path, symbol) and how it's known:
*parsed* (read straight from headers/scripts), *strings*, *decompiler*, *runtime*,
or *inferred* (not yet verified).

---

## 1. Artifacts

| File | Source zip | Size | md5 | sha256 |
| --- | --- | --- | --- | --- |
| `ISPBOOOT.BIN` (SoC: bootloaders, Linux, rootfs, apps) | `X3_20250718.zip` | 77,327,360 | `b9c48d3650af355044d220f8dd546a0a` | `93d14858f2d967b21c5e8e5e683a65c16e2afbcb03bb1afb39a146d5153cf1e2` |
| `mcu8368u.bin` (MCU) | `X3-series MCU_240723.zip` | 397,824 | `6315701990346bab524a6b1c47ab772d` | `a0f888ee32c750aa6188a1be33c6c2fa1e42801330dcc709ff6d622f24a7508b` |

---

## 2. Main SoC: `ISPBOOOT.BIN`

### 2.1 Identification
- **SoC:** Sunplus SPHE8368-U, codename "Gemini". *strings*: uImage names
  `uboot_gemini_evb0716_2053`, `ecos_gemini_disc_0716_2053`; `appinfo.rc`
  `SP_CONFIG_MODEL_PLATFORM_CFG 4RlsCode_8368_U_demov1.4_openall_cfg`.
- **Build:** `version_info` partition (*parsed*):
  ```
  CustomerVersion="sunplus_demoboard_v1.4"
  SdkPublishVersion="55.0.6.0.4.0.0.0"
  GEMINI_BUILD_TIME="2025/07/16_20:53"
  ```
  So this is close to the Sunplus reference demo-board SDK, lightly customised.
- **CPU / OS:** 32-bit ARM (EABI5), Linux `4.9.217` (uImage name). There's also an
  **eCos** image for the disc/servo side.
- **Userland:** Android-style `init` (`init.rc`, services, properties), Binder IPC
  (`servicemanager`, `android::Parcel` in symbols), Qt UI, BusyBox.
- **Binaries are stripped.** Shared libraries still export C++ dynamic symbols
  (e.g. `libmcusrv.so` has 715 defined dynamic symbols), so class and method names
  are recoverable. Executables have no symbols.

### 2.2 Container format
- Byte 0: `XBUT` magic, the Sunplus **xBoot** header. The ISP banner
  `+++xBoot Jun  9 2022 17:23:56` and an `XB>` debug-monitor prompt follow.
- The image flashes itself from SD/USB. U-Boot runs an **ISP script** stored as
  uImage type 6 (script) at file offset **0x4937800** (`ISP script for
  ISPBOOOT.BIN`, 0xacc5 bytes). A second script is at **0x4942800** (0x74e9 bytes,
  probably the "update" variant; *inferred*, not yet diffed).
- Script commands follow the pattern
  `fatload … /ISPBOOOT.BIN <size> <file_offset>` → `nand write …` →
  `mtdparts add nand0 … <name>`, which gives the partition map below.

### 2.3 Partition map (*parsed* from the ISP script)

| Partition | File offset | Size in image | Contents |
| --- | --- | --- | --- |
| xboot1 | 0x104000 | 0x5000 | xBoot |
| uboot1 | 0x109000 | 0x65400 | U-Boot (uImage, load 0xf00040) |
| uboot2 | 0x16e400 | 0x65400 | U-Boot backup |
| ecos | 0x1d3800 | 0x285400 | eCos (uImage, load 0x3d00000) |
| kernel | 0x458c00 | 0x3e9400 | Linux 4.9.217 (uImage, load 0x408000) |
| rootfs. | 0x842000 | 0x217000 | SquashFS 4.0, LZO, 32K blocks, 500 inodes |
| opt. | 0xa59000 | 0x3e000 | SquashFS: just `libstdc++.so.6.0.19` |
| spsdk. | 0xa97000 | 0x2ce9000 | SquashFS: Sunplus SDK (851 inodes) |
| spapp. | 0x3780000 | 0x7a6000 | SquashFS: apps/UI (142 inodes) |
| pq | 0x3f26000 | 0x6800 | picture-quality tables (`fe494d47…` header) |
| logo | 0x3f2c800 | 0x258400 | boot logo (`PART` header) |
| tcon | 0x4184c00 | 0xb400 | LCD timing controller config |
| iop_car | 0x4190000 | 0x2800 | IOP (I/O processor) firmware |
| runtime_cfg | 0x4192800 | 0x3c00 | runtime config (`PART` header) |
| vi | 0x4196400 | 0x400 | |
| isp_logo | 0x4196800 | 0x546800 | logo shown while flashing |
| vendordata | 0x46dd000 | 0x800 | all zeros in this image |
| pat_logo | 0x46dd800 | 0x259400 | |
| version_info | 0x4936c00 | 0x400 | text, see 2.1 |
| vd_restore | 0x4937000 | 0x800 | |

The script also creates `env`, `env_redund`, `nvm`, `anm_logo` on NAND. Those
aren't carved from the image.

### 2.4 Flash integrity checks (important for repacking)
- After writing each partition, the script reads it back and compares an **md5 of
  the first 0x200000 bytes** against a value hardcoded in the script, e.g. for spapp:
  ```
  nand read $isp_ram_addr spapp. 0x200000
  md5sum $isp_ram_addr 0x200000 md5sum_value
  if test "$md5sum_value" = 11e7edb665e9c53fb5fcf28bbdc44bcb ; then
  ```
- So a patched partition needs its md5 updated **in the script**, and then the
  script's uImage header CRCs (header + data) recalculated.
- No signature or encryption on the SoC partitions so far: the SquashFS partitions
  unpack cleanly. *Not yet checked:* whether xBoot/U-Boot verify anything else at
  boot (look for `verify img...` / `bad hcrc` paths in xBoot).

### 2.5 Space budget for rebuilt filesystems
The image copies fixed sizes, so the slot sizes in 2.3 are the hard limit unless
the script is rewritten:

| FS | Used (`bytes_used`) | Slot | Free |
| --- | --- | --- | --- |
| rootfs. | 0x21617e | 0x217000 | ~3.7 KB |
| opt. | 0x3d43a | 0x3e000 | ~3 KB |
| spsdk. | 0x2ce8097 | 0x2ce9000 | ~3.9 KB |
| spapp. | 0x7a5c4d | 0x7a6000 | ~0.9 KB |

The NAND areas are bigger than the image slots: `ispsp find_area` reserves e.g.
0x360000 for rootfs and 0x2e00000 for spsdk. So growing a partition means editing
the script's copy sizes (*inferred*, untested). Rebuild with matching params:
`mksquashfs … -comp lzo -b 32768 -noappend` (also check uid/gid and timestamps).

### 2.6 Boot / service wiring (rootfs `init.rc`, spapp `appinfo.rc`)
- `early-boot`: `sbin/sys_setup.sh`, insmod `evdev.ko` and `touch-driver.ko`, then
  load `/usr/local/sdkinfo.rc` (spsdk) and `/application/appinfo.rc` (spapp).
- `sdk-boot`: `ts_sdkstart`, a root shell on the **console** (`service console
  /bin/sh`, user root, so the UART console is probably a root shell; *inferred*),
  `watchdog_pet` (`sbin/start_wd.sh`).
- `normal_start` class: `servicemanager`, `resourcemanager`, `networkmanager`,
  `startup_wifiap.sh`, `start_touchcali.sh`.
- The launcher is chosen by property: `ro.start.Launcher` / `ncLauncher` /
  `tdLauncher`. Each also starts **`mcusrv`**.
- **`/application/bin/mcusrv 1 115200`** is the UART bridge to the MCU (port arg
  `1`, 115200 baud). `libmcusrv.so` exports `mcumanager::MCUPower`, `MCUDisc`,
  `MCUStatus`, and Binder interfaces `mcusrv::IMCUStatus`, `BnMCUPower::onTransact`.
  **Bugs in power/ACC, backlight, keys and disc are probably handled here, on the
  Linux side.**

### 2.7 Mount points
- `spapp` is mounted at `/application`: `bin/` (Launcher, mcusrv, uiplayer, sendkey,
  touchcalibration, ssnand, change_pri), `lib/`, `lib/activity/`, `lib/module/`,
  `fonts/`, `keymap/`, `resource/`, `drivers/`.
- `spsdk` is mounted at `/usr/local`: `bin/`, `lib/`, `qt/`, `drivers/`, `etc/`,
  `share/`, `sdkinfo.rc`.
- *Inferred* from `appinfo.rc` and `init.rc` paths. Confirm in `sys_setup.sh`.

### 2.8 Feature → library map (spapp)
Each feature is split into an **activity** (UI, `lib/activity/`) and a **module**
(logic, `lib/module/`):

| Feature | Activity | Module | SDK daemon (spsdk/bin) |
| --- | --- | --- | --- |
| Bluetooth / phone | `libbtphone.so` | `libbluetoothmodule.so` | `bluetooth_server`, `bt_init_client` |
| CarPlay | `libcarplay.so` | `libcarplaymodule.so` | `apple_carplay_server`, `apple_iap_server` |
| Android Auto (see 8) | `libandroidauto.so` | `libandroidautomodule.so` | `aa_manager_service` (spawns `aa_accessory_service`) |
| CarLife | `libcarlifeactivity.so` | `libcarlifemodule.so` | |
| AirPlay / iOS mirror | `libairplay.so`, `libiosmirror.so` | `libairplaymodule.so`, `libiosmirrormodule.so` | `airplay_server` |
| Autolink | `libautolink.so` | `libautolinkmodule.so` | `autolink_server` |
| Radio (si473x / zt0811) | `libradio.so` | `libradiomodule.so` | |
| DAB | `libdab.so` | `libdabmodule.so` | |
| Media / USB / SD | `libusb.so`, `libcard.so` | `libmediaplaymodule.so` | |
| AV-in / AUX / camera / reverse | `libavin.so`, `libcamera.so` | `libavinmodule.so`, `libauxinmodule.so`, `libcameramodule.so`, `libreversemodule.so` | |
| Audio | | | `as_*` (as_server, as_eq, as_music, as_voice…) |

Shared UI libs: `libcomviews`, `libsetupviews`, `libapis`, `libappframework`,
`libmediaviews`, `libfileviews`, `libcomeqviews`, `libcomwidgets`.
Home screen: `lib/activity/default/libhomelauncher.so`.

### 2.9 Other strings worth chasing
- IPs: `192.168.0.88`, `192.168.0.1` (**AP gateway; wireless-AA TCP server :8765**, 8.4),
  `192.168.44.2` (likely CarPlay link), `120.77.203.1`, `47.92.37.111` (Aliyun ranges, maybe an update or
  activation server; *unverified*, find which binary they're in).
- Crypto tables (AES, SHA-256/512, MD5, CRC-32) at many offsets. That's expected
  from OpenSSL and the CarPlay/AA stacks. Nothing unusual flagged yet.

---

## 3. MCU: `mcu8368u.bin`

### 3.1 Identification
- **Chip family: JieLi (杰理) AC690x / BR17**, not a classic 8051/STM32 MCU.
  *strings*: header name `JL_690X.BIN` at 0x24, `pdn:jl_690x` at 0x290, SDK lib
  banner `br17_v2-0-9` at 0xd5c3.
- The JieLi SDK libs it lists (0xd41a–0xd8d0): `rtos`, `dac`, `aec`, `dec`, `fat`,
  `usb`, `rtc`, `echo`, `rcsp`, `sbc_dec`, `BT_AAC`, `bt_syn`, `BtCalling`,
  `escosyn`, `btrepair`, `mp3_dec/enc`, `FLAC`, `wma`, `APE`, `wav`, `DAGC`,
  `SpeechDetection`, `CRC16_IBM`. Lib build dates are 2016–2017. The zip is dated 2024-07-23.
- So the "MCU" is a JieLi Bluetooth-audio SoC that probably also does the car
  MCU jobs (ACC/power, keys, maybe BT audio/calls). How much of BT runs here vs. on
  the Linux `bluetooth_server` is **open** (*inferred*).

### 3.2 Format
- Header magic `JL_UDFIR` at 0x0: JieLi upgrade-firmware container. Header words
  (big-endian) include `0x00000020`, `0x0000e3df`, `0x00000200`, `0x00061000`,
  `0x0000cff6`. **Decoded 2026-10-26 (*parsed*, verified by `tools/jl_udfir.py`):**
  `0x08` u32 `0x20` = length of the CRC'd header block · `0x0c` `0xe3df` = CRC16 over
  `[0x10, 0x30)` · `0x10` `0x200` = payload offset · `0x14` `0x61000` = payload length ·
  `0x18` `0xcff6` = CRC16 over the payload `[0x200, 0x61200)` · `0x24` name `JL_690X.BIN` ·
  `0x30..0x200` zeros. File size `0x61200` = offset + length. CRC16 is poly 0x1021, init 0,
  no reflection, no final XOR. The payload CRC covers the *encrypted* bytes, so the container
  can be checked without decrypting. (The header CRC span is only pinned down up to
  leading zero bytes: any start 0x10–0x12 gives the same value.)
- Entropy is ~7.99 across 0x0–0x5ffff: the flash image is **scrambled**. *Decrypted 2026-10-31, see section 17*
  (scheme from kagaimiq/jielie). Only the lib-banner table around 0xd400 is plaintext in the raw file.
- Tail: the last bytes of the payload (to 0x61200) are 0xFF padding with a `BOOT_START_FIRST` marker at 0x611e0.
- The decrypted application is JieLi **pi32** code (not ARM), so our ARM tooling can't read it; see section 17 for next steps.
  Until that is done, treat MCU behaviour as a black box seen through `mcusrv`'s UART protocol.

---

## 4. Reproduce

Work in a scratch dir, never inside the extracted tree. Needs `unsquashfs`
(`brew install squashfs`).

```bash
unzip X3_20250718.zip -d fw/
# carve a partition (offset/size from 2.3), e.g. spapp:
python3 -I -c "d=open('fw/ISPBOOOT.BIN','rb').read(); open('spapp.bin','wb').write(d[0x3780000:0x3780000+0x7a6000])"
unsquashfs -d fs/spapp spapp.bin
# ISP script (skip the 64-byte uImage header):
dd if=fw/ISPBOOOT.BIN of=isp_script.txt bs=1 skip=$((0x4937840)) count=$((0xacc5))
```

---

## 5. Bug: EQ and DSP (Emperor / time alignment) settings lost after car off

**Symptom:** EQ and DSP settings (Emperor = speaker delay / listening position)
reset after ACC off/on. Bluetooth and other settings survive.

### 5.1 Where settings live
- `DataSaveControl` (`libsysset.so`) wraps `QSettings(IniFormat, UserScope,
  "Sunplus", <file>)`, with the path set by `initQSettingPath` @ 0x425db764 to
  `/media/flash/nvm`:
  - `saveSettingData`/`readSettingData` → `/media/flash/nvm/Sunplus/SETUPMENU.ini`
  - `saveResumeData`/`readResumeData` → `/media/flash/nvm/Sunplus/ResumeInfo.ini`
  - *decompiler* + string resolution
- `/media/flash/nvm` is **YAFFS2** on the NAND `nvm` MTD partition
  (`rootfs/init.platform.rc:6`).
- Qt is 5.3.2 (`spsdk/qt/lib/libQt5Core.so.5.3.2`). `libQt5Core` imports **no
  `fsync`/`fdatasync`**, and nothing in spapp calls `sync`. Writes rely on the kernel
  flushing. That's a secondary risk, but it can't be the main cause because BT
  settings use the same path and survive.
- Keys (`SetupStrIdConst::*`, defined in libsysset, resolved through the GOT):
  EQ curve = `setupAEQCustom`, EQ mode = `setupEqMode`, delay = `setupAudioDelay`.
  `libcomeqviews` and `libcomdspviews` both use the same `setupAEQCustom` key.
  No key mismatch.

### 5.2 Root cause A: EQ restore at boot is gated on the MCU "reset memory" flag
- At boot, `SetupModule::exeSetupAudioSetting` → `exeSetupEq()`, `exeDelay(false)`,
  `exeFilter(false)` (`libsetupmodule.so`, *decompiler*).
- `SetupModule::exeSetupEq` @ 0x1a9d4 (Ghidra base 0x10000, file/vaddr **0xa9d4**):
  ```
  0xaa12  blx  getSystemPowerState@plt (0x7dd8 → GOT 0x19528)
  0xaa1e  cbz  r0, 0xaa46        ; 0 → read saved   (0xaa6e blx readSettingData@plt)
                                 ; else → defaults  (0xaa2c blx DataDefault::getDefault@plt)
  ```
  *Confirmed in assembly* (PLT stubs decoded to GOT relocs).
- `SetupExec::getSystemPowerState` @ 0x41ee6584 (`libinfomodule.so`) returns the byte
  at **0x41f39854** (.bss). `McuCallback::updateSystemRstMemory(uchar)` @ 0x41ef3138
  stores its argument to the **same byte** (`0x41ef3198 + 0x466b8 + 4`). *Confirmed in
  assembly.* So the "power state" is the MCU's **RstMemory** flag, and
  whenever the MCU reports it, the saved EQ is ignored and factory defaults are
  applied. BT settings aren't gated like this, which explains why they survive.
- **Not verified:** when the JieLi MCU sends RstMemory≠0 (its firmware is now decryptable, section 17, but the code is not yet analysed).
  Candidates: every cold boot (e.g. constant +12 V lost, or the yellow wire on ACC), or
  every ACC cycle. To check: on the UART console, watch the qDebug line printed by
  `updateSystemRstMemory` (logs the value) during an ACC off/on.
- `initVolumes` (libsetupmodule, ~line 1393 of the export) also calls
  `getSystemPowerState()`, so volume may be gated the same way.

**Proposed patch A (not applied):** `libsetupmodule.so` file offset **0xaa1e**:
`90 b1` (`cbz r0,0xaa46`) → `12 e0` (`b 0xaa46`). This always reads the saved value.
If the key is missing, `readSettingData`'s default is used and
`exeSetupEq` only applies a list when it has 16 entries, so a first boot falls back
safely (*inferred* from decompile; test it).

### 5.3 Root cause B: Emperor / time alignment is never saved
- `DspEmperorView::saveSetting` @ 0x2e476 (`libcomdspviews.so`, vaddr 0x1e476) builds
  the per-channel delay list and writes `setupAudioDelay`.
- **It has no callers.** No direct BL found in Ghidra's analysis, no PLT import in any
  spapp/spsdk binary, and the only occurrence of its Thumb address 0x1e477 is its own
  `.dynsym` entry (file 0x2be8, inside `.dynsym` 0x13a4–0x3e34). *Confirmed by
  byte scan + reloc listing.*
- Changes are applied live (`updataEmperorMode` → `AudioControl::setSpeakerDelay`),
  so they sound right until reboot. Then `exeDelay(false)` reads
  `setupAudioDelay`, which was never written, so you get defaults.
- **Fix options:** call `saveSetting()` from `updataEmperorData` /
  `switchEmperorCurMode` or from the destructor (needs a code cave or a hook; a
  plain branch patch isn't enough). Easier alternative: an `LD_PRELOAD` shim that
  wraps `AudioControl::setSpeakerDelay` and persists the values itself. Still to
  design.

### 5.4 Secondary issue: classic EQ screen overwrites the custom curve
- `ComEqView::btnEqRelseaseSlot` @ 0x1acb6 (`libcomeqviews.so`): next/prev mode
  buttons call `saveEqSetting(map[newMode])`, so **the preset's values overwrite
  the saved custom curve** (`setupAEQCustom`). The in-memory User curve hides this until
  reboot. Moving a slider correctly switches to User (mode 7) first
  (`updateEqDataSlot` @ 0x1aec8). *decompiler*
- The same pattern probably exists in `DspEQView::btnReleasedSlot` @ 0x218e0
  (`libcomdspviews`). Not yet read.

### 5.5 Shutdown path (for reference)
- `McuCallback::updateSystemPowerState` @ 0x41ef2fe4 (`libinfomodule.so`):
  `RadioModule::RadioDataSave()` → `SetupExec::DSPDataSave()` →
  `SpeakerExec::DSPDataSave()` (saves 0x27 + 4 bytes of live DSP state from .bss
  0x41f39c48/0x41f39c6f to ResumeInfo) → `send_mcu_power_status` ack.
- *Unverified (decompiler output tangled):* if the radio plugin exists but
  `getRadioModule()` returns null, the code jumps past `DSPDataSave` **and** the MCU
  ack. Check against the assembly.

### 5.6 Tools
- `tools/gotres.py`: resolves `*(GOT + lit)` symbol references from Ghidra
  output. `python3 -I gotres.py <elf> <ghidra_base_hex> name:litGOT:pc:litKey,litGroup`.

### 5.7 Runtime evidence (USB diag capture, 2026-10-25, boot_id `90b9460c`)
Captured with `tools/usb-diag/gemn_auto.sh` through the stock USB autorun hook (see 7).
The raw capture stays off-repo because it has personal data (paired phone names, media
file names).

- **The user reports EQ is remembered.** `SETUPMENU.ini` has
  `audio.EQ.custom=<16 values>` and `system.EqMode=7`. So on this boot the RstMemory
  gate (5.2) didn't fire. **Patch A drops to "defensive / only if seen"**, since the
  next-day reset may have been Emperor/DSP all along. *runtime*
- **Emperor confirmed lost:** `audio.delay=0, 0, 0, 0, 0, 0` on flash, and logcat
  lines 1538–1549 show `ClientAppSetting::setSpeakerDelay delay 0.000000` for channels
  0x1…0x20 at boot (`exeDelay(false)` restoring the never-written key). *runtime*
  This matches 5.3.
- **Real INI key names** (`SetupStrIdConst` value → INI key): EQ curve
  `audio.EQ.custom`, EQ mode `system.EqMode`, delay `audio.delay`, filters
  `audio.filterfront|rear|sub`, Bongiovi `audio.bongiovi.{dps,mode,stereo,usergain}`,
  balance `audio.BaderBalance.{balance,fader}`.
- `ResumeInfo.ini` `[DSPOn Data]` / `[DSPOff Data]` come from the `SpeakerExec`
  engine (`libinfomodule`, 5.5). No library outside libinfomodule imports its setters
  (only reached through `SpeakerExec::AUDIF_AppCmd`). ~~so it looks unused~~
  **Corrected in 5.9: it is live** and holds Loudness + DSP switch state.
- **Bonus bug, unexplored:** the boot `APP_CMD_SET_EQ_ext 20band` (logcat ~1904–1925,
  `SpAudSysController.cpp:744/766`) sends garbage band params: every band `fc:6`,
  `q:-1.79e36`, random `method`/`slope`/`phase`. It looks like an uninitialised
  struct in the 20-band ext path (`AudioControlPrivate::setEqValue16`?). It might
  just be a logging bug. *runtime*

### 5.8 What the DSP page persists (`libcomdspviews.so`)
Only 4 `saveSettingData` call sites exist in the whole library (keys via `gotres.py`):

| Call site | Key | Called? |
| --- | --- | --- |
| `FUN_00020f44` (DspEQView mode) | `setupEqMode` | yes (from 0x21538-ish, 0x21866-ish) |
| `DspEQView::saveEqSetting` @ 0x2122c | `setupAEQCustom` | yes |
| `DspVbassView::exeDpsSetting` @ 0x2d144 | `setupDpsState` (Bongiovi DPS on/off) | yes |
| `DspEmperorView::saveSetting` @ 0x2e476 | `setupAudioDelay` | **never** (5.3) |

So from the DSP page, **Emperor/time alignment, Filter/crossover (HPF/LPF,
`DspFilterView`), Loudness (`DspLoudnessview`), VBass sliders and DSP balance
(`DspBalanceView`) are never written to flash** by this library. They're applied live
through `AudioControl` and revert at boot. *decompiler; not yet checked whether some
other module saves them on their behalf through a signal (e.g. `saveBalanceDataSig`)*.
`audio.filterfront=through, butterworth, 12, 0, 0, 100` (the default) in the capture
fits this.

**Open: which "DSP toggle" the user means** (DPS/Bongiovi is saved; Loudness/Filter
on/off isn't). Confirm on the unit.

### 5.9 Toggle session (USB diag, boot_id `0114eb58`, 2026-10-25 16:37–16:42)
Six snapshots in one boot. Logs merged, deduped, and bucketed by timestamp (the v2 script's
`logcat -r 2048` rotated at about 16 KB, because the optional arg must be attached
`-r2048`, so 16:39:05–16:39:56 may be lost; fixed in v3).

- **The SpeakerExec blob is live (corrects 5.7).** In `ResumeInfo.ini`, between the
  previous boot and this one, `[DSPOff Data]` went from all zeros to `01 @+0x0, 01 @+0xb`
  and `[DSPOn Data]` to `01 00 00 00` (@+0x27). Written at the previous shutdown by
  `SpeakerExec::DSPDataSave`. *runtime*
- Blob field map (*assembly*, literal-pool resolution; blob base 0x41f39c48):
  +0x0 DSP switch 0 · +0x1 switch 1 flag · +0x5 switch 3 · **+0x6 Emperor mode** ·
  **+0x7..0x9 Emperor delays** · **+0xb Loudness enable** (`getLoudnessEnable`
  `ldrb [r3,#0xb]` @ 0x41efa166) · **+0xd Loudness freq** (int, `ldr.w [r3,#0xd]`
  @ 0x41efa178; 0 → 400 Hz, 1 → 800, 2 → 2400) · +0x27 switch 1 value.
- Boot applied `set loundness extend: Enable=1 Freq=400`, matching blob +0xb=1,
  +0xd=0. So **Loudness/DSP switches persist only via the shutdown save**, never on
  change (`SETUPMENU.ini` unchanged across all toggles). Whether they survive depends on
  `McuCallback::updateSystemPowerState` running before power is cut (5.5).
- **Loudness** toggles reach the DSP (`SpAudSysController.cpp:648 set loundness
  extend: Enable=0/1`, at 16:38:57, 16:40:25, 16:40:28). *runtime*
- **DPS / Bongiovi is broken at DSP level:** every enable gives
  `auddrv_linux.cpp AUDIF_DpsCmd 1257 ERR: plz check dps is enabled in DSP` →
  `enable dps failed` (16:40:55, 16:41:17, 16:42:00). Only "enable" is ever logged.
  The DSP firmware probably doesn't include DPS, so the toggle is cosmetic. *runtime*
- **Every DSP change re-sends `APP_CMD_SET_EQ_ext 20band` with garbage band params**
  (e.g. `fc:6` for all bands, `q:-1.79e36`, `gain:-nan`, random `method/slope/phase`),
  often ending in `control 777 ERR: set eq failed`. Seen at boot and after each
  Loudness/DPS change. Strongly suggests an uninitialised struct on the
  ext-EQ path. *runtime*
- **Emperor:** no `setSpeakerDelay` lines after boot in any window. Either it wasn't
  changed in this session, or this build's Emperor UI drives the SpeakerExec engine
  (`AUDIF_Set_Emperor`, no logging) instead of `AudioControl::setSpeakerDelay`. **To
  confirm:** change only Emperor, reboot, and check blob +0x6..0x9 and `audio.delay`.

---

## 6. Open questions / next steps
- [ ] **Emperor-only run** (v3 script): change only Emperor → snapshot → full off/on →
      snapshot. Look for `setSpeakerDelay` in `audio_events.txt`, the `audio.delay` diff,
      and the `ResumeInfo.ini` blob at +0x6..0x9 (5.9).
- [ ] Hard power-off test: does the shutdown blob save always happen?
- [ ] Trace the garbage `APP_CMD_SET_EQ_ext` params to their source in `libapis` (5.9).
- [ ] Design the persistence fix for Emperor + Filter + Loudness + VBass (5.3/5.8).
      Options in `docs/ROADMAP.md`.
- [ ] Next-day capture (leave the stick in overnight): new boot_id? `audio.EQ.custom`
      intact? Decides whether patch A is needed at all.
- [ ] Look into the garbage `APP_CMD_SET_EQ_ext` params (5.7).
- [ ] Apply patch A only if the EQ is ever seen reset with `audio.EQ.custom` intact.
- [ ] Read `DspEQView::btnReleasedSlot` for the 5.4 pattern.
- [ ] Collect the actual X3 bug list (symptoms) and map each to a library from 2.8.
- [ ] Decompile `libmcusrv.so` + `bin/mcusrv`: recover the MCU UART frame format
      (header, cmd ids, checksum).
- [ ] Read `sys_setup.sh`, `start_wd.sh`, `startup_wifiap.sh` (easy wins, plain shell).
- [ ] Diff ISP script #1 (0x4937800) vs #2 (0x4942800).
- [ ] Decode `runtime_cfg` / `logo` `PART` container format.
- [ ] Write a repack tool: rebuild SquashFS, patch the md5 values in the script, fix
      the uImage CRCs, splice back into `ISPBOOOT.BIN`. Test on hardware with a
      UART attached and a known-good image on hand.
- [ ] Find which binary holds `120.77.203.1` / `47.92.37.111`.
- [x] JieLi `JL_UDFIR` header fields + descrambling (header 2026-10-26, decryption 2026-10-31, section 17).

---

## 7. Access without UART: USB autorun hook
- `rootfs/etc/mdev.conf:3`: `sd.* … */etc/usb_action_8368-U`, so mdev runs the script
  on every USB block-device event, as root.
- `rootfs/etc/usb_action_8368-U:1-16`: once the stick is mounted (observed at
  `/tmp/sp/mnt/sda1`), if `<usb root>/gemn_auto.sh` exists it is **executed as root**,
  and a log goes to `<usb root>/log_mdevscr_usb.txt`.
- Confirmed working on the X3 (2026-10-25): it ran at boot with the stick already
  inserted (uptime 13.3 s). FAT32/MBR stick, script with LF endings.
- This gives a root shell-equivalent with no reflash, so fixes can be prototyped as
  scripts before patching binaries. Tooling: `tools/usb-diag/`.
- Also on the unit: `/usr/local/bin/logcat` (`logcat -d` works), and
  `log_server` with `ALOG_LEVEL w` (`init.rc:186`).

---

## 8. Android Auto (wired + wireless)

Sunplus "AAS" stack v2.2.20 (Google receiver-library based). Wireless AA **works** on
this unit: the 2026-10-25 capture (boot_id `0114eb58`) shows a full wireless session.
*Runtime + strings unless marked.* Personal identifiers from logs (phone serial, BT/Wi-Fi
MACs, hotspot passphrase) stay out of the repo.

### 8.1 Processes and who starts them
| Piece | File | Role |
| --- | --- | --- |
| Manager daemon | `spsdk/bin/aa_manager_service` (`aaserver`, `init.rc:257`, started by `on start_accessory` `init.rc:299-313`) | state machine (`Startup → Activating → Wired/WirelessActivating → Shutdown`), wireless TCP server, BT RFCOMM service, device list |
| Session process | `spsdk/bin/aa_accessory_service` (1.3 MB) | **not in any `.rc`**: `aa_manager_service` `execl`s it per session (`AndroidAutoSubServiceController`, string `execl /usr/local/bin/aa_accessory_service fail!`). Does the AA protocol: SSL (`libssl.so.1.1`), protobuf-lite, channels, video (`libvideo.so`), audio (`libasclient`, `libfdk-aac`). Transports `Transport_AOA` / `Transport_TCP` |
| Client lib | `spsdk/lib/libspandroidauto.so.2.2.20` | `spandroidauto::SPAndroidAutoManager::create/createBTService` over `service_framework` IPC |
| App module | `spapp/lib/module/libandroidautomodule.so` | `AndroidAutoModuleImpl` (resources, audio focus/duck, BT pairing, key/touch dispatch), `AndroidAutoWirelessManager` (BT SPP/RFCOMM + Wi-Fi AP), `AOADeviceManager` |
| App UI | `spapp/lib/activity/libandroidauto.so` | `AndroidAutoActivity`, `AndroidAutoViewUI` (touch → `pointDispatchSig`) |
| Test CLI | `spsdk/bin/aacmd` | `--startup`, `--AAstart`, `--AAstop`, config, night mode, sensors (untested; would fight the running module) |

`accessory_server` is **CarLife**, not AA, despite its name.

### 8.2 Configuration
- Three `androidauto_config.xml` copies. The app module passes
  **`/application/etc/Androidauto/androidauto_config.xml`** (string in
  `libandroidautomodule`, *strings*); `aa_manager_service`'s built-in default is
  `/usr/local/etc/androidauto/androidauto_config.xml`. The spapp copy is the
  X3-tuned one: DisplayWindow **1024×600**, `Resolution480P` + **`Resolution720P`
  both true** (720P margins 256×120, density 213), touch 1024×600. The spsdk copy is
  the 800×480, 480P-only SDK default. `spsdk/etc/accessory/androidauto_config.xml` is a
  third, older-format copy.
  Details, the parse chain, all keys and the bind-mount fix: `docs/discoveries/android-auto-identity-and-settings.md`
  (the path is hardcoded in `libandroidautomodule` @ file 0x37954; the parser is `aa_accessory_service` FUN_0012e410; *decompiler*).
- CarInfo is SDK placeholder: `Rolls-Royce / Phantom / 2016`, head unit `XXCompany /
  XXModel / XXOS 0.1`. That's what the phone shows as the car name.
- Sensors advertised: location, compass, speed, parking brake, night mode, driving
  status, accel, gyro, GPS satellites (the unit has `gps_server`/`gps_main` in
  `init.rc`; whether real data flows is unchecked).
- Keys: SEARCH, CALL, ENDCALL, MEDIA_NEXT/PREV, PLAY_PAUSE. No HOME/BACK/DPAD.
- `aa_accessory_service` embeds the Google AA cert chain: root `O=Google Automotive
  Link` (serial `C14EE7A5A4544D42`) and two leaf certs with keys, `O=Android-Auto-Developer,
  OU=01` and `O=Google-Linux-Reference` (file offsets 0x12c124–0x12d5fc). These are the
  stock SDK identities, not a vendor-issued cert. `setClientCreds` /
  `setCertificateTime` exist as IPC calls; the module carries a hardcoded time string
  `2015-05-05 08:56:48`, probably for cert validation without an RTC (*inferred*).

### 8.3 USB / AOA mode selection
- `UsbMControl::setAndroidDeviceMode(mode)` (`libapis` @ 0x41d57xxx, *decompiler +
  annotate_strings*) loads the AOA identity XML and toggles AOA:
  0 = `aoa_feature/aoa_androidauto.xml` · 1 = `aoa_autolink.xml` · 2 = AOA off ·
  3 = `aoa_carlife.xml` · 4 = re-enable · 5 = `/application/etc/EasyConnect/aoa_easyconnect.xml`
  (**file missing** in spapp) · 6 = `aoa_weblink.xml`.
- Called from `SetupModule::exeSmartphoneSetting` (`libsetupmodule`, ~line 3070 of the
  export), which compares a smartphone-link setting string against three
  `SetupStrIdConst` values → modes 0/1/2. Also from `libinfomodule` (modes 0, 1, 3).
  So **wired AA only happens when the "smartphone link" setting picks AA**. The
  setting's INI key is not mapped yet.
- AA AOA identity: `Android / Android Auto`, serial `0000000012345678`, node
  `aoa-skel%d`.

### 8.4 Wireless AA path (*runtime*, 16:37:03–16:37:22)
1. Boot: `wlan0` up → `[AAS][AndroidAutoNetworkServer] create tcp server socket
   success.ip[192.168.0.1] port[8765]` (so `192.168.0.1` from 2.9 is the AP gateway).
2. Phone (already BT-paired) opens RFCOMM to the AA BT service → 13-byte exchange →
   `version response:status[0]`.
3. AA's BT wireless protocol hands the phone the AP's SSID/passphrase/channel
   (`AndroidAutoWirelessManager::getWifiInfo`, `WifiCredentialsRequest/Response`).
4. Phone joins the AP and connects TCP 8765 → `aa_accessory_service` runs
   `Transport_TCP` → `AudioFocusNotify`, `RunningStateNotify`,
   `SourceVideoConfigNotify`, `VideoFocusNotify` at 16:37:21 (~9 s after RFCOMM).
- **Privacy:** `libandroidautomodule` logs `Wifiap Info,retSSID:%s,retpassphrase:%s,retchannel:%s`,
  so the hotspot passphrase ends up in logcat. Redact it from diag captures.

### 8.5 Wi-Fi AP (shared with CarPlay)
- Chip: **RTL8821CS** (`spsdk/drivers/8821cs.ko`, 1×1 Wi-Fi 5 + BT combo), loaded with
  `rtw_vht_enable=2` (`init.rc:347`). The driver has full VHT code (`rtw_vht.c`).
- `startup_wifiap.sh` → `wifi_control --enableap` / `nw_control --ebap wlan0` →
  `networkmanager` → `/usr/local/bin/hostapd` (path hardcoded).
- Config resolution in `networkmanager` (*decompiler + disassembly*):
  `getSoftapCfgFileContent` @ 0x17908 reads **`/media/flash/nvm/softap.conf`** if it
  exists, else `/usr/local/etc/wifimanager/softap.conf`, and parses **every**
  `key=value` line into a `std::map`. `setSoftapCfgFileContent` @ 0x16ef4 (missed by
  Ghidra, read from the Thumb disassembly) writes the whole map back as `key=value\n`
  (PLT: `std::string::operator+=`, `_Rb_tree_increment`, `open64`, `write`,
  **`fsync`**, `close`). So **extra keys survive SSID/password changes from the UI**
  (written back in alphabetical order).
- ROM AP config: `hw_mode=a`, `channel=149`, `ieee80211n=1`, **no `ht_capab`** (so
  HT20 only, 72 Mbps PHY max on 1×1), `beacon_int=15`, WPA2-PSK/CCMP, SSID
  `DEMO-WiFi-AP` with a fixed default passphrase. The `vendor_elements` IE is Apple OUI
  `00:A0:40` (CarPlay wireless: "Car CD/DVD", "Sunplus", "Angel 1.0").
- **802.11ac is not possible with the shipped hostapd.** It's `2.10-rtw-9-g422792039`
  built **without `CONFIG_IEEE80211AC`**: its config parser has `ieee80211n` and
  `ht_capab` but no `ieee80211ac`, `vht_capab`, `vht_oper_chwidth` or `require_vht`
  key strings (only the unconditional `STATUS` printf `ieee80211ac=%d`). Unknown keys
  hit `Line %d: unknown configuration item '%s'`, the config load fails and **the AP
  doesn't start**, which kills wireless AA and CarPlay. *strings; inferred from
  hostapd 2.10 source layout.*
- **HT40 is possible** with the shipped binary: `[HT40+]`, `[SHORT-GI-40]`, the
  `Driver does not support configured HT capability [HT40*]` check and `require_ht`
  are present. Channel 149 + HT40+ (secondary 153) is a valid pair. That doubles the
  PHY rate to 150 Mbps. *Untested on the unit.*
- `hostapd_cli` and `wpa_cli` are on the unit (`spsdk/bin`); there's no `iw`.

---

## 8. Incident: unit rebooted during USB extras (2026-10-25 ~17:19)
- With `extras.flag` set, the unit rebooted twice in a row while the v4 script ran
  (boot_ids `4f26a3fd`, `9030de22`, both started at ~13 s uptime).
- The furthest run wrote `hw.txt` and `getprop.txt`. `uboot_env.txt`, `mcusrv.txt` and
  `tty_driver.txt` were created but empty, so the failure happened during or shortly
  after `fw_printenv` (raw read of the NAND env partition). The step can't be pinned
  down further because FAT writes weren't synced per step. The `nanddump` backups never ran.
- **Action taken:** `extras.flag` removed from the stick. `fw_printenv`, the `nanddump`
  backups and `stty -F /dev/ttyS1` were removed from the script, and per-step `sync` +
  `step … done` markers were added. **Don't re-enable raw NAND / MTD reads from userspace
  on this unit.** Get backups another way (e.g. copy files from the mounted
  `/media/flash/nvm`, which is a normal file read).
- No settings were lost as a side effect: `SETUPMENU.ini` is intact in both
  snapshots, and the unit came back up normally.
- **Update 2026-11-23 (issue #6, a user's unit, firmware with libinfomodule md5 `6a5ce057…` ≠ X3_20250718):**
  with `fw_printenv`/nanddump already removed, the reboot still happened in 3 of 3 runs
  (boots `94c820d1`, `352adcbd`, `580f9559`). The last marker each time was `step getprop done`;
  `mcusrv.txt` and `tty_driver.txt` were created but empty, and `step mcusrv/tty done` was never written.
  So the trigger is reading `/proc/<mcusrv>/{fd,status,maps}` or `/proc/tty/driver/*` (Sunplus_UART,
  ttyS 64-68), **not** fw_printenv. *runtime (step markers)*; which of the two reads it is remains unknown.
  Removed in patcher v1.0.1, along with the per-second `/proc/tty/driver/*` sampling in the capture window; a USB-side
  `extras.running` marker now skips extras (and drops `extras.flag`) on the boot after an unfinished extras run.
  - The same capture shows that an abrupt SoC reboot (no shutdown save: `ResumeInfo.ini` mtime stayed 17:00:25)
    keeps the MCU clock (17:18 → 17:20/17:21, date 11-22 pushed at boot) and `SETUPMENU.ini`
    (same md5 `c3474386…` in all 3 snapshots), and the EQ restores from saved settings. So a user report of
    "reboots while driving **and** clock/DSP/radio reset" points to an MCU power-on reset (supply brown-out;
    see the RstMemory notes in section 17), not a SoC software crash. *runtime + inferred*; the user's actual event was not captured.
- Observations from these two boots (normal snapshot part):
  - Boot restores `audio.delay=0,…` to all channels, then ~0.4–0.5 s later something
    sets **channel 0x1 delay 1.0** (`ClientAppSetting.cpp setSpeakerDelay`). Seen on both
    boots, so there's a second boot-time delay source (Emperor mode preset?). *runtime*
  - The `ResumeInfo.ini` SpeakerExec blob went from `01@+0x0, 01@+0xb` (session
    `0114eb58`) to all zeros after the car-off. That's either the user's final state
    (Loudness off) or the shutdown save writing empty state. *Ambiguous; recheck.*

---

## 9. Root cause: Emperor (DSP master) not restored after an MCU memory reset
**User observation (2026-10-25):** Emperor is the setting that enables the EQ and all
other sound processing. With it off, everything sounds unprocessed even though the EQ
values are saved (5.7). So "EQ not remembered" is really "Emperor not restored".

- `SetupExec::loadSystemSettings` @ 0x41ef1cd0 (`libinfomodule.so`, prelinked
  0x41eb0000) *confirmed in assembly*:
  ```
  41ef1d22  ldrb r3,[r5,#4]     ; byte 0x41f39854 = MCU RstMemory flag (same as 5.2)
  41ef1d26  cmp  r3,#0
  41ef1d28  beq.w 0x41ef1f24    ; flag==0 → restore path
  ```
  - flag == 0 → 0x41ef1fdc `SetupExec::DSPDataResume` (load ResumeInfo blob) →
    `exec_dspMasterSwitch` → `exec_dspMasterEmperorDelay` → `exec_dspMasterBalance`.
  - flag != 0 → fall through: `setSystemInitDateTime`, 8× `DataDefault::getDefault`,
    then the same `exec_dspMaster*` calls **without** `DSPDataResume`. The defaults
    get applied.
  (Calls identified by decoding the ARM PLT stubs to GOT relocs.)
- This explains the timing pattern the user reported: a short off keeps MCU memory
  (flag 0) so it's restored, while overnight the MCU resets (flag 1) and you get defaults. It
  also explains the blob going `01…` → all zeros (8): a default boot's in-RAM state is
  what the next shutdown `DSPDataSave` writes back, which overwrites the user's saved
  state.
- `SpeakerExec::DSPDataResume_Off/_On` (0x41efa082 / 0x41ef9e74) restore 0x27 + 4
  bytes, or call `setting_ToDefault` / `DSPSetting_ToDefault` if the key is missing or
  the wrong size. That's a safe fallback for first boot.

**Patch B (built, NOT installed):** `libinfomodule.so` file offset **0x41d2b**:
`0x80` → `0xb8`, so `00 f0 fc 80` (`beq.w 0x41ef1f24`) becomes `00 f0 fc b8`
(`b.w 0x41ef1f24`). The restore path then always runs. Verified by disassembly. Original md5
`f00b52a739bb333307ee9a841bd02369`, patched `fae35255cfc28d530fa100af5cab4c4d`.
Side effect: on a real MCU reset the date/time init (`setSystemInitDateTime`) and the
8 defaulted `exec_adjust` values are also skipped. Those come from saved settings
instead (*inferred*; check what the 8 `getDefault` keys are before shipping).
Pairs with patch A (5.2) for the EQ itself.

**Still to confirm on the unit:** that a "next-day" boot really has RstMemory≠0. The
next-day USB snapshot should show the Loudness/Emperor defaults applied and the blob
reset after that session's shutdown.

---

## 10. nvm library override: proof run (2026-10-25, stock copy)
- Installed an **unmodified** `libinfomodule.so` (md5 `f00b52a7…`) to
  `/media/flash/nvm/` with `tools/usb-patch` (boot `afe28939`: `install: OK`, md5 verified).
- After a car off/on (boot `24b1c425`), `/proc/711/maps` (Launcher) shows **both**
  `/tmp/sp/media/flash/nvm/libinfomodule.so` and
  `/tmp/sp/application/lib/module/default/libinfomodule.so`. *runtime*
  - The nvm copy is loaded as Launcher's `NEEDED` dependency (search path). The stock
    copy is loaded a second time by full path, presumably by the module manager, since
    `libinfomodule` is also a plugin. There's no SONAME, so the two aren't deduplicated.
  - The UI came up normally on both boots.
- **Does a patch in the nvm copy take effect?** `SetupExec::loadSystemSettings` is only
  called from inside libinfomodule, **through its PLT** (stub 0x41ee444c), and no other
  binary imports it. PLT binding uses the global scope, where the startup dependency
  (the nvm copy) comes first, so the patched function should run. *Inferred from
  dynamic-linker rules; confirm with the overnight test.*
- Caveat: two copies mean two sets of non-exported static data. That's harmless with
  identical code (as observed). Keep patches to code-path changes that don't depend
  on which copy's statics are used.
- **Patch B review (the 8 defaults):** both branches of `loadSystemSettings` call the same
  `exec_adjust(0x64..0x6d)` (picture adjust), `exec_cvbs_out_type`, the dimmer, and
  the `exec_dspMaster*` trio. The restore branch uses saved values, the reset branch uses
  `DataDefault::getDefault`. Patch B only additionally skips `setSystemInitDateTime()`
  on an MCU reset (clock init). Acceptable.

---

## 11. On-device storage layout (from USB snapshot `24b1c425_1`, 2026-10-25)
*runtime*: `/proc/mtd`, `/proc/mounts` and `df` captured by `tools/usb-diag`.

### 11.1 NAND MTD table (as the kernel sees it)
Erase block 0x20000 (128 KiB) everywhere. Sizes are the on-NAND partition sizes, which
are larger than the image slots in 2.3.

| mtd | Name | Size | Notes |
| --- | --- | --- | --- |
| 0 | nand_header | 128 K | boot header |
| 1 | xboot1 | 128 K | |
| 2 | uboot1 | 896 K | |
| 3 | uboot2 | 1.9 M | |
| 4 | env | 512 K | U-Boot env (`fw_env.config`: `/dev/mtd4`). **Don't read raw from userspace** (8) |
| 5 | env_redund | 512 K | |
| 6 | ecos | 4 M | |
| 7 | kernel | 4.5 M | |
| 8 | rootfs. | 3.4 M | squashfs, ro |
| 9 | opt. | 384 K | squashfs, ro |
| 10 | spsdk. | 46 M | squashfs, ro → `/usr/local` (100% full) |
| 11 | spapp. | 14.6 M | squashfs, ro → `/application` (fs 7.7 MB) |
| **12** | **nvm** | **16 M** | **YAFFS2 rw → `/media/flash/nvm`** |
| 13 | pq | 128 K | |
| 14 | logo | 2.4 M | |
| 15 | tcon | 128 K | |
| 16 | iop_car | 256 K | |
| 17 | runtime_cfg | 1 M | |
| 18 | vi | 128 K | |
| 19 | isp_logo | 9.5 M | |
| 20 | vendordata | 256 K | `VENDORDATA` logcat tag reads it at boot |
| 21 | pat_logo | 11.8 M | |
| 22 | version_info | 256 K | |
| 23 | vd_restore | 256 K | |
| 24 | anm_logo | 5 M | |
| **25** | **userdata** | **132 M** | **YAFFS2 rw → `/media/flash/userdata`** |

### 11.2 Mounts and the `/tmp/sp` prefix
- Real mount points live under **`/tmp/sp/…`** (`/tmp/sp/application`,
  `/tmp/sp/usr/local`, `/tmp/sp/media/flash/nvm`, USB at `/tmp/sp/mnt/sda1`). The
  familiar paths (`/application`, `/media/flash/nvm`, …) resolve to them. That's why
  `/proc/<pid>/maps` shows `/tmp/sp/...` paths (10). Match on the suffix in scripts.
- `/etc`, `/root`, `/tmp` are tmpfs (RAM, ~28 MB shared, wiped every boot).
  `/system/etc` is an overlay on `/usr/local/etc` with a tmpfs upper layer
  (`sys_setup.sh`).
- `nvm` and `userdata` are mounted `yaffs2 rw,noatime` (no `noexec`), so binaries
  stored there can run.

### 11.3 Writable storage and what goes where
| Area | Size / free | Auto-loaded? | Use for |
| --- | --- | --- | --- |
| `/media/flash/nvm` | 16 MB / 12.2 MB free (after the 536 KB proof-run lib) | **yes**: first in `LD_LIBRARY_PATH` | library overrides **only**. Keep ≥ 8 MB free: it also holds all settings, and a full nvm would make settings saves fail |
| `/media/flash/userdata` | 132 MB / 130 MB free | no | tools, logs, backups, experiments (must be called explicitly) |
| `/tmp` (tmpfs) | ~28 MB | no | scratch per boot (diag recorder lives here) |
| USB stick | 30 GB | via `gemn_auto.sh` hook | one-off runs; nothing lands on the unit |

### 11.4 nvm contents (2026-10-25)
| File | Size | Notes |
| --- | --- | --- |
| `isp_part.bin` | 2,400,336 | **unknown**, biggest file; probably left over from an update. Inspect a copy's header before any conclusion; don't delete |
| `libinfomodule.so` | 536,128 | ours (proof run, stock bytes) |
| `Sunplus/SETUPMENU.ini` | ~2.8–4.9 K | settings |
| `Sunplus/ResumeInfo.ini` | <1 K | resume + SpeakerExec DSP blob |
| `sd.db` | 4,918 | media DB? |
| **garbled name** (`????…`) | 4,918 | same size as `sd.db` / one `SETUPMENU.ini` copy. Possibly a stray QSettings/QSaveFile temp file or a YAFFS name issue. Check from a snapshot copy; don't delete |
| `touch_conf`, `touch_conf.md5`, Apple auth cache, `dfb_crash.dump` | — | referenced by init scripts (2.6) |

---

## 12. Shipped patch state on the stick (recovered 2026-10-25, after the rorqual worktree was lost)
*runtime* = `x3patch/log.txt` and `wifi40/log.txt` on the stick; *parsed* = checks run on the files.
- **Installed on the unit by the 21:04 run:** `/media/flash/nvm/libinfomodule.so` md5
  `68f0bcf18a4790f749e47fa44bf303c5` (patch B + all-language UI strings), replacing the
  stock-copy proof run. Needs a cold boot to load; **not yet confirmed loaded** (no run after 21:04).
  Undo: `x3patch/mode` = `uninstall`.
- **wifi40:** `ht_capab=[HT40+]…` added to `/media/flash/nvm/softap.conf`; after a cold boot
  hostapd came up with `secondary_channel=1`, `cur_bwmode=2` (boots 5eced8c3, dbce6923). Backup is
  `softap.conf.pre-wifi40` on the unit.
- **Rebuild:** `tools/build_payload.py <stock .so> tools/strings/tables_final.json <outdir>` gives
  md5 `0b1ab572…` (not the stick's `68f0bcf1…`: the blob is laid out differently). *Parsed*:
  all 417 strings × 20 language tables decode identically between the two. The stick payload was
  built by a script that was never committed; `tables_final.json` is its recovered input.
  If you want the rebuilt one on the stick, its md5 goes in `payload/libinfomodule.so.md5`.
- `nl` has no table in this build (NULL), so it can't be translated by this method (see strtab.py).

## 13. Home date format YYYY-MM-DD (2026-10-26, exploration; detail in `docs/discoveries/date-format-ddmmyyyy.md`)
- `HomeWidget::timeDateSlot()` @ 0x13b48 (`libhomelauncher.so`, md5 `a29d979a…`) formats the Home date with
  `QDateTime::toString("yyyy-MM-dd")`; the pattern is at file offset 0x1846b and has exactly one code reference
  (0x13b5e/0x13b66). *strings, assembly*
- No other date pattern exists in `spapp`. Bars and tips show `hh:mm`/`hh:mm AP` only (`BaseBar::showTimer`,
  `ComTipsWidget::initTimeSlot`). Setup > Time uses separate Year/Month/Day columns (`Ui_SetupTimeForm::setupUi`
  @ 0x41b08, `libsetupviews`). *assembly, decompiler*
- Candidate patch: 10 bytes at 0x1846b, `yyyy-MM-dd` to `dd-MM-yyyy`. Prepared offline only; not run on the unit.
- Delivery: the lib is an activity plugin loaded by full path (`/application/lib/activity/default`,
  `QPluginLoader`). *Runtime* (2026-10-26): with the patched copy in `/media/flash/nvm` and a cold boot, the Launcher
  still mapped only the `/tmp/sp/application/...` copy, so the nvm override does not reach plugins. Parked until a
  reflash path exists (or a bind mount before Launcher starts).

## 14. Patch B confirmed loaded; nvm override scope; exploration results (2026-10-26)
- **Patch B is live.** After a cold boot, `x3patch/log.txt` (15:05 and 15:08 runs) shows Launcher pid 711 mapping
  `libinfomodule.so` from both `/tmp/sp/application/lib/module/default/` and `/tmp/sp/media/flash/nvm/libinfomodule.so`; nvm copy md5
  `68f0bcf18a4790f749e47fa44bf303c5`. *runtime*. Whether the nvm copy wins the symbol resolution (and so the Emperor fix and strings take effect)
  still needs the overnight Emperor test; the map line alone shows it is loaded.
- **Override scope.** Works for libraries resolved by soname through `LD_LIBRARY_PATH` (`libinfomodule`). Does **not** work for plugins
  loaded by full path: the nvm `libhomelauncher.so` was never mapped. *runtime* (section 13). Plugins (`spapp/lib/activity`, `spapp/lib/module`)
  need a reflash or a bind mount. Proven for `libapis` too: with the `--up 40` payload (md5 `03476349…`) in nvm, a cold boot mapped only `/tmp/sp/media/flash/nvm/libapis.so.1` (stock not mapped). *runtime*
- **Auto DST** (`docs/discoveries/auto-dst-region.md`, static only): no tzdata and no `TZ`; the MCU RTC owns the clock and re-pushes h:m,
  so `TZ` alone would be undone. Suggested route: a `libinfomodule` patch stepping the clock at DST boundaries. Unrun.
- **Android Auto identity** (`docs/discoveries/android-auto-identity-and-settings.md`): "Rolls-Royce/Phantom/2016" is
  `CarInfo` in the read-only `androidauto_config.xml`, path hardcoded in `libandroidautomodule`. No-reflash route: bind-mount an edited copy
  from the USB hook each boot. Wireless AA depends on the SSID not being `DEMO-WiFi-AP`. `system.RightDrive` is the driving-side key. Untested.
- **Reverse guide lines** (`docs/discoveries/reverse-camera-guide-lines.md`): the unit draws a static 1024x233 8-bit bitmap in `libapis`
  (file 0x623b4), y offset at 0x5065a. No steering input. The `libapis` nvm override loads (see above); the visual shift (`--up 40` test) is pending the owner's photos.

---

## 15. Day/night (dimmer state) goes stale vs headlights (ILL) (2026-10-26, static analysis only)
**Symptom (user, in the car):** the day/night mode that should follow the auto-headlight/illumination signal stays on
its old value (e.g. keeps "dark" after the lights are off). Detail: `docs/discoveries/day-night-ill.md`.
Nothing here has been run on the unit. Addresses are `libinfomodule.so` (prelinked 0x41eb0000) and `libapis.so.1.0.0`
(prelinked 0x41d10000) unless stated. Ghidra exports are `fw/decomp/regen/`.

### 15.1 What "day/night" is in this firmware
- It is `SetupExec` **dimmer state**: enum `0xa5` = day, `0xa6` = night. Persisted as the bool key `SetupStrIdConst::setupDimmerState`
  (true = night); brightness in `setupDimmerLevel` (int); the "follow ILL" switch is `setupIllCtrl` (bool; `systemIllCtrl()` returns `0xa2`
  if true, else `0xa3`). Slots resolved by `objdump -R` on GOT slots 0x41f397e8 / 0x41f39750 / 0x41f396ec. *parsed + decompiler*
  (`systemDimmerState` @ 0x41eea5d0, `systemIllCtrl` @ 0x41eea1e4)
- INI keys (from the snapshots' `SETUPMENU.ini`, line numbers 44/45/71): `panel.DimmerLevel`, `panel.DimmerState`, `system.IllCtrl`. *runtime*
  (`libsysset` has the suffixes `.DimmerState` / `.DimmerLevel` / `.IllCtrl` at file 0xf1ff / 0xf1f2 / 0xf2e3. An earlier guess of
  `panel.dispaly.DimmerState` was wrong.)
- `SetupExec::exec_dimmer_state(0xa5|0xa6)` @ 0x41eee2e0 sets the global byte read by `getSystemDimmerState()` (@ 0x41ee6880), calls
  `PlatformControl::setDimmerLevel` (night = level/2, day = level*2 capped 0x20) and saves both keys. *decompiler*
- Known readers of `getSystemDimmerState`: `ComTipsWidget` in `libcomviews` (backlight tip icon, `tipsBacklightclick` calls
  `change_dimmer_state`). **Not found:** any code that restyles the whole Qt UI from it; Launcher/homelauncher were not read. So the
  "UI theme" the user sees may be driven elsewhere from the same byte (*unverified*).

### 15.2 How ILL reaches the app
1. MCU cmd 0x37 → `mcusrv` `FUN_000139fc` stores `P1<<8|P2` at `this+0xec` and calls callback slot `+0x1c` with the u16. *decompiler*
2. App side, `libapis` `MCUControlPrivate::updateSystemDetectState(u16)` @ 0x41d5f5a8. *assembly*:
   ```
   41d5f5b0  ldrh r2,[r3]        ; r3 = 0x41dc680c, the previous-state shadow
   41d5f5b2  eors r2,r1          ; r1 = new value
   41d5f5b4  cmp  r2,#4 ; beq → ILL path: strh r1,[r3]; ubfx r1,r1,#2,#1; MCUControl::updateSystemILLActivation(bit2)
   41d5f5b8  cmp  r2,#8 ; bne end → brake path: ubfx r1,r1,#3,#1; ...BrakeActivation(bit3)
   41d5f5d8  strh r4,[r3]        ; shadow = new value, EVERY call
   ```
   `MCUControlPrivate::DetectIll()` @ 0x41d5f294 reads the **same** shadow: `ubfx r0,[0x41dc680c],#2,#1` (bit 2 = ILL, bit 3 = brake).
   0x41dc680c lies past the file-backed part of the RW segment (0x41dc41a0 + 0x2644 = 0x41dc67e4), so it is **.bss, zero at start**. *parsed + assembly*
3. `McuCallback::updateSystemILLActivation(bool)` @ 0x41ef35d0 (libinfomodule). *decompiler; constants checked in assembly*
   - ILL on: if dimmer state == day → `exec_dimmer_state(0xa6)`; `send_mcu_ill`; keylight. ILL off: if state == night → `exec_dimmer_state(0xa5)`; LED/ill resend.
   - Then, only if the foreground activity string matches one of two literals, it queries `InfoModule::getSysState` (two keys) and emits
     `setCPNightModeSig(b)` or `setAANightModeSig(b)` with **b = 1 on ILL on, 0 on ILL off** (`movs r1,#1`/`#0` at 0x41ef3876, 0x41ef38b4, 0x41ef394e, 0x41ef398e).
   - So CarPlay/Android Auto night mode is fed from this same edge handler, not from the persisted state.

### 15.3 Boot path (`SetupExec::loadSystemSettings` @ 0x41ef1cd0, see also section 9)
- RstMemory flag == 0 (short off): `systemDimmerState(); exec_dimmer_state_only()` restores the **persisted** day/night bool. *decompiler*
- RstMemory flag != 0 (MCU memory reset): `exec_dimmer_state(0xa5)`, i.e. forced day. *decompiler*
- Tail (both paths): `if (systemIllCtrl()!=0xa2 || detectIll()!=0) { if (detectIll()!=0 && getSystemDimmerState()==0) exec_dimmer_state(0xa6); ... }`.
  It can only move **day → night**. No branch moves night → day. *decompiler (condition shape; not re-read in assembly)*

### 15.4 Root-cause hypothesis (static; unconfirmed on the unit)
1. **Night is persisted and restored but never re-validated against the live ILL at boot.** Short off with lights on (night saved), restart with lights
   off: restore path loads night, the tail has no night→day branch, and no ILL edge ever comes (bit 2 is already 0 in the shadow). Stuck dark until the
   user toggles ILL or presses the backlight icon. This is the reported symptom. After an overnight off, RstMemory != 0 forces day and the same tail picks
   night if ILL is on, so the bug shows after **short** stops. It is the sister of the Emperor/RstMemory gate in section 9.
2. **Edge-only, exact-match detector.** `old ^ new == 4` fires only if ILL is the *only* bit that changed. If ILL changes in the same 0x37 as another bit
   (ACC-on or ACC-off with lights, anything in bits 0-1/4+), no event is raised, and the shadow is overwritten anyway so it is never retried. Likewise the first
   0x37 after the app starts compares against a zero shadow. The AA/CP night signal shares this weakness.
3. **Ordering at boot (unknown):** the tail's `detectIll()` reads the shadow, which is zero until the first 0x37 arrives; whether 0x37 comes before
   `loadSystemSettings` is not known statically. If after, "lights on at start-up but UI day" is also possible (the reverse case).
4. Not evidenced / ruled out so far: inverted polarity (bit 2 = 1 is treated as lights-on in every consumer), debounce (none present).
**Unknown:** the meaning of bits 0, 1, 4+ in 0x37; whether the MCU resends 0x37 periodically or only on change; what `setupIllCtrl` is set to on the unit
(`0xa2` skips the tail when ILL is 0); how mcusrv's slot `+0x1c` maps to `updateSystemDetectState` in the libmcusrv vtable (names only list `DetectState`).

### 15.5 Proposed fix and delivery (design only; nothing built or installed)
- **Robust fix (libapis, nvm-overridable, see section 14):** make `updateSystemDetectState` level-aware: fire `updateSystemILLActivation(bit2)` when
  `(old ^ new) & 4` (not `== 4`), and also on the first message after start. Same for brake with `& 8`. `updateSystemILLActivation` already guards on the
  current dimmer state, so repeated calls are idempotent for the dimmer. Needs a 32-bit Thumb-2 encoding or a code cave at 0x41d5f5b0-0x41d5f5ba (the
  `eors/cmp/beq` pair has 4 bytes); not yet designed byte-for-byte.
- **Boot fix (libinfomodule, already nvm-mapped via patch B):** in the `loadSystemSettings` tail also call `exec_dimmer_state(0xa5)` when
  `detectIll()==0 && getSystemDimmerState()!=0`. Only correct if the shadow is valid at that moment (15.4 item 3); otherwise it would force day at start-up.
  Alternative: never restore night from nvm (use `exec_dimmer_state_only(0xa5)`) and let the live ILL decide.
- **Delivery:** `libapis` override is proven (section 14, `--up 40` run); `libinfomodule` is mapped, effect still pending the overnight test. Plugins
  (`libcomviews`) are not overridable. No reflash needed for either.
- **Risk:** `libapis` is shared by MCU handling; a mistake could mis-fire brake/ILL callbacks. Keep an undo path (delete the nvm copy), as for the other overrides.

### 15.6 Read-only USB diagnostic to confirm (not added to `gemn_auto.sh` yet)
- Copy only the three keys from `SETUPMENU.ini` (`grep -n -E 'DimmerState|DimmerLevel|IllCtrl'`) into the snapshot at each plug-in. No other INI content.
- Add to the logcat window filter: `updateSystemILLActivation|exec_dimmer_state|change_dimmer_state|loadSystemSettings|RstMemory|mcu_parse_detect`
  (markers seen in the annotated export: `"updateSystemILLActivation:"`, `"exec_dimmer_state"`). Whether mcusrv's `puts("mcu_parse_detect…")` reaches logcat is unverified.
- Repro plan: lights on at ACC-off, restart with lights off after a short stop; record boot id, the three keys, and whether an `updateSystemILLActivation:` line appears
  after boot. Predicted by the hypothesis: `DimmerState=true`, no ILL line, UI stays night. A second case: lights toggled together with ACC (expect no ILL line).

### 15.7 Runtime check against the USB snapshots (2026-10-26, read-only look at the stick)
- **Stale night reproduced (Test 1).** Snapshot `217714c2_1` (16:09:09, uptime 18 s): lights on, `DimmerState=true` is correct there, not a stale case.
  Then the owner switched the car off with the lights on, ACC off, started the car again, and the head unit still showed night until the light switch
  was flicked on/off by hand. Snapshot `e471768e_1` (16:12:05, uptime 18 s) has `DimmerState=true`, `DimmerLevel=16`, `system.IllCtrl=1`.
  The second start is read as lights off at restart (not confirmed by the owner). *runtime + owner observation*
  This matches 15.4 item 1. `IllCtrl=1` means `systemIllCtrl()==0xa2`, so with ILL off the `loadSystemSettings` tail is skipped entirely.
  The manual flick works because it changes only bit 2, which satisfies `old ^ new == 4`. *runtime + assembly*
- **Not supported by the data:** the claim that an overnight off resets to day. `DimmerState` stays `true` in every snapshot from 2026-10-25 21:04
  to 2026-10-26 16:12, including the 14:47-15:08 boots. There are no snapshots between 21:04 and 14:47, so whether RstMemory was ever non-zero is unknown.
  Treat the RstMemory link as unproven; the persisted-night restore stands on its own.
- **The diagnostic log filter found nothing.** `window.log`/`logcat.txt`/`live.log` contain 0 lines with `setup_exec`, `[QT`, `ILLActivation` or `exec_dimmer_state`;
  the app's QDebug output does not reach logcat, and `sp_log` is empty. ILL events and bit layout cannot be seen this way. Only the saved keys are observable.
  The stick was still running the old `gemn_auto.sh` (no `daynight_*.txt`).
- Earlier snapshots show `DimmerState=false` (2026-10-25 16:37-20:38) and `true` at 16:21 and from 21:04, so the key does change.

### 15.8 Patch C built (2026-10-26, NOT installed)
- Descriptor `patches/patch-c-daynight.json`; builder `tools/apply_daynight.py` (and `tools/build_payload.py --daynight`).
  Applied to the installed payload (md5 `68f0bcf1…`, patch B + strings) it gives md5 `13dc16cefa948c1cc9914a15ef6560b2`; 31 bytes differ. *assembly*
- Call site 0x41ef2024 (`blx systemDimmerState; blx exec_dimmer_state_only`, restore path) becomes `bl 0x41ef1d2c; nop; nop`. The cave at 0x41ef1d2c is the
  first instruction after patch B's `b.w`, i.e. dead code, so patch C needs patch B. Cave: `push {r3,lr}; blx systemDimmerState; cmp r0,#0xa6; bne L; movs r0,#0xa5;
  blx exec_dimmer_state; pop {r3,pc}; L: blx exec_dimmer_state_only; pop {r3,pc}`. PLT stubs 0x41ee45e8 / 0x41ee54b8 / 0x41ee4f54 decoded to
  `systemDimmerState` / `exec_dimmer_state` / `exec_dimmer_state_only` via the GOT relocs. *assembly + parsed*
- Effect: saved night is restored as day (`exec_dimmer_state(0xa5)` doubles the level, capped 0x20, and saves both keys; `exec_dimmer` has just stored the level it reads).
  The unchanged tail then sets night only if `detectIll()` is on. Saved day behaves exactly as before.
- **What the test shows:** Test 1 (lights off at restart) should now come up light. Test 2 (lights on, then start the car) tells whether the ILL shadow is valid when the
  tail runs: if it comes up light, that is the risk in 15.4 item 3, and the `libapis` `& 4` / first-message change is then needed too.

### 15.9 Patch C installed and tested in the car (2026-10-26 ~16:40)
- Installed from the stick (`x3patch/log.txt`: nvm copy md5 `13dc16cefa948c1cc9914a15ef6560b2` from the 16:40:06 run; Launcher maps both the stock and the nvm
  `libinfomodule.so`). *runtime*
- Owner: Test 1 (lights on, car off, lights off, restart) and Test 2 (lights on, then start the car) both behave correctly now. *owner observation*
- Snapshots after install (`diag/*`, keys only): `d4785fae_1` `DimmerState=false`, `DimmerLevel=32`; `f0ad6c07_1` `DimmerState=true`, `DimmerLevel=16`; earlier
  `5ee3cc9b_1` / `11212b31_1` `true`/`16` (before the patched library had loaded or with lights on). The 32/16 pair is the expected day/night level pair, so there is
  no level drift. *runtime*. Their order is not certain: the clock stamps in `runs.txt` for the last two are 4 s apart with ~18 s uptime each, so read them as one
  day case and one night case, not as a sequence.
- Consequence: at the time the boot tail runs, the ILL state was valid in the lights-on case seen, so the `libapis` `& 4` change (15.5) is **not needed for the reported
  symptom**. The exact-match edge detector is still unproven in the field (ILL changing together with ACC); leave it unless it shows up.
- `daynight_events.txt` stays empty, as predicted in 15.7: app debug lines do not reach logcat.
- Not yet checked: a long (overnight) off, and `DimmerLevel` after several cycles with a non-default brightness.

---

## 16. Key light colour path (2026-10-31, static analysis only)
Detail and wire table: `docs/MCU_PROTOCOL.md` ("Key light colour"). Nothing here has been run on the unit.
- Setting keys are `SetupStrIdConst::setupKeylight{Off,Auto,Red,Green,Yellow,Bule,Purple,Cyan,White}`. `SetupExec::exec_keylight(setup_keylight_e)`
  (libinfomodule 0x41eea294) maps enum 0x1d..0x24 → Red, Green, Yellow, Blue, Purple, Cyan, White, Auto and anything else → Off. It calls
  `MCUControl::send_mcu_led_color(idx)` with idx 1..8 (0 = off). Idx came from `movs r1,#N` in the assembly; names from `objdump -R` on the GOT slots
  behind the per-case literals. *assembly + parsed*
- mcusrv `FUN_00012c14` frames it as `58 02 idx-1` (idx 1-7), `58 03 01` (idx 8, Auto), `58 04 00` (off). *decompiler*
- **The SoC sends a palette index, not RGB.** The shade of each colour is defined in the MCU firmware (in the MCU firmware, now decryptable per section 17 but not yet located). So "tweak the colour"
  from userland means choosing a different index, or patching mcusrv to pass other bytes (MCU behaviour on out-of-range values unknown, *unverified*).
- With `setupIllCtrl` = follow-ILL and ILL off, the colour is saved but not sent (the `systemIllCtrl()==0xa2 && detectIll()==0` guard). *decompiler*

---

## 17. MCU firmware decrypted (2026-10-31)
Detail and recipe: `docs/discoveries/mcu-firmware-decryption.md`. Tool: `python3 -I tools/jieli_decrypt.py <mcu8368u.bin> <out_dir>`.
Credit: the scheme and flash layout come from **kagaimiq/jielie** (`misc/cipher.md`, `periph/sfc.md`, `datafmt/br17-fw.md`), re-implemented here.
- The payload at file 0x200 is an AC690x/BR17 flash image. Header and bootloader decrypt with key 0xFFFF; `user.app` decrypts with the chip key
  0x3496 (decoded from `chip_key.bin` at file 0x605a0), per 32-byte block with `key ^ (offset_in_area >> 2)`. *ran on our image*
- Verified: flash-header CRC, bootloader bank CRCs, and the CRC of all four files inside `user.app` (`sdram.app` 0x4e8e6 B, `bt_cfg.bin`,
  `fast_run.bin`, `ring.mp3`). `sdram.app` entropy is 6.78 (code). *ran on our image*
- `sdram.app` is the JieLi soundbox SDK (`soundbox_sdk_v2-0-9`, build "Jul 23 2024 16:17:25"), JieLi **pi32** instruction set. *strings*
- It holds a CRC16 table, poly 0x8432 MSB-first, at `sdram.app` 0x3f5c4 (starts `0000 3284 568c 6408`): the MCU side of the UART CRC in
  `docs/MCU_PROTOCOL.md`. Also the strings `RECEIVE_CMD!` and `/jl_690x.bfu`. *strings + hexdump*
- **pi32 analysis (2026-10-31).** `sdram.app` loads at **0x01000000** (SFC map; *parsed*: 553 of 1040 high pointers land on string starts vs 1 of 107 at base 0;
  the CRC-table pointer 0x0103f5c4 sits at file 0x824). It is not banked. `kagaimiq/ghidra-jieli` compiled with Ghidra 12.2's `sleigh` unmodified and was
  picked up as `pi32:LE:32:default` from a user-level Extensions dir. The entry point must be seeded by hand, and Ghidra misses much of the code
  (noreturn mis-flags, unresolved tbb/tbh tables), so the listings used `Seed*.java` fixes. Decompiler output is poor (unresolved pcode); the disassembly is the reference.
  pi32 rules used: PC-relative `lw` pool = (pc+imm+3)&~3 for the 4-byte form, tbb/tbh target = instr_addr + 2*(entry+1). *assembly; agents differed by 1 in the
  pool-rounding description, so re-verify before relying on a single pool address*
- **UART link:** frame `FF AA LEN P CHK CRC16`, CRC covers LEN+4 bytes from FF, init 0, big-endian; MCU accepts LEN <= 0x31; bad frames dropped silently.
  RX parser is a state machine in `MainTask`; dispatch via two tbh tables + compare chain at 0x0100df34. Command table, TX builder and the `RECEIVE_CMD!`
  clarification (a 12-byte debug print, not the parser) are in `docs/MCU_PROTOCOL.md`. 0x1a is not dispatched; 0x78/0x7c are no-ops. *assembly*
- **Key light (0x58):** handler 0x0100e33c; palette idx 0..6 (table 0x0100c936) sets three bytes to 0x3f/0, consumed as on/off bits for 3 GPIO outputs
  (inferred PORTC PC3/PC2/PC1; no PWM/LEDC/timer writes found). Auto (`P1=3`) cycles the 7 colours on a timer; `P1=4` is off. **Custom colours are not
  possible via the SoC**; only a patched MCU image could add them. Unverified: which pin is which channel, the Auto period, other writers in undisassembled gaps. *assembly + inferred*
- **RstMemory (0x39):** MCU to SoC only (incoming 0x39 is a no-op). The byte is RAM at 0x003025f4 (zeroed at boot; not RTC/flash/latch). Set to 1 at
  boot (0x0100da10) when byte 0x003022f2 is 0, **cleared to 0 at 0x0100d2ca right after the frame is built**, with or without an ack. So the SoC sees 1 at most once
  per MCU reset and 0 afterwards. 0x003022f2 is written once in `main()` (0x0100a18e) from SYSCFG PWR (0x60040) RSRC bits 7:5 (1 if RSRC is 3 or 4, logs "wko rst";
  else 0, "power rst"). The sender is the power-on sequence `FUN_0100ccf8` (state 3, 0x0100d29a), which only sends 0x39 if SoC cmd **0x77** (handler 0x0100e140) has set
  [0x302a80+0x9b]; without 0x77 no 0x39 is sent and a countdown aborts the sequence. No "ACC off for N seconds" timeout exists in this logic. *assembly; RSRC value meanings are from the jielie docs (0 power-on, 1 VCM, 2 key, 3 LVD, 4 WDT, 5 soft), unchecked on this chip*
  - Reading it as written: by the code, a flag of 1 is reported unless the MCU's last reset was LVD or watchdog, i.e. 1 follows power-on, VCM, key or soft reset. The sign looks
    odd against the app's use of it (the "restore" gate), so which value the app treats as "restore" must be re-checked against 5.2 before concluding anything. *inferred*
  - Hypotheses to test on hardware (cheap): (a) does the MCU lose power on each ACC cycle (its clock reverts to 2020-01-01 at 0x0100d9c4 when 0x003022f2 is 0)? (b) is the SoC seeing
    the single 0x39 frame at all, or does it never arrive because 0x77 is not sent? Capture `updateSystemRstMemory` value and the unit date across an ACC cycle.
  - SoC-side options: clamp/ignore the flag in `updateSystemRstMemory` or libsetupmodule (patch A), or drop 0x39 in mcusrv. The MCU never waits on it. *inferred, untested*
- **0x75** handler (0x0100e0f0): control flow only (returns if flag [..+0x55]==0, else sets [..+0x57]=7, branches on P1 0/1/3). What it does is not established. Still never send it.
- Safety unchanged: decryption is read-only. Re-encrypting and flashing a modified MCU image is **not** in scope without an explicit go-ahead
  and a recovery plan; never send cmd 0x75.

## 18. Issue #6 round 2: driving restart captured; Aug 12 2025 `libinfomodule.so` diffed (2026-11-28)
Inputs (gitignored, `diag/issue6_round2/`): the user's patcher "Safe Diagnostics Export" zip (v1.0.1 stick, plugged in before
driving, left in until the first stop) and their `libinfomodule.so` (APP `7047-XBB_UI02_Aug 12 2025`, kernel `4.9.217 #1 Tue Aug 12 19:39:01 CST 2025`).
Full md5 `6a5ce057b32f19576dfd8b60645d3923`, 536136 bytes (stock X3_20250718: `f00b52a7…`, 536128 bytes). *parsed*

### 18.1 Capture: what the two boots show
- Two snapshots, two boots: `3c8f3913` (cold start, unit clock 2026-11-23 19:41, uptime 39 s) and `ff5ee2d3` (the restart,
  clock **2022-01-01 00:00:06**, uptime 15.7 s). Only **one** restart is in this capture; boot `ff5ee2d3` then ran ≥15 min
  (its `sta watch: no phone joined within 15 min` line is there). *runtime*
- **v1.0.1 extras finished cleanly on both boots**: `step hw done`, `step getprop done`, `capture window start/end`, `done`;
  no `extras skipped` line, so `extras.running` was removed. Boot `3c8f3913` died **after** `done` (19:42:09, uptime ≈72 s) and
  **before** its 15-min `sta watch` line, i.e. 1–15 min after start. The tool was idle then (only `logcat -f` and a 5 s
  `hostapd_cli status` poll, which ran 15 min on the next boot without trouble). Not tool-induced. *runtime + inferred*
- **MCU power-on reset signature on the restart boot** (the SoC sets its clock from the MCU, `ResourceManager` lines):
  - boot 1: wall clock jumps `01-01 00:00:08` → `01-01 19:41:00` (MCU time) → `11-23 19:41:00` (MCU date). *runtime (logcat)*
  - boot 2: jumps `01-01 00:00:08` → `01-01 00:00:00` and no date push follows; `date` = `Sat Jan 1 00:00:06 UTC 2022`. The MCU clock
    read 00:00, so it had just restarted from its default. Matches section 17 (clock default only when the MCU's reset source is not LVD/WDT). *runtime + assembly (17)*
  - `SETUPMENU.ini` rewritten with mtime `2022-01-01 00:00:00`: `system.EqMode` 7→0, `system.SrcId` usb→radio, `[MainVolume] S+AuxIn_APP` 6→9;
    loudness applied `Freq=800` vs `Freq=400` on boot 1. That is the defaults path (RstMemory≠0, section 9/5.2), not a saved-settings restore. *runtime; RstMemory value itself not logged*
  - `ResumeInfo.ini` mtime stayed `2026-11-23 05:50:34` (md5 `b7e8f483…` both boots): boot 1 ended with **no shutdown save**. *runtime*
  - Contrast round 1 (section 8 update 2026-11-23): an abrupt SoC-only reboot kept the MCU clock and `SETUPMENU.ini`. So here both
    the MCU and the SoC lost power: a supply-level event (B+/ground/brown-out), not a Launcher/mcusrv/kernel crash. *inferred*
- No crash evidence on the SoC side: dmesg ring (truncated) has no watchdog/OOM/panic/thermal lines; `sp_wd_usr -t 11` running on both boots;
  MemAvailable ~14 MB both boots; `/proc/interrupts` UART counts normal. The ring buffers only cover each boot's first minute, so the
  moment of failure is not captured. *runtime*
- Odd but unexplained: `/proc/cpuinfo` BogoMIPS **54.00** on boot 1 vs **27.00** on the restart boot. With the arch-timer delay loop BogoMIPS
  follows the timer frequency the boot loader programs, so the restart came up through a different early-boot path or clock setup.
  Wall-clock vs uptime advance was consistent on both boots. No baseline from other captures. *runtime; meaning inferred*
- "Twice every cold morning, then fine all day": not reproduced (one restart here). It fits a temperature- or load-dependent supply fault
  (connection, fuse/ground, or the unit's own DC-DC input) that clears once the car warms up. Software can't explain the MCU losing its clock. *inferred*

### 18.2 Aug 12 2025 `libinfomodule.so` vs X3_20250718
- Same prelink base (0x41eb0000, `.hash` @ 0x41eb00d4), same 633 dynamic symbols, same `.rel.dyn` size (0x19d4c, RELA entsize 12).
  `.text` is 8 bytes longer (0x15f58 → 0x15f60); everything from `SetupExec::exec_dimmer_state` (0x41eee2e0 → 0x41eee2e8) onward,
  `.rodata`, `.data.rel.ro`, `.got`, `.data`, `.bss` moves by **+8** (vaddr and file offset). PLT unchanged. *parsed (objdump -h/-T)*
- **Only behavioural change: `SetupExec::powerOn()`** (0x41eee0c4, size 0x21c → 0x224) adds `movs r3,#0; str r3,[r6,#8]` at 0x41eee138/0x41eee13a,
  right after `send_mcu_system_power(1)` and `CurPowerState=1` (`strb 1,[obj,#0xc]`). obj = the SetupExec static block at .bss+8
  (stock 0x41f39850, Aug 0x41f39858); +8 is the word read by `getSystemPanelTimerCnt()`, `SetPanelBlack*` and `MCUSystemDimmerCtrl::updateDimmerSlot`.
  So power-on now resets the panel-black timer. Nothing touches RstMemory (+4), the MCU reset path, DSP or day/night. *assembly; purpose inferred*
- Everything else is recompile noise: `.rodata` byte-identical (shifted +8); `.data.rel.ro`/`.got`/`.data` differ only by +8 pointers; ~110 qDebug
  source-line constants are +1 (one source line added); some scheduling/register-allocation differences in `parseUsbInfo`, `getUSBBusByName`,
  `getUSBIdProductByName`, `getUSBNameByBus`, `findMissingModules`. All 427 `.text` functions have identical multisets of resolved PLT calls,
  internal calls and string references. `.dynamic` differs in 2 words, probably prelink timestamp/checksum. *assembly (scripted diff)*
- **Porting coordinates (Aug build):**
  - RstMemory byte 0x41f3985c; `loadSystemSettings` @ 0x41ef1cd8; `getSystemPowerState` @ 0x41ee6584 (unchanged, before the shift). *assembly*
  - Patch B: `beq.w 0x41ef1f2c` at **0x41ef1d30**, bytes `00 f0 fc 80`; patch byte file **0x41d33** `0x80`→`0xb8`. *assembly*
  - Patch C: cave **0x41ef1d34** (file 0x41d34, 24 B, no branch targets inside); site **0x41ef202c** (file 0x4202c), old bytes
    `f2f7dceaf2f790ef` (`blx 0x41ee45e8 systemDimmerState; blx 0x41ee4f54 exec_dimmer_state_only`); `PLT_EXEC_DIMMER_STATE` 0x41ee54b8
    (all three PLT stubs unchanged, GOT relocs resolve to the same symbols). *assembly*
  - Strings: `TABLES` **0x41f30288** (SetSystemLanguage/GetSystemString literal); 21 slots × 417 extract identical to stock; `strtab.check` passes. *parsed*
  - Trial build in a scratch dir only (repo `build_payload`/`strtab` functions with the constants above, `tables_final.json`): B →
    `b6e16e0272070e2bbe0cbd4f2ee8cc9d`; B+strings (4826 slots, blob 204684 B at 0x41f39cb0, 741944 B) → `e86ad71d591090a4bed9becb41f9f3ca`;
    B+strings+C (31 bytes changed, same as stock) → `e55d9270791f0402fa85975c6776dca0`. Disassembly of the result checked. Not tested on a unit. *parsed + assembly*
- Multi-firmware support (patcher v1.1.0, 2026-11-28): `tools/patcher/core/firmware.py`, `tools/build_payload.py`,
  `tools/strings/strtab.py`, `tools/apply_daynight.py` and `tools/usb-patch/x3patch/patch.sh` now key coordinates and known builds
  by stock md5 (`X3_20250718` `f00b52a7…` + `X3_20250812` `6a5ce057…`), with `libinfomodule.so.stock_md5` preventing cross-firmware
  installs. Other Aug libs (e.g. `libsetupmodule` for patch A) are not yet available to check.

## 19. UI resources and the reskin route (2026-12-02, offline; detail in `docs/discoveries/ui-resources.md`)
Inputs: `fw/fs/spapp` unsquashed from `ISPBOOOT.BIN` md5 `b9c48d3650af355044d220f8dd546a0a`; stock
`lib/module/default/libinfomodule.so` there has md5 `f00b52a739bb333307ee9a841bd02369`. *parsed*
- No QML or `.qss` files in any partition; `spapp/resource/` holds only `logo/01.jpg`. *parsed*
- UI images are Qt rcc entries compiled into the libraries, uncompressed, each preceded by a big-endian length
  word: all 570 PNGs and 5 JPEGs found pass that check (`tools/rcc_extract.py --list`). Counts: libsetupviews 97,
  libfileviews 81, libcomviews 79, libradio 75, libcomdspviews 68, libbtphone 65, libcarlifeactivity 57,
  libhomelauncher 41 PNG + 5 JPEG, libcomeqviews 26, others fewer. *parsed*
- rcc trees (`qInitResources_*` exports): libcomviews `dialogimages`/`tipswidget`/`springframe`, libsetupviews
  `setupres`, libcomdspviews `dspimages`, libcomeqviews `images`, libfileviews `image`, libwallpaperviews
  `wallpaperimages`, libmediaviews `mediaimages`, liblogoviews `logoimages`, libhomelauncher `image`, and one per
  activity plugin. *parsed*
- Screen is 1024x600: the five wallpapers (`:/wallpaper/wallpaper/wallpaper_1..5.jpg`, paths in
  `libinfomodule`) are 1024x600 JPEGs at libhomelauncher file 0x36fe6, 0x43882, 0x44708, 0x57a0f, 0x59d5c. *parsed*
- `libcomviews` registers its trees at load: `.init_array` stubs 0x41e08574 / 0x41e0859c / 0x41e085c4 `blx`
  `qInitResources_dialogimages` / `_tipswidget` / `_springframe`. *assembly*
- Qt 5.3.2 `qresource.cpp`: `qRegisterResourceData` appends to the root list (line 846) and
  `QResourcePrivate::load` takes the first root that has the path (line 266). So the first registration of a
  path wins. *source (qtbase v5.3.2)*
- Linking: Launcher and libhomelauncher both `NEEDED` libcomviews.so.1, libcomwidgets.so.1; libhomelauncher also
  libwallpaperviews.so.1 and libcomeqviews.so.1; libsetup (directstage) needs libsetupviews.so.1; libradio needs
  libcomdspviews.so.1. *parsed (`objdump -p`)*
- Consequence (*inferred, untested*): the shared view libraries can be reskinned through the nvm override, and
  plugin images (home, radio, phone) could be shadowed by adding their paths to an nvm libcomviews resource tree.
  Layout changes still need plugin code changes, so a reflash or bind mount.
- Inline stylesheet colours seen in libcomviews: `rgba(15, 15, 15, 180|230|240)`, `rgba(30, 30, 30, 240)`. *strings*
- **Home layout** (`libhomelauncher` md5 `a29d979a…`, `Ui_HomeViewForm::setupUi` Ghidra 0x246a4): 64 px `ComTipsWidget` bar;
  clock page with 72x114 image digits at y=130 and a 5-button dock at y≈391 (108x108); app grid page of 4x2 130x130
  `SpIconButton`s at x=100/331/563/794, y=112+0/246. All geometry is code immediates. *decompiler*
- Tile lists at file 0x68ea4 (8 ids: 9, 0xc, 1, 3, 4, 0xf, 6, 7) and 0x68ec8 (5: 0xa, 0xb, runtime .bss 0x68ee8, 0x13, 0x18);
  id names from `HomeWidgetBase::_app_name` (file 0x129e8) via `GetSystemString`. *parsed + assembly*
- **Accent colour in code** is only `#41d4eb` (`libcomwidgets` `styleDelegate::paint`, `movs` immediates at file 0x1fd32,
  stock md5 `3672ff479db9e74d0a34172ec65268bd`), `#40a1bf` (libcomviews tips bar / device select) and `#81eefc`
  (libcomviews loading / power-on). Everything else blue is in the images. *decompiler + assembly*
- Toolchain: Ghidra 12.2 needs Java 25+ (`application.java.min=25`); the export script is now `tools/ghidra/DecompileExport.java`.
- **Stage 1 reskin built (not installed):** `libsetupviews.so.1` `a8a4c10f…` (pure-Python encoder, zlib 1.2.12; 39 PNGs recoloured in place, all inside `.rodata`
  file 0x5196f-0x7e6d9, same entry offsets, same size) and `libcomwidgets.so.1` `82da33e0…` (3 bytes). Installer tested against a
  fake unit root on the host only. *parsed*
  The pure-Python decoder matches Pillow on all 97 stock PNGs; lossless outputs are pixel-exact to the intended recolour and the
  6 palette ones are within 14 levels per channel (mean < 1). The USB patcher (v1.2.0) builds the same payloads. *parsed*

### 19.1 Stage 1 on the unit (2026-12-02)
- Installed both stages at once from a patcher v1.2.0 stick (`reskin/log.txt`; the unit clock reads 2025-12-02). First run
  (uptime 25.6 s): Launcher pid 711 mapped both stock copies from `/tmp/sp/application/lib/`; the script saved the stock libraries
  to the stick, then `install: OK` for `libsetupviews.so.1` `a8a4c10f…` and `libcomwidgets.so.1` `82da33e0…` (nvm free 14356 KB
  before, 13556 KB after). *runtime*
- After a cold boot (uptime 16.5 s): Launcher pid 711 maps `/tmp/sp/media/flash/nvm/libsetupviews.so.1` and
  `/tmp/sp/media/flash/nvm/libcomwidgets.so.1`, so the nvm override works for both. The owner reports the UI is amber and works.
  No segfault/Oops in dmesg in any of the 5 snapshots. *runtime*
- At 16.5 s uptime Launcher has already started and linked its soname libraries, so the USB hook runs after Launcher starts.
  Whether `libhomelauncher` is opened later (which a bind mount would need) is still unknown: the snapshots don't list
  plugin mappings. *runtime + inferred*
- Patcher bug found and fixed: the safe-export summary said "ABORTED" because the script's closing line contains
  "check for ABORT lines above"; the inspector now matches only `ABORT <soname>: …` lines. *host test*

### 19.2 Home icon shadow through libcomviews (2026-12-02, works on the unit)
- All 636 rcc paths across `spapp` are unique; every stored name hash equals `qt_hash`. *parsed (`tools/rcc_tree.py`)*
- `libcomviews` springframe root: tree file 0x56d46, names +0x292, data +0xf12, tables end 0xa688f; it already has
  `/images`. Names/data addresses are `addw r2/r3, r1, #imm` at file 0x2e20c/0x2e210 (init) and 0x2e228/0x2e22c
  (cleanup). *assembly*
- Built `libcomviews.so.1` `1d6fe68e…` (zlib 1.2.12): `:/images/home_btn_setup_n|d.png` (amber glyph) added; 3
  springframe PNGs losslessly re-encoded for room; outside the tables only those 4 halfwords differ; no dynamic
  relocation points into the tables. *parsed*
- Expected on the unit: the home Settings tile's gear turns amber. If it stays white, first-registration-wins does not
  hold for this case (e.g. home loads before libcomviews registers, or pixmaps are cached). *inferred*
- **Result:** installed 2026-12-02 18:38 (unit clock), cold boot 18:40: Launcher pid 711 maps `libcomviews.so.1` from `/media/flash/nvm` (`1d6fe68e…`) while `libhomelauncher.so` stays the stock file; owner reports the home Settings gear is amber. So the first-registered resource wins over the plugin's own copy. *runtime (reskin/log.txt) + owner*

### 19.3 All white home tiles through all three libcomviews roots (2026-12-02, built, not on the unit)
- `libcomviews` registers three roots, all from static init: dialogimages (tree file 0x330b8, adds at 0x2e184/0x2e188,
  cleanup 0x2e1a0/0x2e1a4), tipswidget (0x517b5; 0x2e1c8/0x2e1cc, 0x2e1e4/0x2e1e8), springframe (0x56d46; 19.2). Their
  tables are back to back up to 0xa688f; no dynamic relocation and no stored pointer outside points into them. *assembly + parsed*
- 22 amber icons (all white tiles, `_n` and `_d`) spread 15/5/2 over springframe/dialogimages/tipswidget; 65 plain PNGs
  re-encoded losslessly for room, the APNG untouched. Built `ce5f076813eefc66c3822cd6a1123513`; outside the tables only
  the 12 add immediates differ; `tools/rcc_tree.py` dumps all three roots. *parsed (tests)*
- Expected on the unit: all white home symbols amber. Relies on the same first-registration rule as 19.2 (confirmed). *inferred*

### 19.4 Home clock digits in amber (2026-12-02, built, not on the unit)
- The home clock is 13 images in `libhomelauncher`, loaded by path (`:/images/time/home_time_num_0..9.png`,
  `_colon`, `_am`, `_pm`, strings in the library): pure white (`ffffff`/`fefeff`) with only the alpha varying, 10-24
  colours each. *parsed + strings*
- Tinted solid (every visible pixel becomes `#ffa000`, alpha kept) and stored as palette PNGs (8.3 KB for all 13);
  they all go into the tipswidget root. Icons + clock: `libcomviews.so.1` `73de3727cfc390bbe5df3eef79092f96`
  (73 PNGs re-encoded losslessly); clock only `ac4f34cdf3c7df4fe78a99b65a156621`; icons only still `ce5f0768…`. *parsed (tests)*
- Expected on the unit: an amber clock on the home screen. Same route as 19.2/19.3. *inferred*

### 19.5 Wallpaper picker slots pointed at nvm files (2026-12-02, built, not on the unit)
- `SetupExec::getSystemWallpaperNums` (0x41ee6688) returns a constant 5. `getSystemWallpaper` (0x41ee6c9c),
  `setSystemWallpaper` (0x41eeaf4c, `QPixmap(QString(path))` then `setBackupPixmap`) and `getWallpaperResource`
  (0x41ee668c) index one table of 5 `char *` at file 0x8182c (relocated, `R_ARM_RELATIVE` entries at 0x29f90..)
  pointing at the strings `:/wallpaper/wallpaper/wallpaper_1..5.jpg` (37 chars + NUL, 38-byte stride from file
  0x4d20a). *decompiler + parsed*
- Only `libinfomodule` holds these paths; `libwallpaperviews` (picker, `WallpaperDecode::getThumbData`) and
  `libhomelauncher` call the `SetupExec` getters/setters, and ~20 libraries draw `getBackupPixmap`, so the wallpaper
  is the background of most screens. *strings (dynamic symbols)*
- Patch: rewrite slot 3 and 4 strings in place to `/media/flash/nvm/wallpaper/wp3.png` / `wp4.png|jpg` (34 chars,
  NUL padded); the table is untouched. Built with B + C + strings: only bytes 0x4d256..0x4d2a1 differ from the same
  build without it. Files: generated 1024x600 PNGs (Charcoal, Amber horizon) or the owner's 1024x600 JPEG/PNG;
  `x3patch/patch.sh` installs them (md5 checked) before the library and removes them on uninstall. *parsed (tests)*
- Not verified: what the picker/home show if a file is missing (expected: empty background, as `QPixmap` is null).
  Slot 3 stock is a zlib-compressed rcc entry, irrelevant now. *inferred*

## 20. Day/night by sunrise & sunset (2026-12-02, built offline, not on the unit; detail in `docs/discoveries/day-night-sun.md`)
- **No location source on the unit.** `init.rc` defines `gpsserver`/`gpsmain`/`locserver` and a `gps_start` trigger
  (`insmod /usr/local/drivers/gps.ko`), but nothing fires it and none of those binaries or `gps.ko` are in the image.
  *parsed.* NMEA strings in the iAP2 configs/`libnmea` are for sending location to an iPhone. *strings.* CarPlay
  `deviceTimeUpdate` is only logged; Android Auto has no time channel (`auto-dst-region.md`). So the place is chosen in
  the patcher (city list or lat/lon/offset).
- **Heartbeat:** `KeyTimer::KeyTimer` (0x41ef8316) starts a 50 ms `QTimer`; `KeyTimer::handleTimeout` (0x41ef83b4) ends
  with `add sp,#0xc; pop {r4,r5,pc}` at 0x41ef8436 (`03b0 30bd`), also reached by the `cbz` at 0x41ef842e. *assembly*
- **Switch:** `McuCallback::updateSystemILLActivation` 0x41ef35d0 starts with `push.w {r4-r11,lr}` (`2de9 f04f`); its body
  does not read `this` and does dimmer state, `send_mcu_ill`, key light and the CP/AA night signals (15.2). *decompiler +
  assembly*
- **Imports used from the cave** (ARM PLT stubs, called with `blx`; GOT slots decoded by hand and matched to `objdump -R`):
  `QDateTime::currentDateTime` 0x41ee4344 (GOT 0x41f38bb8, result via pointer in r0), `QDateTime::toTime_t` 0x41ee5ad8
  (GOT 0x41f3934c), `QDateTime::~QDateTime` 0x41ee4048 (GOT 0x41f38ac4). `McuCallback::mcuCallback` GOT slot
  0x41f39554. *assembly*
- **Cave:** 0x41ef1d44..0x41ef1f24 (after patch C's 24 bytes at 0x41ef1d2c), inside the RstMemory branch that patch B
  makes dead; no branch from outside the range targets it. *assembly (scan of all branches in the text)*
- **Build (Berlin, B + C + strings + sun):** md5 `050b2630bcd8e14f02fc77ef9c6d07eb` (v1.9.1 filter: `c830ac83…`;
  B + strings + sun `acaf0ad0…`), 743420 bytes, state block
  0x41f6bc40 (appended to the RW segment after `.bss`); hooks `b.w` into the cave, literals resolve to the state block
  and GOT slot; text bytes differ only at the cave, both hooks, patch B/C and the ELF/program headers. Existing builds
  (B-only `fae35255…`, B+C+strings `cf3cb416…`) are byte-identical after the RW-append refactor. *parsed (tests)*
- **Arithmetic:** no `sdiv`/`udiv` on this core; /86400, /60 and the 1461-day cycle use reciprocal multiplies, each
  checked exhaustively over its input range; the day index is within 1 day of the calendar 2023..2040. *host check*
- **On the unit (2026-12-02 18:38, unit clock):** the owner installed the Berlin build B + strings + sun **without patch C** (`f1cc408d00136ee95c9f90f9ffaedb10`, BUILD.txt `patches emperor-restore daynight-sun`). After the 18:40 cold boot both `libinfomodule` copies are mapped, nvm one included. Snapshots at 18:40 show `panel.DimmerState=true`, `DimmerLevel=1`: night, as the table wants after Berlin's 15:5x sunset, but night was already stored in the four snapshots before, so this does not yet show the hook running. No transition captured. *runtime*
- **Not verified:** that the nvm copy's `KeyTimer` is the one running (both copies are mapped, 14); thread safety of
  calling the ILL handler from the timer; behaviour on the unit at all.

## 21. Shuffle play is not random (2026-12-02, built offline, not on the unit; detail in `docs/discoveries/shuffle.md`)
- **Where:** `MediaPlaylistNavigatorPrivate` in `libapis.so.1.0.0` (prelinked 0x41d10000). `updatePlayingInfo(bool)`
  0x41d4dc84 calls `updateShuffle(bool)` 0x41d4d8f8 when the mode (`this+0x10`) is 3; `true` from `setPlaybackMode`
  (0x41d4dfb8) and `_mediaCountChanged` 0x41d4dca0, `false` from `updateCurrentPos` 0x41d4dca8. The order is the
  `QList<int>` at `this+0x18`. *assembly*
- **Faults:** `qrand()` (PLT 0x41d36428) is never seeded (no `qsrand`/`srand` import in Launcher or any spapp lib;
  *parsed*), so the order repeats after a start (*inferred* from Qt's documented default seed 1). Only
  `min(getCountPerPage(), mediaCount())` entries are shuffled, `LoadPlaylist::getCountPerPage` 0x41d4e41a returns 80,
  and `nextItemPos` 0x41d4cb8c / `previousItemPos` 0x41d4cfba reuse that one permutation for each block of 80 songs,
  block after block. The draw loop is O(n^2) (`QListData::remove` per draw). *assembly*
- **Imports used:** `getCountPerPage` PLT 0x41d35a24 (GOT 0x41dc5a78), `mediaCount` 0x41d372bc (GOT 0x41dc6204),
  `QTime::currentTime` 0x41d34fc0 (GOT 0x41dc5740; `QTime` returned in r0, as at call site 0x41d474ac). Exactly five calls
  to `getCountPerPage` in the library, all in the navigator: 0x41d4cdb8, 0x41d4d18e, 0x41d4d93a, 0x41d4db4e, 0x41d4db62.
  *assembly (stubs decoded by hand, matched to JUMP_SLOT relocs)*
- **Fix (`patches/shuffle-random.json`):** those five calls ask `mediaCount` instead (whole list; next/previous take the
  existing `count <= perPage` path at 0x41d4cdbe); the fill loop appends into `this+0x18` (0x41d4d96a `2846`->`3046`); the
  draw loop 0x41d4d97a..0x41d4da06 becomes a call to an in-place Fisher-Yates (xorshift32, seed `QTime::currentTime()` ms
  XOR the list's heap address) with no RW state; the list `qDebug()` at 0x41d4da5a is skipped (`b 0x41d4db0c`). Build
  `0db20b428ce8d1dbf27a9d994b0d5679`, same size, 157 bytes differ, all at those sites. *parsed (tests)*
- **Host checks:** the cave's bytes, run in a small Thumb-2 interpreter, give exactly the Python model's permutation and
  restore r4-r6/sp; the model is uniform (chi-square) and changes with the time. *host check*
- **Delivery:** `/media/flash/nvm/libapis.so.1` via `tools/usb-patch/reskin/reskin.sh` (patcher v1.8.0 card "Random
  Shuffle Play"). The `libapis` nvm override itself was proven on the unit (reverse-guideline test, 2026-10-26). The
  2026-12-02 snapshot shows no `libapis.so.1` in nvm. *runtime*. Same file as `tools/usb-patch/guideline`.
- **Not verified:** anything on the unit (randomness heard, next/previous, rebuild time on a large stick).

## 22. Audio fixes: EQ User curve, filter off, DPS (2026-12-03, built offline, not on the unit; detail in `docs/discoveries/audio-fixes.md`)
### 22.1 EQ User curve (corrects the fix idea in 5.4)
- `audio.EQ.custom` is the *current* curve, not only User: boot (`libsetupmodule` `exeSetupEq` 0xa9d4) reads it
  (key GOT 0x198f0 at 0xaa1c) and applies it with `setEqGain` (0xabba) whatever the mode, and both views save the
  chosen preset into it (`ComEqView::btnEqRelseaseSlot` 0xacb6, `DspEQView::switchCurMode` 0x116f8). *assembly*
- `DspEQView` is created only when the DSP EQ tab is first opened (*decompiler*), so stopping preset saves would
  restore the User curve at boot under a preset name. User (mode 7) is read back from the same key (`readEqSetting`,
  ComEqView 0xa490 / DspEQView 0x11318), which is the bug.
- Fix: keep `audio.EQ.custom` as stock, also save User as `audio.EQ.user` and read User from it (fallback: stock key).
  Cave in each library's text-segment padding (0x23848 / 0x6fd2c), sites in `patches/eq-user-curve.json`. Builds
  libcomeqviews `78546592…`, libcomdspviews `acd5c007…` (stock `8e716bc4…` / `12a364db…`). *parsed (tests)*
### 22.2 High-/low-pass off (Bug 4 in ROADMAP; corrects 5.9)
- The 20-band garbage is the unused type-6 bands; those sends succeed. The 8 `set eq failed` per boot are HPF/LPF with
  fc 0 from `SpeakerExec::onOffFilterSetting` (`libinfomodule` 0x41efa604, fc store 0x41efa650) ->
  `AUDIF_Set_Filter` 0x41efa59c -> `AUDIF_AppCmd(1)` -> `AudioControl::setFilter` (call 0x41efa3cc). *assembly + runtime*
- Fix in `libapis` `setFilter`: fc 0 -> type 0 "through" (0x41d4591e -> `bl` 12-byte cave at 0x41dbbb44). *assembly*
### 22.3 DPS (Bug 5 in ROADMAP)
- No DPS control exists in the UI; `libadriver` `AUDIF_DpsCmd` 0x1dcd0 always fails (DPS not built in). Callers:
  `exeBongiovi` (boot) and the VBass page's `exeDpsSetting`; both ignore the result. Fix: `setDpsEnable` 0x41d454c0 /
  `setDpsUserGain` 0x41d45760 -> `bx lr`. *assembly*
- `libapis.so.1` with shuffle + filter + DPS: `9f6fd347…`; without shuffle `65e83405…`. *parsed (tests)*
- **Not verified:** nothing of 22 has run on the unit; that type 0 on band 19 is accepted.

## 23. Screen brightness after a power cycle (2026-12-03, static analysis + earlier snapshots)
- **Save path works.** Pull-down slider (`libcomviews` `springframeForm`, item 2): dragging calls `SetupExec::exec_system_dimmer`
  (sets the level, no save); `valueSaveSlot` (on release) and the +/- buttons (`adjustControlChangeSlot` -> `valueSaveSlot`) call
  `exec_dimmer(int)` @ 0x41eedcc4, which saves `setupDimmerLevel` (`panel.DimmerLevel`). No other library calls the dimmer setters. *decompiler + nm*
- Each `DataSaveControl::saveSettingData` (libsysset 0x425db794) builds a `QSettings`, `setValue`, and destroys it, so the INI file is
  rewritten at once; no `fsync` (5.1), YAFFS2 then decides when it reaches NAND. *assembly*
- **Restore path works** with patch B: `loadSystemSettings` 0x41ef1fec `exec_dimmer(systemDimmer())` (0 -> default), then
  `exec_dimmer_state_only(saved state)`. Stock RstMemory path (dead with B) did `exec_dimmer(default)` = brightness reset. *assembly*
- **What changes the saved value:** `panel.DimmerLevel` is the level in effect, not the user's choice. Every day/night switch
  (`exec_dimmer_state` 0x41eee2e0; also `change_dimmer_state` 0x41eee538, the top-bar backlight tip) takes `systemDimmerValue()`, night =
  value/2 (0x41eee3b6, rounds down), day = value*2 capped at 0x20 (0x41eee3be), sets it and **saves** both `setupDimmerLevel` and
  `setupDimmerState` (keys resolved from the GOT, 0x41eee4dc/0x41eee530). *assembly*
- All callers of `exec_dimmer_state` are guarded by `getSystemDimmerState()` (`updateSystemILLActivation` 0x41ef363c / 0x41ef36e8,
  boot tail 0x41ef2106), so no repeated halving. *assembly*
- Consequences: (1) a level set at night above 16 comes back as 16 after one day (cap), a level set in the day comes back halved at night;
  odd levels lose 1 per round trip. (2) With the sun hook (20) the first switch after a boot that crosses sunrise/sunset rescales
  and saves at once, which looks like "not saved". (3) Patch C's restore (`exec_dimmer_state(0xa5)` then the tail's `0xa6`) did the
  same cap at every night boot.
- Snapshots: October 32 (day) / 16 (night); every 2026-12-02 snapshot `DimmerLevel=1`, `DimmerState=true`, already at 13:35, before the
  sun install. *runtime (keys only)*. How the level reached 1 is not shown by the data (user setting or rounding are both possible).
- **Not verified:** that the owner's symptom is (1)/(2) and not a write lost to a power cut within seconds of the change.

## 24. Stick script fixes from code review (2026-12-03, host tests only)
- `reskin.sh`: the payload dir is the wanted state. Install removes our nvm copies of sonames with no payload; nvm
  `libapis.so.1` is only replaced or removed when it is ours: md5 recorded in `nvm/reskin.owned` at install, or one of
  the 7 current patcher builds (`RESKIN_APIS_MD5`, for older installs); guideline's copy stays; `libcomeqviews` + `libcomdspviews` are checked together and installed both or neither, a failed second
  copy rolls the first back. A stick with nothing from the reskin card leaves the unit's reskin alone (`mode=status`).
- `patch.sh`: wallpapers are added before the library and pruned only after it is in place (a failed library copy
  no longer leaves the old library without its pictures); one space check covers wallpapers + library and counts only
  files not already installed.
- `sun_cave.S` `ill_filter`: passes a call only when `lr` is the sun's own return address (`ret_ill`), replacing the
  shared `from_sun` byte (race with an MCU event on another thread). Cave 244 -> 228 bytes; Berlin B+C+strings+sun
  `c830ac838bdd59641db9b35d0eb3da86`. *assembly + tests*
- Diagnostics export includes the md5 sidecars of all six reskin libraries.

## 25. Full patch set on the unit (2026-12-03, stick export `eanon-x3-diagnostics_last_patch.zip`)
Two boots: `6b24ee18` (install run at 14:31 by the unit's clock, which reads 2025) and `48e08100` (14:34, after car off/on). *runtime + owner observation*
- **Installed and mapped:** `x3patch` replaced the sun build `f1cc408d…` with `de39b05de3f607aa95983d40f8f490a9` (BUILD.txt: emperor-restore +
  daynight-sun Berlin + wallpapers + `tables_final.json`, no patch C, 743420 bytes) and installed `wallpaper/wp3.png` `7ece58c3…`, `wp4.png` `bed992e3…`.
  `reskin.sh` replaced `libcomviews` `1d6fe68e…` (Settings-tile test) with `73de3727…` (icons + clock) and added `libapis` `9f6fd347…`
  (shuffle + filter + DPS), `libcomeqviews` `78546592…`, `libcomdspviews` `acd5c007…`. In boot `48e08100` Launcher maps all six reskin
  libraries and `libinfomodule.so` from nvm. The stick ran the v1.9.0 scripts (no `reskin.owned` lines in the log); `9f6fd347…` is in
  v1.9.1's `RESKIN_APIS_MD5`, so a v1.9.1 stick treats it as its own.
- **Owner:** the wallpaper and the amber home icons work; the MP3 player shows cover art and tags (so ROADMAP's cover-art item is not a bug).
- **Filter off as through works:** `set eq failed` 8 times in boot `6b24ee18` (stock `libapis`), 0 in `48e08100`. *runtime*
- **DPS:** the driver's "check dps" line appears in neither boot's logcat, so the DPS fix cannot be seen in this export. *not verified*
- **No new errors:** the error-line summary of the two boots differs only by the 8 `set eq failed`, `recv failed` counts and one
  `init adc0_with_aec with driver failed` warning, which also appears in two 2026-12-02 snapshots before `libapis` was installed (stock noise).
- **Not observable yet:** shuffle (qDebug does not reach logcat), the EQ User curve (`audio.EQ.user` absent: User not edited since install;
  `system.EqMode=7` in both boots).
- **Dimmer keys:** boot `6b24ee18` (uptime 25 s, old sun build) `DimmerState=true`, `DimmerLevel=1`; boot `48e08100` `DimmerState=false`,
  `DimmerLevel=2`, and `system.IllCtrl=false` newly present (absent before). This matches one night -> day switch in the first boot,
  which doubles 1 -> 2 and saves (23). Whether the sun hook or the owner (the new `IllCtrl` key suggests the dimmer settings were opened)
  made it is not shown. *runtime (keys only)*

## 26. Theme colour chosen per stick (2026-12-03, patcher v1.10.0; host tests only, detail in `docs/discoveries/ui-resources.md`)
- `reskin_engine.build_reskin(accent=…)` and the wallpaper glow take any `rrggbb` with HSV value >= 0.45 (presets in
  `THEME_COLOURS`). Amber output is byte-identical to v1.9.1 (checked against the stock libraries). *host build*
- Non-amber home icons + clock do not fit libcomviews as RGBA PNGs (Teal/Red: "no room"); indexed PNGs with the same pixels
  do (~7 KB smaller), so the shadow falls back to them only when needed. *host build*
- Pale accents: recoloured pixels take the accent's saturation and are darkened by `0.55 + 0.45 * s`, so a White theme keeps
  white glyphs readable on its buttons. *host build + preview images*
