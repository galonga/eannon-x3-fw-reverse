"""Safe USB stick writer for Eanon X3 patch/diagnostic/uninstall sticks.

Rules enforced on every write:
  - All shell scripts, mode files, and .md5 files are written with LF (`\\n`) line endings
    (critical on Windows, where CRLF breaks BusyBox `/bin/sh` on the head unit).
  - Never deletes existing `diag/`, `x3patch/stock/`, `x3patch/previous_*`, or `log.txt`.
  - Verifies the MD5 of `libinfomodule.so` on disk immediately after writing.
  - Writes a clear `README_X3_PATCHER.txt` onto the stick with exact car instructions.
"""
from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

from .patch_engine import BuiltPayload, PatchSelection, build_libinfomodule
from .reskin_engine import (APIS, COMDSPVIEWS, COMEQVIEWS, COMVIEWS, COMWIDGETS, SETUPVIEWS, SPAPP_PATHS,
                            ReskinPayload, build_reskin, normalize_accent, stock_needed)
from .resources import gemn_auto_script, reskin_script, wifi40_script, x3patch_script

RESKIN_LIBS = tuple(SPAPP_PATHS)   # every library reskin.sh installs

class UndoGroup(NamedTuple):
    libs: tuple[str, ...]
    label: str      # Undo page checkbox (two lines)
    summary: str    # stick summary / README line


# what the Undo page can remove one by one (reskin.sh). One file can carry several fixes (libapis: shuffle +
# filter + DPS; libcomviews: home icons + clock), so they go together.
RESKIN_UNDO_GROUPS: dict[str, UndoGroup] = {
    "theme": UndoGroup(
        (SETUPVIEWS, COMWIDGETS, COMVIEWS),
        "Colour theme: Settings images, list highlight, home screen icons and clock\n"
        "Deletes libsetupviews.so.1, libcomwidgets.so.1 and libcomviews.so.1 from /media/flash/nvm (stock blue UI).",
        "Remove the colour theme (Settings images, list highlight, home icons, home clock): "
        "libsetupviews.so.1, libcomwidgets.so.1, libcomviews.so.1"),
    "apis": UndoGroup(
        (APIS,),
        "Random shuffle play, DSP high/low-pass 'off' fix, DPS calls off\n"
        "Deletes /media/flash/nvm/libapis.so.1 (one file for all three). A reverse guide-line copy from the "
        "guideline test script is left alone.",
        "Remove random shuffle + DSP filter-off + DPS-off fixes: libapis.so.1 "
        "(a reverse guide-line copy installed by guideline.sh is left alone)"),
    "eq": UndoGroup(
        (COMEQVIEWS, COMDSPVIEWS),
        "EQ User curve kept when a preset is chosen\n"
        "Deletes libcomeqviews.so.1 and libcomdspviews.so.1 from /media/flash/nvm (always both).",
        "Remove the EQ User curve fix: libcomeqviews.so.1 + libcomdspviews.so.1 (the saved audio.EQ.user key stays, unused)"),
}
assert sorted(n for g in RESKIN_UNDO_GROUPS.values() for n in g.libs) == sorted(RESKIN_LIBS)


class UsbWriteError(RuntimeError):
    """Raised when writing to the target USB stick fails verification."""


@dataclass
class WriteResult:
    action: str  # "install", "read_from_car", "uninstall"
    usb_root: str
    files_written: list[str]
    payload: Optional[BuiltPayload]
    summary_lines: list[str]
    car_steps: list[str]
    reskin: Optional[ReskinPayload] = None


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    path.write_bytes(normalized.encode("utf-8"))


def _write_base_scripts(root: Path) -> list[str]:
    written: list[str] = []
    targets = [
        (root / "gemn_auto.sh", gemn_auto_script()),
        (root / "x3patch" / "patch.sh", x3patch_script()),
        (root / "wifi40" / "wifi40.sh", wifi40_script()),
        (root / "reskin" / "reskin.sh", reskin_script()),
    ]
    for path, content in targets:
        _write_lf(path, content)
        written.append(str(path.relative_to(root)))
    return written


def _set_reskin_uninstall_list(root: Path, names: Optional[list[str]]) -> None:
    """reskin/uninstall.list: the sonames a `mode=uninstall` run removes; absent = all of them."""
    p = root / "reskin" / "uninstall.list"
    if names is None:
        if p.exists():
            p.unlink()
    else:
        _write_lf(p, "".join(f"{n}\n" for n in names))


