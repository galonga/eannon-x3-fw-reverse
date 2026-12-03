# Discoveries, one file per topic
Short, current summaries. Each links back to the evidence in `docs/FINDINGS.md`. Evidence levels:
*parsed / strings / decompiler / assembly / runtime / inferred*. Update the topic file and FINDINGS together.

| Topic | File | Status |
| --- | --- | --- |
| Emperor / DSP master not restored | [emperor-not-restored.md](emperor-not-restored.md) | patch B installed, unconfirmed |
| EQ restore gate, classic EQ screen | [eq-restore-gate.md](eq-restore-gate.md) | patch A held back |
| DSP page persistence, audio bugs | [dsp-persistence-and-audio-bugs.md](dsp-persistence-and-audio-bugs.md) | analysed, no fix |
| MCU protocol | [mcu-protocol.md](mcu-protocol.md) | static only |
| nvm library override | [nvm-library-override.md](nvm-library-override.md) | proven (stock copy) |
| UI strings / languages | [ui-string-tables.md](ui-string-tables.md) | built, unreviewed on unit |
| Wi-Fi AP, Android Auto, CarPlay | [wifi-ap-and-android-auto.md](wifi-ap-and-android-auto.md) | HT40 verified |
| Android Auto identity (Rolls-Royce) and AA settings | [android-auto-identity-and-settings.md](android-auto-identity-and-settings.md) | source found, untested |
| USB autorun hook | [usb-autorun-hook.md](usb-autorun-hook.md) | working |
| Firmware layout, storage, boot | [storage-and-boot.md](storage-and-boot.md) | parsed |
| MCU image header | [mcu-image-header.md](mcu-image-header.md) | decoded, payload encrypted |
| Reboot incident | [reboot-incident.md](reboot-incident.md) | mitigated |
| Date format YYYY-MM-DD to DD-MM-YYYY | [date-format-ddmmyyyy.md](date-format-ddmmyyyy.md) | parked: nvm override does not load plugins |
| Automatic DST / region timezone | [auto-dst-region.md](auto-dst-region.md) | analysed, nothing run |
| Reverse-camera guide lines | [reverse-camera-guide-lines.md](reverse-camera-guide-lines.md) | analysed, untested on unit |
| Day/night (dimmer state) stale vs headlights | [day-night-ill.md](day-night-ill.md) | patch C installed, works in the car |
| UI resources, reskin route | [ui-resources.md](ui-resources.md) | amber Settings + list highlight + home Settings tile installed, work on the unit |
| Shuffle play not random (unseeded, blocks of 80) | [shuffle.md](shuffle.md) | fix built (libapis), not on the unit |
| EQ User curve lost after a preset; HPF/LPF off refused; dead DPS calls | [audio-fixes.md](audio-fixes.md) | fixes built (EQ libs, libapis), not on the unit |
| Day/night by sunrise & sunset (place picked in the patcher) | [day-night-sun.md](day-night-sun.md) | installed (Berlin, no patch C), loaded; no sunrise/sunset transition observed yet |