def _clear_reskin_payload(root: Path, keep: tuple[str, ...] = ()) -> None:
    """Remove reskin payload files not selected now (reskin.sh installs every payload present)."""
    pdir = root / "reskin" / "payload"
    for name in RESKIN_LIBS:
        if name in keep:
            continue
        for p in (pdir / name, pdir / f"{name}.md5"):
            if p.exists():
                p.unlink()


def _write_reskin_payload(root: Path, payload: ReskinPayload) -> list[str]:
    pdir = root / "reskin" / "payload"
    pdir.mkdir(parents=True, exist_ok=True)
    _clear_reskin_payload(root, keep=tuple(payload.files))
    written: list[str] = []
    for name, data in payload.files.items():
        p = pdir / name
        p.write_bytes(data)
        disk_md5 = hashlib.md5(p.read_bytes()).hexdigest()
        if disk_md5 != payload.md5s[name]:
            raise UsbWriteError(f"USB write verification failed for {name}: wrote {payload.md5s[name]}, read back {disk_md5}")
        _write_lf(pdir / f"{name}.md5", payload.md5s[name] + "\n")
        written.extend([f"reskin/payload/{name}", f"reskin/payload/{name}.md5"])
    _write_lf(pdir / "BUILD.txt", payload.build_txt)
    written.append("reskin/payload/BUILD.txt")
    return written


def _set_extras_flag(root: Path, enabled: bool) -> list[str]:
    flag = root / "extras.flag"
    # Stale reboot-loop guard marker left by gemn_auto.sh if a previous extras run was cut short.
    running = root / "extras.running"
    if running.exists():
        running.unlink()
    if enabled:
        _write_lf(flag, "1\n")
        return ["extras.flag"]
    if flag.exists():
        flag.unlink()
    return []


def _format_instructions_file(title: str, summary: list[str], steps: list[str]) -> str:
    lines = [
        f"Eanon X3 Patcher — {title}",
        "=" * 54,
        "",
        "What is on this USB stick:",
    ]
    lines.extend(f"  - {s}" for s in summary)
    lines.extend(["", "What to do in your car:"])
    for i, step in enumerate(steps, 1):
        lines.append(f"  {i}. {step}")
    lines.extend(
        [
            "",
            "Safety notes:",
            "  - Your head unit's stock firmware in /application is NEVER modified.",
            "  - To revert everything at any time, use the 'Undo / Restore Stock' tab in",
            "    Eanon X3 Patcher and plug the USB stick in again.",
            "",
        ]
    )
    return "\n".join(lines)


def prepare_read_from_car_stick(
    usb_root: str | os.PathLike[str],
    diag_extras: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> WriteResult:
    """Prepare a 100% read-only USB stick that dumps stock libinfomodule.so + diagnostics."""
    root = Path(usb_root)
    if not root.is_dir():
        raise UsbWriteError(f"USB path does not exist or is not a folder: {root}")

    if progress:
        progress("Writing read-only diagnostic & stock-backup scripts...")
    written = _write_base_scripts(root)
    _write_lf(root / "x3patch" / "mode", "status\n")
    _write_lf(root / "wifi40" / "mode", "status\n")
    _write_lf(root / "reskin" / "mode", "status\n")
    _set_reskin_uninstall_list(root, None)
    written.extend(["x3patch/mode", "wifi40/mode", "reskin/mode"])
    written.extend(_set_extras_flag(root, diag_extras))

    wait_s = "90 seconds" if diag_extras else "45–60 seconds"
    summary = [
        "Mode: READ-ONLY (changes NOTHING on your head unit)",
        "Copies your unit's stock libinfomodule.so to x3patch/stock/ so patches can be built without a firmware zip",
        "Copies the stock UI libraries for the colour theme to reskin/stock/",
        "Collects diagnostic logs and settings snapshots into diag/",
    ]
    if diag_extras:
        summary.append("Includes deep hardware + 30-second input capture (extras.flag); not needed for random reboot reports")

    steps = [
        "Safely eject this USB stick from your computer.",
        "Turn on your car / Eanon X3 head unit and wait until the home screen is fully loaded.",
        f"Plug the USB stick into the X3's USB port and wait {wait_s}. Nothing appears on screen — it runs silently in the background.",
        "Unplug the USB stick and bring it back to your computer.",
        "Open Eanon X3 Patcher and select this USB drive — it will automatically detect your stock library and logs.",
    ]
    _write_lf(root / "README_X3_PATCHER.txt", _format_instructions_file("Read From Car & Diagnostics", summary, steps))
    written.append("README_X3_PATCHER.txt")
    if progress:
        progress("Done! Read-only USB stick is ready.")
    return WriteResult("read_from_car", str(root), written, None, summary, steps)


def prepare_install_stick(
    usb_root: str | os.PathLike[str],
    selection: PatchSelection,
    stock_bytes: Optional[bytes] = None,
    progress: Optional[Callable[[str], None]] = None,
    reskin_stock: Optional[dict[str, bytes]] = None,
) -> WriteResult:
    """Build selected patches and write an install USB stick.

    `reskin_stock` maps soname (`libsetupviews.so.1`, `libcomwidgets.so.1`, `libcomviews.so.1`, and
    `libhomelauncher.so` as a read-only source) to the verified stock X3_20250718 library, needed
    only when a reskin stage is selected.
    """
    selection.validate()
    root = Path(usb_root)
    if not root.is_dir():
        raise UsbWriteError(f"USB path does not exist or is not a folder: {root}")

    payload: Optional[BuiltPayload] = None
    if selection.needs_libinfomodule:
        if stock_bytes is None:
            raise UsbWriteError(
                "A verified stock libinfomodule.so (from firmware zip/image or your car stick) "
                "is required for the selected patches."
            )
        if progress:
            progress("Building patched libinfomodule.so...")
        payload = build_libinfomodule(stock_bytes, selection)

    reskin: Optional[ReskinPayload] = None
    if selection.needs_reskin:
        missing = [
            n for n in stock_needed(selection.reskin_settings, selection.reskin_highlight, selection.reskin_home,
                         selection.reskin_clock, selection.random_shuffle, selection.eq_user_curve,
                         selection.dps_off, selection.filter_off)
            if not (reskin_stock or {}).get(n)
        ]
        if missing:
            raise UsbWriteError(
                "The colour theme / audio fixes need the stock libraries " + ", ".join(missing) + " (X3_20250718). "
                "Load the firmware ZIP / ISPBOOOT.BIN in Step 1, or plug a read-only car stick into the car once "
                "so reskin/stock/ is filled."
            )
        if progress:
            progress("Building theme libraries (recolouring images)...")
        reskin = build_reskin(
            reskin_stock or {}, settings=selection.reskin_settings, highlight=selection.reskin_highlight,
            home=selection.reskin_home, clock=selection.reskin_clock, accent=selection.theme_accent,
            random_shuffle=selection.random_shuffle,
            eq_user=selection.eq_user_curve, dps_off=selection.dps_off, filter_off=selection.filter_off,
        )

    if progress:
        progress("Writing installer scripts (LF line endings)...")
    written = _write_base_scripts(root)

    summary: list[str] = []
    if payload is not None:
        payload_dir = root / "x3patch" / "payload"
        payload_dir.mkdir(parents=True, exist_ok=True)
        so_path = payload_dir / "libinfomodule.so"
        if progress:
            progress("Copying patched libinfomodule.so to USB stick...")
        so_path.write_bytes(payload.binary)
        # Read-back verification
        disk_md5 = hashlib.md5(so_path.read_bytes()).hexdigest()
        if disk_md5 != payload.md5:
            raise UsbWriteError(f"USB write verification failed: wrote {payload.md5}, read back {disk_md5}")
        _write_lf(payload_dir / "libinfomodule.so.md5", payload.md5 + "\n")
        _write_lf(payload_dir / "libinfomodule.so.stock_md5", payload.stock_md5 + "\n")
        _write_lf(payload_dir / "BUILD.txt", payload.build_txt)
        # extra nvm files (wallpapers): patch.sh installs exactly what is here and removes the rest
        wall_dir = payload_dir / "wallpaper"
        if wall_dir.exists():
            shutil.rmtree(wall_dir)
        for rel, data in sorted(payload.files.items()):
            p = payload_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            want = hashlib.md5(data).hexdigest()
            if hashlib.md5(p.read_bytes()).hexdigest() != want:
                raise UsbWriteError(f"USB write verification failed for {rel}")
            _write_lf(p.with_name(p.name + ".md5"), want + "\n")
            written.extend([f"x3patch/payload/{rel}", f"x3patch/payload/{rel}.md5"])
        _write_lf(root / "x3patch" / "mode", "install\n")
        written.extend(
            [
                "x3patch/payload/libinfomodule.so",
                "x3patch/payload/libinfomodule.so.md5",
                "x3patch/payload/libinfomodule.so.stock_md5",
                "x3patch/payload/BUILD.txt",
                "x3patch/mode",
            ]
        )
        summary.append(f"Target firmware: {payload.firmware.label}")
        if not payload.firmware.tested_on_unit:
            summary.append(
                "Note: this firmware port is disassembly-verified and untested on hardware — keep an Uninstall stick handy"
            )
        if selection.emperor_restore:
            summary.append("Patch B: Emperor / DSP Restore Fix (survives cold boots / MCU memory resets)")
        if selection.daynight_ill:
            summary.append("Patch C: Day/Night Mode follows live headlights (ILL) at startup")
        if selection.daynight_sun and selection.sun is not None:
            summary.append(
                f"Day/Night by sunrise & sunset (experimental): {selection.sun.describe()}; headlights no longer switch it"
            )
        for w in sorted(selection.wallpapers, key=lambda w: w.slot):
            summary.append(f"Wallpaper picker slot {w.slot}: {w.label} (file in /media/flash/nvm/wallpaper)")
        if selection.ui_strings:
            summary.append(f"UI Language String Fixes ({payload.strings_languages} languages updated)")
    else:
        _write_lf(root / "x3patch" / "mode", "status\n")
        written.append("x3patch/mode")

    if reskin is not None:
        if progress:
            progress("Copying theme libraries to USB stick...")
        written.extend(_write_reskin_payload(root, reskin))
        _write_lf(root / "reskin" / "mode", "install\n")
        _set_reskin_uninstall_list(root, None)
        colour = f"theme colour #{normalize_accent(selection.theme_accent)}"
        if selection.reskin_settings:
            summary.append(f"Theme (experimental): Settings images recoloured to the {colour} / graphite (libsetupviews)")
        if selection.reskin_highlight:
            summary.append(
                f"Theme (experimental): list highlight in the {colour} (libcomwidgets — loaded by the Launcher itself; "
                "keep an Uninstall stick handy)"
            )
        if selection.reskin_home:
            summary.append(
                f"Theme (experimental): home screen icons in the {colour} (libcomviews — loaded by the "
                "Launcher itself; keep an Uninstall stick handy)"
            )
        if selection.reskin_clock:
            summary.append(f"Theme (experimental): home screen clock digits in the {colour} (libcomviews)")
        if selection.random_shuffle:
            summary.append(
                "Random shuffle play (experimental): whole list, new order every time (libapis — loaded by the "
                "Launcher itself; keep an Uninstall stick handy)"
            )
        if selection.eq_user_curve:
            summary.append(
                "EQ User curve kept when a preset is chosen (experimental): libcomeqviews + libcomdspviews, "
                "new key audio.EQ.user"
            )
        if selection.filter_off:
            summary.append("DSP high/low-pass 'off' sent as through (experimental, libapis)")
        if selection.dps_off:
            summary.append("Dead DPS/Bongiovi calls skipped (experimental, libapis)")
        summary.append(
            "Colour theme / audio fix libraries not selected here are removed from the unit "
            "(the stick installs exactly this set)"
        )
    else:
        # nothing from the reskin card: leave whatever is installed alone (as x3patch does without a payload)
        _clear_reskin_payload(root)
        _write_lf(root / "reskin" / "mode", "status\n")
        summary.append("Colour theme / audio fixes: not changed on the unit (use Undo to remove them)")
    written.append("reskin/mode")

    if selection.wifi40:
        _write_lf(root / "wifi40" / "mode", "apply\n")
        summary.append("Wi-Fi 40 MHz (HT40) for smoother wireless Android Auto / CarPlay (with auto-undo)")
    else:
        _write_lf(root / "wifi40" / "mode", "status\n")
    written.append("wifi40/mode")

    written.extend(_set_extras_flag(root, selection.diag_extras))
    summary.append("Diagnostics logging enabled (diag/ snapshot on every plug-in)")
    if selection.diag_extras:
        summary.append("Deep hardware & 30-second UART/input capture enabled (extras.flag)")

    wait_s = "90 seconds" if selection.diag_extras else "60 seconds"
    steps = [
        "Safely eject this USB stick from your computer.",
        "Turn on your car / Eanon X3 head unit and wait until the home screen finishes loading.",
        f"Plug the USB stick into the X3's USB port and wait {wait_s}. Nothing appears on screen — it runs silently.",
        "Unplug the USB stick, then turn your car COMPLETELY OFF so the head unit does a full cold boot (wait ~1 minute, or until the unit fully powers down), then turn it back on.",
        "Once booted, plug the USB stick back into the X3 for 30–60 seconds so it logs verification (and runs the Wi-Fi 40 MHz health check if enabled).",
        "Bring the USB stick back to your computer and click 'Inspect USB Stick Now' in Eanon X3 Patcher to confirm everything loaded cleanly.",
    ]
    _write_lf(root / "README_X3_PATCHER.txt", _format_instructions_file("Install Patches", summary, steps))
    written.append("README_X3_PATCHER.txt")
    if progress:
        progress("USB stick verified and ready!")
    return WriteResult("install", str(root), written, payload, summary, steps, reskin)


def prepare_uninstall_stick(
    usb_root: str | os.PathLike[str],
    uninstall_lib: bool = True,
    undo_wifi40: bool = True,
    progress: Optional[Callable[[str], None]] = None,
    reskin_groups: Optional[Iterable[str]] = None,
) -> WriteResult:
    """Prepare a recovery/uninstall USB stick that removes selected overrides.

    `reskin_groups` picks keys of RESKIN_UNDO_GROUPS: None = all of them, empty = leave reskin alone.
    """
    groups = list(RESKIN_UNDO_GROUPS) if reskin_groups is None else list(dict.fromkeys(reskin_groups))
    unknown = [g for g in groups if g not in RESKIN_UNDO_GROUPS]
    if unknown:
        raise UsbWriteError(f"Unknown reskin undo group(s): {', '.join(unknown)}")
    undo_reskin = bool(groups)
    if not uninstall_lib and not undo_wifi40 and not undo_reskin:
        raise UsbWriteError("Select at least one patch to uninstall/undo.")
    root = Path(usb_root)
    if not root.is_dir():
        raise UsbWriteError(f"USB path does not exist or is not a folder: {root}")

    if progress:
        progress("Writing uninstall/recovery scripts...")
    written = _write_base_scripts(root)
    _write_lf(root / "x3patch" / "mode", "uninstall\n" if uninstall_lib else "status\n")
    _write_lf(root / "wifi40" / "mode", "undo\n" if undo_wifi40 else "status\n")
    _write_lf(root / "reskin" / "mode", "uninstall\n" if undo_reskin else "status\n")
    written.extend(["x3patch/mode", "wifi40/mode", "reskin/mode"])
    all_groups = undo_reskin and len(groups) == len(RESKIN_UNDO_GROUPS)
    if undo_reskin and not all_groups:
        _set_reskin_uninstall_list(root, [n for g in groups for n in RESKIN_UNDO_GROUPS[g].libs])
        written.append("reskin/uninstall.list")
    else:
        _set_reskin_uninstall_list(root, None)
    _set_extras_flag(root, False)

    summary: list[str] = []
    if uninstall_lib:
        summary.append(
            "Remove /media/flash/nvm/libinfomodule.so and /media/flash/nvm/wallpaper (restores stock Emperor restore, "
            "Day/Night, UI strings, wallpaper picker)"
        )
    if undo_wifi40:
        summary.append("Remove ht_capab from /media/flash/nvm/softap.conf (restores stock 20 MHz Wi-Fi AP)")
    if undo_reskin:
        summary.extend(RESKIN_UNDO_GROUPS[g].summary for g in groups)

    steps = [
        "Safely eject this USB stick from your computer.",
        "Turn on your car / Eanon X3 head unit (this works even if the UI screen failed to start).",
        "Plug the USB stick into the X3's USB port and wait 45 seconds.",
        "Unplug the USB stick, turn the car completely off, wait ~1 minute for a cold boot, then turn it back on.",
        "The selected patches are now back to stock. You can plug the stick back into your PC to verify in 'Check Status'.",
    ]
    _write_lf(root / "README_X3_PATCHER.txt", _format_instructions_file("Uninstall / Restore Stock", summary, steps))
    written.append("README_X3_PATCHER.txt")
    if progress:
        progress("Uninstall USB stick is ready!")
    return WriteResult("uninstall", str(root), written, None, summary, steps)


def clear_wifi40_auto_undone(usb_root: str | os.PathLike[str]) -> bool:
    """Delete wifi40/auto_undone if present so the user can retry Wi-Fi 40 MHz."""
    p = Path(usb_root) / "wifi40" / "auto_undone"
    if p.exists():
        p.unlink()
        return True
    return False
