"""Friendly step-by-step GUI for patching the Eanon X3 head unit via USB.

Designed for non-technical Windows users first (macOS/Linux supported too).
All heavy I/O runs on worker threads; UI updates are marshalled via `after(0, ...)`.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable, Optional

import customtkinter as ctk

from .. import __version__
from ..core.firmware import supported_firmware_summary
from ..core.patch_engine import PatchError, PatchSelection, SunConfig
from ..core import wallpaper as wallmod
from ..core.sun import DST_RULES, PLACES, build_table, place_by_name, table_summary
from ..core.reskin_engine import ALL_STOCK_PATHS as RESKIN_STOCK_PATHS, STOCK_MD5 as RESKIN_STOCK_MD5, THEME_COLOURS
from ..core.reskin_engine import ReskinError, normalize_accent, stock_needed
from ..core.squashfs import FirmwareError, StockLibraryResult, load_spapp_files, load_stock_libinfomodule
from ..core.stick_inspector import StickStatus, export_safe_diagnostics_zip, inspect_usb_stick
from ..core.usb_drives import DriveInfo, inspect_target_folder, list_usb_drives
from ..core.usb_writer import (
    RESKIN_UNDO_GROUPS,
    UsbWriteError,
    WriteResult,
    clear_wifi40_auto_undone,
    prepare_install_stick,
    prepare_read_from_car_stick,
    prepare_uninstall_stick,
)

# Visual palette (works cleanly in both Light and Dark mode)
ACCENT = ("#1d63dc", "#3b82f6")
ACCENT_HOVER = ("#154eb0", "#2563eb")
SUCCESS_BG = ("#e6f6ec", "#143523")
SUCCESS_FG = ("#116b35", "#6ee7a8")
WARN_BG = ("#fef3c7", "#3d2c0a")
WARN_FG = ("#92400e", "#fcd34d")
ERR_BG = ("#fee2e2", "#3f1515")
ERR_FG = ("#991b1b", "#fca5a5")
CARD_BG = ("#f4f6f9", "#1e222b")
MUTED_FG = ("#525d6e", "#9aa5b5")


def _fmt_offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    h, m = divmod(abs(minutes), 60)
    return f"{sign}{h}" + (f":{m:02d}" if m else "")


def _parse_offset(text: str) -> int:
    """'+1', '-5', '+5:30', '5.5' -> minutes."""
    t = text.strip().replace("UTC", "").replace(" ", "")
    if not t:
        raise ValueError("UTC offset is empty")
    sign = -1 if t.startswith("-") else 1
    t = t.lstrip("+-")
    if ":" in t:
        h, m = t.split(":", 1)
        return sign * (int(h) * 60 + int(m))
    return sign * round(float(t.replace(",", ".")) * 60)


def _default_place():
    """A place whose winter UTC offset matches this computer's, else the first one. Offline guess only."""
    import time
    std = -time.timezone // 60
    return next((p for p in PLACES if p.utc_offset_min == std), PLACES[0])


def _open_folder_in_file_manager(folder: Path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
    except OSError:
        pass


class X3PatcherApp(ctk.CTk):
    """Main window for the Eanon X3 Patcher."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")

        self.title(f"Eanon X3 USB Patcher  v{__version__}")
        self.geometry("1000x700")
        self.minsize(900, 620)

        # App state
        self._drives: list[DriveInfo] = []
        self._selected_drive: Optional[DriveInfo] = None
        self._stock_result: Optional[StockLibraryResult] = None
        self._reskin_stock: dict[str, bytes] = {}  # soname -> verified stock X3_20250718 UI library
        self._stick_status: Optional[StickStatus] = None
        self._last_write: Optional[WriteResult] = None
        self._busy = False

        # Tk variables
        self.var_drive_choice = ctk.StringVar(value="")
        self.var_patch_emperor = ctk.BooleanVar(value=True)
        self.var_patch_daynight = ctk.BooleanVar(value=True)
        self.var_patch_strings = ctk.BooleanVar(value=True)
        self.var_patch_sun = ctk.BooleanVar(value=False)
        default_place = _default_place()
        self.var_sun_place = ctk.StringVar(value=default_place.name)
        self.var_sun_lat = ctk.StringVar(value=f"{default_place.lat:.2f}")
        self.var_sun_lon = ctk.StringVar(value=f"{default_place.lon:.2f}")
        self.var_sun_utc = ctk.StringVar(value=_fmt_offset(default_place.utc_offset_min))
        self.var_sun_dst = ctk.StringVar(value=DST_RULES[default_place.dst][0])
        self.var_sun_clock_dst = ctk.BooleanVar(value=True)
        self.var_patch_wifi40 = ctk.BooleanVar(value=False)
        self.var_patch_reskin_settings = ctk.BooleanVar(value=False)
        self.var_patch_reskin_highlight = ctk.BooleanVar(value=False)
        self.var_patch_reskin_home = ctk.BooleanVar(value=False)
        self.var_patch_reskin_clock = ctk.BooleanVar(value=False)
        self.var_patch_wallpaper = ctk.BooleanVar(value=False)
        self.var_theme_colour = ctk.StringVar(value="Amber")   # a THEME_COLOURS name or "Custom…"
        self.var_theme_hex = ctk.StringVar(value=THEME_COLOURS["Amber"])
        self.var_patch_shuffle = ctk.BooleanVar(value=False)
        self.var_patch_audio = ctk.BooleanVar(value=False)
        self.var_audio_eq_user = ctk.BooleanVar(value=True)
        self.var_audio_filter_off = ctk.BooleanVar(value=True)
        self.var_audio_dps_off = ctk.BooleanVar(value=True)
        self.var_wall_own = ctk.StringVar(value="")   # path of the owner's picture for slot 4, "" = design
        self.var_diag_extras = ctk.BooleanVar(value=False)
        self.var_read_extras = ctk.BooleanVar(value=False)
        self.var_undo_lib = ctk.BooleanVar(value=True)
        self.var_undo_wifi40 = ctk.BooleanVar(value=True)
        self.var_undo_reskin = {g: ctk.BooleanVar(value=True) for g in RESKIN_UNDO_GROUPS}

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._pages: dict[str, ctk.CTkScrollableFrame] = {}

        self._build_layout()
        self._show_page("setup")
        self._refresh_drives()

    # ------------------------------------------------------------------ Layout
    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Left sidebar
        sidebar = ctk.CTkFrame(self, width=230, corner_radius=0)
        sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(6, weight=1)

        ctk.CTkLabel(
            sidebar,
            text="Eanon X3 Patcher",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, padx=20, pady=(22, 2), sticky="w")

        ctk.CTkLabel(
            sidebar,
            text="Supported: X3_20250718,\nX3_20250812 (Aug 2025)",
            font=ctk.CTkFont(size=12),
            text_color=MUTED_FG,
            justify="left",
        ).grid(row=1, column=0, padx=20, pady=(0, 20), sticky="w")

        nav_items = [
            ("setup", "1.  USB & Firmware"),
            ("patches", "2.  Select Patches"),
            ("status", "3.  Car Guide & Status"),
            ("undo", "4.  Undo / Restore"),
        ]
        for idx, (key, label) in enumerate(nav_items, start=2):
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                anchor="w",
                height=42,
                corner_radius=8,
                font=ctk.CTkFont(size=14, weight="bold"),
                fg_color="transparent",
                text_color=("gray15", "gray90"),
                hover_color=("gray84", "gray25"),
                command=lambda k=key: self._show_page(k),
            )
            btn.grid(row=idx, column=0, padx=14, pady=4, sticky="ew")
            self._nav_buttons[key] = btn

        # Bottom safety card + theme switch
        safe_box = ctk.CTkFrame(sidebar, fg_color=SUCCESS_BG, corner_radius=8)
        safe_box.grid(row=7, column=0, padx=14, pady=(10, 10), sticky="ew")
        ctk.CTkLabel(
            safe_box,
            text="100% Reversible\nStock firmware in your head\nunit is never modified.",
            font=ctk.CTkFont(size=11),
            text_color=SUCCESS_FG,
            justify="left",
        ).pack(padx=10, pady=8, anchor="w")

        theme_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        theme_row.grid(row=8, column=0, padx=14, pady=(0, 14), sticky="ew")
        ctk.CTkLabel(theme_row, text="Theme:", font=ctk.CTkFont(size=12), text_color=MUTED_FG).pack(side="left")
        theme_menu = ctk.CTkOptionMenu(
            theme_row,
            values=["System", "Light", "Dark"],
            width=110,
            height=28,
            command=lambda m: ctk.set_appearance_mode(m.lower()),
        )
        theme_menu.set("System")
        theme_menu.pack(side="right")

        # Main content container
        self._content = ctk.CTkFrame(self, fg_color="transparent")
        self._content.grid(row=0, column=1, sticky="nsew", padx=16, pady=(14, 6))
        self._content.grid_columnconfigure(0, weight=1)
        self._content.grid_rowconfigure(0, weight=1)

        # Build all 4 pages
        self._pages["setup"] = self._build_setup_page(self._content)
        self._pages["patches"] = self._build_patches_page(self._content)
        self._pages["status"] = self._build_status_page(self._content)
        self._pages["undo"] = self._build_undo_page(self._content)

        # Bottom status bar
        bar = ctk.CTkFrame(self, height=38, corner_radius=0)
        bar.grid(row=1, column=1, sticky="ew")
        bar.grid_columnconfigure(0, weight=1)
        self._status_label = ctk.CTkLabel(bar, text="Ready — start by selecting your USB stick.", anchor="w", font=ctk.CTkFont(size=12))
        self._status_label.grid(row=0, column=0, padx=16, pady=6, sticky="ew")
        self._progress = ctk.CTkProgressBar(bar, width=160, mode="indeterminate")
        self._progress.grid(row=0, column=1, padx=16, pady=6)
        self._progress.grid_remove()

    def _show_page(self, key: str) -> None:
        for k, frame in self._pages.items():
            if k == key:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_forget()
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(fg_color=ACCENT, text_color="white", hover_color=ACCENT_HOVER)
            else:
                btn.configure(fg_color="transparent", text_color=("gray15", "gray90"), hover_color=("gray84", "gray25"))

    # ------------------------------------------------------------ Page 1: Setup
    def _build_setup_page(self, parent: ctk.CTkFrame) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(page, text="Step 1: USB Stick & Stock Firmware", font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ctk.CTkLabel(
            page,
            text="Plug a FAT32 USB flash drive into your computer, then choose how to supply your unit's stock library.",
            font=ctk.CTkFont(size=13),
            text_color=MUTED_FG,
            wraplength=700,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(0, 14))

        # --- Card A: USB Drive Picker ---
        card_usb = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        card_usb.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        card_usb.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(card_usb, text="A. Select your USB Stick (FAT32 / MBR)", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, padx=16, pady=(14, 6), sticky="w"
        )

        row_drive = ctk.CTkFrame(card_usb, fg_color="transparent")
        row_drive.grid(row=1, column=0, padx=16, pady=(0, 8), sticky="ew")
        row_drive.grid_columnconfigure(0, weight=1)

        self._drive_menu = ctk.CTkOptionMenu(
            row_drive,
            variable=self.var_drive_choice,
            values=["No removable USB drives found"],
            command=self._on_drive_selected,
            height=36,
        )
        self._drive_menu.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        ctk.CTkButton(row_drive, text="Refresh", width=90, height=36, command=self._refresh_drives).grid(
            row=0, column=1, padx=(0, 8)
        )
        ctk.CTkButton(
            row_drive,
            text="Browse Folder...",
            width=125,
            height=36,
            fg_color="transparent",
            border_width=1,
            text_color=("gray15", "gray90"),
            command=self._browse_usb_folder,
        ).grid(row=0, column=2)

        self._usb_banner = ctk.CTkLabel(
            card_usb,
            text="",
            font=ctk.CTkFont(size=12),
            corner_radius=8,
            wraplength=680,
            justify="left",
            anchor="w",
            padx=12,
            pady=8,
        )
        self._usb_banner.grid(row=2, column=0, padx=16, pady=(0, 14), sticky="ew")
        self._usb_banner.grid_remove()

        # --- Card B: Firmware Source ---
        card_fw = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        card_fw.grid(row=3, column=0, sticky="ew", pady=(0, 14))
        card_fw.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(card_fw, text="B. Stock Firmware Library (libinfomodule.so)", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, padx=16, pady=(14, 4), sticky="w"
        )
        ctk.CTkLabel(
            card_fw,
            text="Because copyrighted firmware files aren't bundled in this app, choose either Option 1 (firmware zip/image) "
            "or Option 2 (read safely from your car first). If you only want Wi-Fi 40 MHz or Diagnostics, you can skip straight to Step 2.",
            font=ctk.CTkFont(size=12),
            text_color=MUTED_FG,
            wraplength=680,
            justify="left",
        ).grid(row=1, column=0, padx=16, pady=(0, 10), sticky="w")

        self._fw_status_label = ctk.CTkLabel(
            card_fw,
            text="Status: Not loaded yet (needed for Emperor Restore, Day/Night ILL, and UI Strings)",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=WARN_BG,
            text_color=WARN_FG,
            corner_radius=8,
            wraplength=680,
            justify="left",
            anchor="w",
            padx=12,
            pady=8,
        )
        self._fw_status_label.grid(row=2, column=0, padx=16, pady=(0, 12), sticky="ew")

        # Option 1 row
        opt1 = ctk.CTkFrame(card_fw, fg_color=("white", "#262b36"), corner_radius=10)
        opt1.grid(row=3, column=0, padx=16, pady=(0, 10), sticky="ew")
        opt1.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(opt1, text="Option 1: I have the firmware file on my PC", font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, padx=14, pady=(10, 2), sticky="w"
        )
        ctk.CTkLabel(
            opt1,
            text="Accepts firmware ZIP (e.g. X3_20250718.zip), ISPBOOOT.BIN, spapp.bin, or stock libinfomodule.so (Jul 2025 / Aug 12 2025). Extracted automatically — no extra tools needed.",
            font=ctk.CTkFont(size=12),
            text_color=MUTED_FG,
            wraplength=500,
            justify="left",
        ).grid(row=1, column=0, padx=14, pady=(0, 10), sticky="w")
        ctk.CTkButton(opt1, text="Choose Firmware File...", width=180, height=36, command=self._choose_firmware_file).grid(
            row=0, column=1, rowspan=2, padx=14, pady=10
        )

        # Option 2 row
        opt2 = ctk.CTkFrame(card_fw, fg_color=("white", "#262b36"), corner_radius=10)
        opt2.grid(row=4, column=0, padx=16, pady=(0, 14), sticky="ew")
        opt2.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            opt2,
            text="Option 2: I don't have the firmware file — read it safely from my car (also collects logs)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, padx=14, pady=(10, 2), sticky="w")
        ctk.CTkLabel(
            opt2,
            text="Prepares a 100% read-only USB stick. Plug it into your Eanon X3 for ~60 seconds, then plug it back into your PC. "
            "This app will auto-detect your stock library and diagnostic logs!",
            font=ctk.CTkFont(size=12),
            text_color=MUTED_FG,
            wraplength=490,
            justify="left",
        ).grid(row=1, column=0, padx=14, pady=(0, 6), sticky="w")
        ctk.CTkCheckBox(
            opt2,
            text="Include deep hardware & 30s input capture (developer use only; leave off for reboot / reset reports)",
            variable=self.var_read_extras,
            font=ctk.CTkFont(size=11),
        ).grid(row=2, column=0, columnspan=2, padx=14, pady=(0, 10), sticky="w")
        ctk.CTkButton(
            opt2,
            text="Prepare Read-Only\nCar Stick",
            width=180,
            height=44,
            command=self._prepare_read_only_stick,
        ).grid(row=0, column=1, rowspan=2, padx=14, pady=10)

        # Next button
        btn_row = ctk.CTkFrame(page, fg_color="transparent")
        btn_row.grid(row=4, column=0, sticky="ew", pady=(4, 12))
        ctk.CTkButton(
            btn_row,
            text="Continue to Step 2: Select Patches  →",
            height=42,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=lambda: self._show_page("patches"),
        ).pack(side="right")

        return page

    # ---------------------------------------------------------- Page 2: Patches
    def _build_patches_page(self, parent: ctk.CTkFrame) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(page, text="Step 2: Choose Your Patches", font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ctk.CTkLabel(
            page,
            text="Toggle the fixes you want installed on your Eanon X3. Every patch is reversible with Step 4 (Undo / Restore).",
            font=ctk.CTkFont(size=13),
            text_color=MUTED_FG,
            wraplength=700,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(0, 14))

        def add_patch_card(
            row: int,
            title: str,
            badge: str,
            desc: str,
            var: ctk.BooleanVar,
            cmd: Optional[Callable[[], None]] = None,
            warn: bool = False,
        ) -> ctk.CTkFrame:
            card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
            card.grid(row=row, column=0, sticky="ew", pady=(0, 10))
            card.grid_columnconfigure(0, weight=1)

            hdr = ctk.CTkFrame(card, fg_color="transparent")
            hdr.grid(row=0, column=0, padx=16, pady=(12, 2), sticky="w")
            ctk.CTkLabel(hdr, text=title, font=ctk.CTkFont(size=15, weight="bold")).pack(side="left")
            ctk.CTkLabel(
                hdr,
                text=f"  {badge}  ",
                font=ctk.CTkFont(size=11, weight="bold"),
                fg_color=WARN_BG if warn else SUCCESS_BG,
                text_color=WARN_FG if warn else SUCCESS_FG,
                corner_radius=6,
            ).pack(side="left", padx=(10, 0))

            ctk.CTkLabel(
                card,
                text=desc,
                font=ctk.CTkFont(size=12),
                text_color=MUTED_FG,
                wraplength=580,
                justify="left",
            ).grid(row=1, column=0, padx=16, pady=(2, 12), sticky="w")

            sw = ctk.CTkSwitch(card, text="", variable=var, width=52, command=cmd)
            sw.grid(row=0, column=1, rowspan=2, padx=18, pady=12)
            return card

        add_patch_card(
            2,
            "Emperor / DSP Restore Fix (Patch B)",
            "Recommended • Needs Firmware",
            "Stops the head unit from discarding saved Emperor / DSP sound settings after a cold boot or MCU memory reset "
            "(libinfomodule.so 1-byte fix, loaded via /media/flash/nvm override).",
            self.var_patch_emperor,
            cmd=self._on_emperor_toggled,
        )
        add_patch_card(
            3,
            "Day / Night Follows Headlights at Boot (Patch C)",
            "Tested • Requires Patch B",
            "Fixes the screen getting stuck in dim Night mode at startup after being parked with headlights on. "
            "Lets the live headlight (ILL) signal decide day/night instead of restoring a stale night state.",
            self.var_patch_daynight,
            cmd=self._on_daynight_toggled,
        )
        sun_card = add_patch_card(
            4,
            "Day / Night by Sunrise & Sunset",
            "Experimental • Untested • Requires Patch B",
            "Switches day/night mode (and CarPlay / Android Auto night mode) at sunrise and sunset for the place below, "
            "instead of following the headlights. The unit has no GPS, so pick the place here. Tapping the backlight icon "
            "still overrides it until the next sunrise or sunset.",
            self.var_patch_sun,
            cmd=self._on_sun_toggled,
            warn=True,
        )
        self._build_sun_controls(sun_card)
        add_patch_card(
            5,
            "UI Language & Translation Fixes",
            "20 Languages • Needs Firmware",
            "Fixes mistranslated, truncated, and awkward menu strings across 20 built-in UI languages (including English).",
            self.var_patch_strings,
        )
        add_patch_card(
            6,
            "Wi-Fi 40 MHz for Wireless Android Auto / CarPlay (wifi40)",
            "Verified • No Firmware Needed",
            "Upgrades the head unit's 5 GHz Wi-Fi AP from 20 MHz to 40 MHz (HT40) for smoother wireless projection. "
            "Includes an automatic safety self-undo if hostapd fails to start on the next cold boot.",
            self.var_patch_wifi40,
        )
        self._build_theme_colour_row(page, 7)
        add_patch_card(
            8,
            "Colour Theme: Settings Screens",
            "Experimental • Works on one unit • X3_20250718 only",
            "Recolours the blue accents in the Settings screens to the theme colour, and the steel-blue panels to neutral "
            "graphite (toggles, selected rows, icons). Only images change; the colour-picker swatches stay true. "
            "Installed as a /media/flash/nvm/libsetupviews.so.1 override. Try this on its own first.",
            self.var_patch_reskin_settings,
            warn=True,
        )
        add_patch_card(
            9,
            "Colour Theme: List Highlight",
            "Experimental • Works on one unit • Launcher library",
            "Changes the cyan highlight of selected list rows to the theme colour (3 bytes in libcomwidgets.so.1). The Launcher "
            "itself loads this library, so only add it after the Settings theme worked, and keep an Uninstall stick handy.",
            self.var_patch_reskin_highlight,
            warn=True,
        )
        home_card = add_patch_card(
            10,
            "Colour Theme: Home Screen Icons",
            "Experimental • Works on one unit • Launcher library",
            "The home screen tiles get symbols in the theme colour (Android Auto and CarPlay keep their own colours). "
            "The home screen can't be replaced from nvm, so the icons are added to libcomviews.so.1, which the Launcher "
            "loads first; amber icons work this way on a unit. Keep an Uninstall stick handy.",
            self.var_patch_reskin_home,
            warn=True,
        )
        ctk.CTkCheckBox(
            home_card, text="Also colour the home screen clock digits", variable=self.var_patch_reskin_clock,
        ).grid(row=2, column=0, columnspan=2, padx=16, pady=(0, 12), sticky="w")

        wall_card = add_patch_card(
            11,
            "Charcoal Wallpapers",
            "Experimental • Works on one unit • X3_20250718 • libinfomodule",
            "Replaces the two colourful wallpapers in the picker (slot 3 pastel, slot 4 bokeh) with a charcoal one and a "
            "charcoal one with a faint glow in the theme colour; slots 1, 2 and 5 stay stock. The wallpaper is the background of most "
            "screens. The images go to /media/flash/nvm/wallpaper and are built into the same libinfomodule.so as "
            "Patch B, so keep your other library patches ticked. Choose it afterwards in Settings → Wallpaper.",
            self.var_patch_wallpaper,
            warn=True,
        )
        self._build_wallpaper_controls(wall_card)
        add_patch_card(
            12,
            "Random Shuffle Play",
            "Experimental • Untested • X3_20250718 • Launcher library",
            "Stock shuffle is never seeded, so it plays the same order after every start, and it only mixes songs "
            "within blocks of 80 that play one after another in folder order. This shuffles the whole list, in a new "
            "order each time shuffle is switched on or the list is reloaded (code change in libapis.so.1, which the "
            "Launcher loads). Keep an Uninstall stick handy.",
            self.var_patch_shuffle,
            warn=True,
        )
        audio_card = add_patch_card(
            13,
            "Audio Fixes",
            "Experimental • Untested • X3_20250718 • Launcher libraries",
            "Fixes in the EQ / DSP code; pick the ones you want below. Keep an Uninstall stick handy.",
            self.var_patch_audio,
            warn=True,
        )
        for i, (text, var) in enumerate((
            ("Keep the EQ User curve when you pick a preset (it is stored separately as audio.EQ.user; "
             "libcomeqviews + libcomdspviews)", self.var_audio_eq_user),
            ("Make high-/low-pass 'off' reach the DSP (stock sends a 0 Hz filter, which the DSP refuses; libapis)",
             self.var_audio_filter_off),
            ("Skip the dead DPS/Bongiovi calls (DPS is not in this audio driver; only removes errors; libapis)",
             self.var_audio_dps_off),
        )):
            ctk.CTkCheckBox(audio_card, text=text, variable=var).grid(
                row=2 + i, column=0, columnspan=2, padx=16, pady=(0, 12 if i == 2 else 4), sticky="w")

        # Diagnostics card (always included)
        diag_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        diag_card.grid(row=14, column=0, sticky="ew", pady=(0, 14))
        diag_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            diag_card,
            text="Diagnostics & Troubleshooting Logs (Always Included)",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, padx=16, pady=(12, 2), sticky="w")
        ctk.CTkLabel(
            diag_card,
            text="Every USB plug-in automatically records redacted logs into diag/ on the stick so you can verify patches "
            "or share logs if your unit reboots or resets.",
            font=ctk.CTkFont(size=12),
            text_color=MUTED_FG,
            wraplength=680,
            justify="left",
        ).grid(row=1, column=0, padx=16, pady=(2, 6), sticky="w")
        ctk.CTkCheckBox(
            diag_card,
            text="Enable deep hardware & 30-second input capture (extras.flag; developer use only, adds ~30s wait in car)",
            variable=self.var_diag_extras,
            font=ctk.CTkFont(size=12),
        ).grid(row=2, column=0, padx=16, pady=(2, 12), sticky="w")

        # Action buttons
        act_row = ctk.CTkFrame(page, fg_color="transparent")
        act_row.grid(row=15, column=0, sticky="ew", pady=(4, 14))
        ctk.CTkButton(
            act_row,
            text="←  Back to Step 1",
            height=42,
            fg_color="transparent",
            border_width=1,
            text_color=("gray15", "gray90"),
            command=lambda: self._show_page("setup"),
        ).pack(side="left")

        ctk.CTkButton(
            act_row,
            text="Build & Write to USB Stick",
            height=44,
            width=240,
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=self._build_and_write_usb,
        ).pack(side="right")

        return page

    # --------------------------------------------------- Page 3: Guide & Status
    def _build_status_page(self, parent: ctk.CTkFrame) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(page, text="Step 3: Car Instructions & Stick Status", font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ctk.CTkLabel(
            page,
            text="Follow the steps below in your car, then bring the USB stick back to inspect results or export safe logs.",
            font=ctk.CTkFont(size=13),
            text_color=MUTED_FG,
            wraplength=700,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(0, 12))

        # Instructions card
        self._guide_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        self._guide_card.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        self._guide_card.grid_columnconfigure(0, weight=1)

        self._guide_title = ctk.CTkLabel(
            self._guide_card,
            text="In-Car Instructions",
            font=ctk.CTkFont(size=15, weight="bold"),
        )
        self._guide_title.grid(row=0, column=0, padx=16, pady=(12, 4), sticky="w")

        self._guide_text = ctk.CTkLabel(
            self._guide_card,
            text=(
                "1. Prepare your USB stick in Step 1 (Read-Only) or Step 2 (Install Patches).\n"
                "2. Safely eject the USB stick and plug it into your Eanon X3 while booted on the home screen.\n"
                "3. Wait 60 seconds (runs silently in the background), unplug, and perform a full cold car off/on.\n"
                "4. Plug the stick back into the X3 for 30 seconds to verify, then bring it back here and click 'Inspect USB Stick Now'."
            ),
            font=ctk.CTkFont(size=12),
            wraplength=690,
            justify="left",
            anchor="w",
        )
        self._guide_text.grid(row=1, column=0, padx=16, pady=(0, 14), sticky="w")

        # Status Inspector card
        insp_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        insp_card.grid(row=3, column=0, sticky="ew", pady=(0, 14))
        insp_card.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(insp_card, fg_color="transparent")
        hdr.grid(row=0, column=0, padx=16, pady=(12, 8), sticky="ew")
        ctk.CTkLabel(hdr, text="USB Stick Status & Diagnostics", font=ctk.CTkFont(size=15, weight="bold")).pack(side="left")

        ctk.CTkButton(
            hdr,
            text="Export Safe Diagnostics (.zip)",
            width=210,
            height=34,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=self._export_diagnostics,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            hdr,
            text="Inspect USB Stick Now",
            width=165,
            height=34,
            command=self._inspect_current_stick,
        ).pack(side="right")

        self._status_summary_box = ctk.CTkTextbox(insp_card, height=130, font=ctk.CTkFont(size=12))
        self._status_summary_box.grid(row=1, column=0, padx=16, pady=(0, 8), sticky="ew")
        self._set_textbox(self._status_summary_box, "Select a USB stick in Step 1, then click 'Inspect USB Stick Now'.")

        self._retry_wifi_btn = ctk.CTkButton(
            insp_card,
            text="Clear Wi-Fi 40 MHz auto_undone flag (to retry)",
            fg_color=WARN_BG,
            text_color=WARN_FG,
            hover_color=("#fde68a", "#523b0e"),
            command=self._clear_wifi_auto_undo,
        )
        self._retry_wifi_btn.grid(row=2, column=0, padx=16, pady=(0, 8), sticky="w")
        self._retry_wifi_btn.grid_remove()

        ctk.CTkLabel(
            insp_card,
            text="Recent Car Log Output (x3patch / wifi40 / reskin / diag):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=MUTED_FG,
        ).grid(row=3, column=0, padx=16, pady=(4, 4), sticky="w")

        self._raw_log_box = ctk.CTkTextbox(insp_card, height=180, font=ctk.CTkFont(family="Consolas" if sys.platform == "win32" else "Menlo", size=11))
        self._raw_log_box.grid(row=4, column=0, padx=16, pady=(0, 14), sticky="ew")
        self._set_textbox(self._raw_log_box, "(No logs read yet.)")

        return page

    # ------------------------------------------------------------ Page 4: Undo
    def _build_undo_page(self, parent: ctk.CTkFrame) -> ctk.CTkScrollableFrame:
        page = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        page.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(page, text="Step 4: Undo Patches & Restore Stock", font=ctk.CTkFont(size=22, weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ctk.CTkLabel(
            page,
            text="Every patch installed by this tool lives in /media/flash/nvm and can be cleanly removed at any time.",
            font=ctk.CTkFont(size=13),
            text_color=MUTED_FG,
            wraplength=700,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(0, 14))

        card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        card.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(card, text="Choose what to revert on your Eanon X3:", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, padx=16, pady=(14, 10), sticky="w"
        )

        undo_items = [
            (self.var_undo_lib,
             "Library patches in libinfomodule.so: Emperor / DSP restore (B), Day/Night by headlights (C), "
             "Day/Night by sunrise & sunset, UI strings, wallpaper picker slots\n"
             "Deletes /media/flash/nvm/libinfomodule.so and /media/flash/nvm/wallpaper/. These share one file, so to "
             "drop only some of them build a new install stick in Step 2 without them."),
            (self.var_undo_wifi40,
             "Wi-Fi 40 MHz (wifi40)\n"
             "Removes the ht_capab line from /media/flash/nvm/softap.conf to return to stock 20 MHz."),
            *((self.var_undo_reskin[g], group.label) for g, group in RESKIN_UNDO_GROUPS.items()),
        ]
        for i, (var, text) in enumerate(undo_items, 1):
            ctk.CTkCheckBox(card, text=text, variable=var, font=ctk.CTkFont(size=13)).grid(
                row=i, column=0, padx=16, pady=(4, 12 if i < len(undo_items) else 14), sticky="w"
            )
        row = len(undo_items) + 1

        info = ctk.CTkFrame(card, fg_color=SUCCESS_BG, corner_radius=8)
        info.grid(row=row, column=0, padx=16, pady=(0, 14), sticky="ew")
        ctk.CTkLabel(
            info,
            text="Emergency recovery note: The USB autorun hook runs from Linux mdev independently of the Launcher UI. "
            "Even if the screen fails to start, plugging in an Uninstall stick removes the override cleanly.",
            font=ctk.CTkFont(size=12),
            text_color=SUCCESS_FG,
            wraplength=660,
            justify="left",
        ).pack(padx=12, pady=10, anchor="w")

        ctk.CTkButton(
            card,
            text="Prepare Uninstall / Recovery USB Stick",
            height=44,
            width=280,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color=("#b91c1c", "#dc2626"),
            hover_color=("#991b1b", "#b91c1b"),
            command=self._prepare_uninstall_stick,
        ).grid(row=row + 1, column=0, padx=16, pady=(0, 16), sticky="e")

        return page

    # ------------------------------------------------------------ Helpers
    @staticmethod
    def _set_textbox(box: ctk.CTkTextbox, text: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        if message:
            self._status_label.configure(text=message)
        if busy:
            self._progress.grid()
            self._progress.start()
        else:
            self._progress.stop()
            self._progress.grid_remove()

    def _run_bg(self, label: str, fn: Callable[[], object], on_done: Callable[[object], None]) -> None:
        if self._busy:
            return
        self._set_busy(True, label)

        def worker() -> None:
            try:
                res = fn()
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda e=exc: self._on_bg_error(e))
                return
            self.after(0, lambda r=res: self._finish_bg(r, on_done))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_bg(self, result: object, on_done: Callable[[object], None]) -> None:
        self._set_busy(False)
        on_done(result)

    def _on_bg_error(self, exc: Exception) -> None:
        self._set_busy(False, f"Error: {exc}")
        messagebox.showerror("Eanon X3 Patcher", str(exc))

    # ------------------------------------------------------------ Actions
    def _refresh_drives(self) -> None:
        self._drives = list_usb_drives()
        if self._drives:
            labels = [d.display_name for d in self._drives]
            self._drive_menu.configure(values=labels)
            self.var_drive_choice.set(labels[0])
            self._select_drive_obj(self._drives[0])
        else:
            self._drive_menu.configure(values=["No removable USB drives detected (click Refresh or Browse)"])
            self.var_drive_choice.set("No removable USB drives detected (click Refresh or Browse)")
            self._selected_drive = None
            self._usb_banner.configure(
                text="Plug in a FAT32 USB flash drive and click Refresh, or use 'Browse Folder...' to choose a folder.",
                fg_color=WARN_BG,
                text_color=WARN_FG,
            )
            self._usb_banner.grid()

    def _on_drive_selected(self, choice: str) -> None:
        for d in self._drives:
            if d.display_name == choice:
                self._select_drive_obj(d)
                return

    def _browse_usb_folder(self) -> None:
        folder = filedialog.askdirectory(title="Choose USB Drive or Target Folder")
        if not folder:
            return
        d = inspect_target_folder(folder)
        self._drives.append(d)
        self._drive_menu.configure(values=[x.display_name for x in self._drives])
        self.var_drive_choice.set(d.display_name)
        self._select_drive_obj(d)

    def _select_drive_obj(self, drive: DriveInfo) -> None:
        self._selected_drive = drive
        if drive.warning:
            self._usb_banner.configure(text=drive.warning, fg_color=ERR_BG, text_color=ERR_FG)
        elif drive.fat32_ok:
            free_mb = drive.free_bytes / (1024 * 1024)
            self._usb_banner.configure(
                text=f"FAT32 USB stick ready: {drive.path}  ({free_mb:,.0f} MB free)",
                fg_color=SUCCESS_BG,
                text_color=SUCCESS_FG,
            )
        else:
            self._usb_banner.configure(
                text=f"Target folder selected: {drive.path} (Make sure your car USB stick is formatted as FAT32 / MBR).",
                fg_color=WARN_BG,
                text_color=WARN_FG,
            )
        self._usb_banner.grid()
        self._inspect_current_stick(quiet=True)

    def _require_usb_ready(self) -> Optional[Path]:
        if self._selected_drive is None:
            messagebox.showwarning("Select a USB Stick", "Please select your USB drive in Step 1 first.")
            self._show_page("setup")
            return None
        if self._selected_drive.fat32_ok is False:
            ok = messagebox.askyesno(
                "Drive is not FAT32",
                f"{self._selected_drive.warning}\n\nDo you still want to write files to {self._selected_drive.path}?",
            )
            if not ok:
                return None
        return Path(self._selected_drive.path)

    def _choose_firmware_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Firmware ZIP, ISPBOOOT.BIN, spapp.bin, or stock libinfomodule.so",
            filetypes=[
                ("Eanon X3 Firmware / Library", "*.zip *.BIN *.bin *.so"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return

        def work() -> tuple[StockLibraryResult, dict[str, bytes]]:
            prog = lambda msg: self.after(0, lambda m=msg: self._status_label.configure(text=m))  # noqa: E731
            res = load_stock_libinfomodule(path, progress=prog)
            ui_libs: dict[str, bytes] = {}
            try:
                found = load_spapp_files(path, list(RESKIN_STOCK_PATHS.values()), progress=prog)
            except FirmwareError:
                found = {}
            for name, rel in RESKIN_STOCK_PATHS.items():
                data = found.get(rel)
                if data is not None and hashlib.md5(data).hexdigest() == RESKIN_STOCK_MD5[name]:
                    ui_libs[name] = data
            return res, ui_libs

        def done(pair: object) -> None:
            res, ui_libs = pair  # type: ignore[misc]
            if ui_libs:
                self._reskin_stock.update(ui_libs)
            self._on_firmware_loaded(res)

        self._run_bg("Inspecting firmware file...", work, done)

    def _on_firmware_loaded(self, res: object) -> None:
        assert isinstance(res, StockLibraryResult)
        if res.is_supported and res.firmware is not None:
            fw = res.firmware
            note = "" if fw.tested_on_unit else " — disassembly-verified, first on-unit test"
            self._stock_result = res
            self._fw_status_label.configure(
                text=f"Stock library READY: {fw.label} ({res.source_kind.upper()} verified — MD5 {res.md5}{note})",
                fg_color=SUCCESS_BG,
                text_color=SUCCESS_FG,
            )
            extra = (
                f" Colour theme UI libraries: {len(self._reskin_stock)} of {len(RESKIN_STOCK_PATHS)} verified."
                if self._reskin_stock else ""
            )
            self._status_label.configure(text=f"Stock {fw.name} libinfomodule.so verified and loaded!{extra}")
        else:
            self._stock_result = None
            self._fw_status_label.configure(
                text=(
                    f"UNSUPPORTED BUILD: extracted libinfomodule.so MD5 is {res.md5}. "
                    "Refusing to patch an unverified firmware build."
                ),
                fg_color=ERR_BG,
                text_color=ERR_FG,
            )
            messagebox.showerror(
                "Unsupported Firmware Version",
                f"The extracted libinfomodule.so has MD5:\n{res.md5}\n\n"
                f"Supported stock MD5s:\n{supported_firmware_summary()}\n\n"
                "To keep your head unit safe, this app will not patch an unverified firmware build. "
                "You can still use Wi-Fi 40 MHz or prepare a read-only Diagnostics Stick to share logs and stock libinfomodule.so on GitHub.",
            )

    def _theme_accent(self) -> str:
        """The chosen theme colour as rrggbb; ReskinError for a bad custom value."""
        name = self.var_theme_colour.get()
        return normalize_accent(THEME_COLOURS.get(name, self.var_theme_hex.get()))

    def _build_theme_colour_row(self, page: ctk.CTkScrollableFrame, row: int) -> None:
        """One colour for the four theme cards and the wallpaper glow, chosen when the stick is made."""
        card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=12)
        card.grid(row=row, column=0, sticky="ew", pady=(0, 10))
        ctk.CTkLabel(card, text="Theme colour", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, padx=16, pady=(12, 2), sticky="w")
        ctk.CTkLabel(
            card,
            text="Used by the colour theme cards below and the wallpaper glow. Amber is the one tested on a unit; "
            "the others are built the same way. To change it later, make a new stick with the same cards ticked.",
            font=ctk.CTkFont(size=12), text_color=MUTED_FG, wraplength=640, justify="left",
        ).grid(row=1, column=0, columnspan=4, padx=16, pady=(2, 6), sticky="w")
        custom = "Custom…"
        entry = ctk.CTkEntry(card, textvariable=self.var_theme_hex, width=90, placeholder_text="rrggbb")
        swatch = ctk.CTkLabel(card, text="", width=44, height=26, corner_radius=6)
        note = ctk.CTkLabel(card, text="", text_color=ERR_FG, font=ctk.CTkFont(size=12))

        def refresh(*_a) -> None:
            name = self.var_theme_colour.get()
            if name in THEME_COLOURS and self.var_theme_hex.get() != THEME_COLOURS[name]:
                self.var_theme_hex.set(THEME_COLOURS[name])   # fires this again once, then equal
            entry.configure(state="normal" if name == custom else "disabled")
            try:
                swatch.configure(fg_color="#" + self._theme_accent())
                note.configure(text="")
            except ReskinError as e:
                swatch.configure(fg_color="transparent")
                note.configure(text=str(e).split(";")[0])

        ctk.CTkOptionMenu(card, values=[*THEME_COLOURS, custom], variable=self.var_theme_colour, width=130).grid(row=2, column=0, padx=(16, 8), pady=(0, 12), sticky="w")
        entry.grid(row=2, column=1, padx=(0, 8), pady=(0, 12), sticky="w")
        swatch.grid(row=2, column=2, padx=(0, 8), pady=(0, 12), sticky="w")
        note.grid(row=2, column=3, pady=(0, 12), sticky="w")
        self.var_theme_colour.trace_add("write", refresh)
        self.var_theme_hex.trace_add("write", refresh)
        refresh()

    def _build_wallpaper_controls(self, card: ctk.CTkFrame) -> None:
        box = ctk.CTkFrame(card, fg_color="transparent")
        box.grid(row=2, column=0, columnspan=2, padx=16, pady=(0, 12), sticky="ew")
        label = ctk.CTkLabel(box, text="", text_color=MUTED_FG)

        def refresh(*_a) -> None:
            p = self.var_wall_own.get()
            label.configure(text=f"Slot 4: your picture ({Path(p).name})" if p else
                            "Slot 4: horizon glow in the theme colour (built in)")

        def choose() -> None:
            path = filedialog.askopenfilename(
                title="Your wallpaper (exactly 1024 x 600, JPEG or PNG)",
                filetypes=[("JPEG / PNG", "*.jpg *.jpeg *.png"), ("All files", "*.*")],
            )
            if not path:
                return
            try:
                wallmod.own_picture(4, Path(path).read_bytes())
            except (OSError, wallmod.WallpaperError) as e:
                messagebox.showwarning("Charcoal Wallpapers", str(e))
                return
            self.var_wall_own.set(path)
            self.var_patch_wallpaper.set(True)
            refresh()

        def clear() -> None:
            self.var_wall_own.set("")
            refresh()

        ctk.CTkButton(box, text="Use my own picture for slot 4…", width=220, command=choose).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(box, text="Use built-in", width=110, command=clear).grid(row=0, column=1, padx=(8, 0), sticky="w")
        label.grid(row=1, column=0, columnspan=3, pady=(6, 0), sticky="w")
        refresh()

    def _on_emperor_toggled(self) -> None:
        if not self.var_patch_emperor.get() and self.var_patch_daynight.get():
            self.var_patch_daynight.set(False)
            self._status_label.configure(text="Day/Night ILL (Patch C) was turned off because it requires Emperor Restore (Patch B).")
        if not self.var_patch_emperor.get() and self.var_patch_sun.get():
            self.var_patch_sun.set(False)
            self._status_label.configure(text="Day/Night by sun was turned off because it requires Emperor Restore (Patch B).")

    def _build_sun_controls(self, card: ctk.CTkFrame) -> None:
        box = ctk.CTkFrame(card, fg_color="transparent")
        box.grid(row=2, column=0, columnspan=2, padx=16, pady=(0, 12), sticky="ew")
        ctk.CTkLabel(box, text="Place:").grid(row=0, column=0, sticky="w")
        ctk.CTkOptionMenu(
            box, values=[p.name for p in PLACES], variable=self.var_sun_place, width=300,
            command=lambda _v: self._on_sun_place(),
        ).grid(row=0, column=1, columnspan=5, padx=(6, 0), sticky="w")
        fields = (("Latitude", self.var_sun_lat), ("Longitude", self.var_sun_lon), ("UTC offset (winter)", self.var_sun_utc))
        for i, (label, var) in enumerate(fields):
            ctk.CTkLabel(box, text=label + ":").grid(row=1, column=2 * i, sticky="w", pady=(6, 0))
            e = ctk.CTkEntry(box, textvariable=var, width=80)
            e.grid(row=1, column=2 * i + 1, padx=(6, 12), sticky="w", pady=(6, 0))
            e.bind("<KeyRelease>", lambda _e: self._update_sun_preview())
        ctk.CTkLabel(box, text="Summer time:").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ctk.CTkOptionMenu(
            box, values=[v[0] for v in DST_RULES.values()], variable=self.var_sun_dst, width=300,
            command=lambda _v: self._update_sun_preview(),
        ).grid(row=2, column=1, columnspan=5, padx=(6, 0), sticky="w", pady=(6, 0))
        ctk.CTkCheckBox(
            box, text="I set the car clock to summer time in summer (by hand or via the phone)",
            variable=self.var_sun_clock_dst, command=self._update_sun_preview,
        ).grid(row=3, column=0, columnspan=6, sticky="w", pady=(6, 0))
        self._sun_preview = ctk.CTkLabel(box, text="", font=ctk.CTkFont(size=11), text_color=MUTED_FG,
                                         wraplength=640, justify="left")
        self._sun_preview.grid(row=4, column=0, columnspan=6, sticky="w", pady=(6, 0))
        self._update_sun_preview()

    def _on_sun_place(self) -> None:
        p = place_by_name(self.var_sun_place.get())
        self.var_sun_lat.set(f"{p.lat:.2f}")
        self.var_sun_lon.set(f"{p.lon:.2f}")
        self.var_sun_utc.set(_fmt_offset(p.utc_offset_min))
        self.var_sun_dst.set(DST_RULES[p.dst][0])
        self._update_sun_preview()

    def _sun_config(self) -> SunConfig:
        """SunConfig from the fields; raises PatchError with a readable message."""
        try:
            lat = float(self.var_sun_lat.get().replace(",", "."))
            lon = float(self.var_sun_lon.get().replace(",", "."))
            off = _parse_offset(self.var_sun_utc.get())
        except ValueError as e:
            raise PatchError(f"Check latitude, longitude and UTC offset (e.g. 52.52, 13.40, +1 or +5:30): {e}") from None
        dst = next(k for k, v in DST_RULES.items() if v[0] == self.var_sun_dst.get())
        name = self.var_sun_place.get()
        p = place_by_name(name)
        if (round(lat, 2), round(lon, 2), off, dst) != (round(p.lat, 2), round(p.lon, 2), p.utc_offset_min, p.dst):
            name = "Custom location"
        cfg = SunConfig(name, lat, lon, off, dst, self.var_sun_clock_dst.get())
        cfg.validate()
        return cfg

    def _update_sun_preview(self) -> None:
        try:
            cfg = self._sun_config()
            text = "Switch times (local clock): " + table_summary(cfg.table())
        except PatchError as e:
            text = str(e)
        self._sun_preview.configure(text=text)

    def _on_sun_toggled(self) -> None:
        if self.var_patch_sun.get() and not self.var_patch_emperor.get():
            self.var_patch_emperor.set(True)
            self._status_label.configure(text="Emperor Restore (Patch B) was enabled automatically because Day/Night by sun depends on it.")

    def _on_daynight_toggled(self) -> None:
        if self.var_patch_daynight.get() and not self.var_patch_emperor.get():
            self.var_patch_emperor.set(True)
            self._status_label.configure(text="Emperor Restore (Patch B) was enabled automatically because Day/Night ILL depends on it.")

    def _prepare_read_only_stick(self) -> None:
        usb = self._require_usb_ready()
        if usb is None:
            return
        extras = self.var_read_extras.get()

        def work() -> WriteResult:
            return prepare_read_from_car_stick(
                usb,
                diag_extras=extras,
                progress=lambda msg: self.after(0, lambda m=msg: self._status_label.configure(text=m)),
            )

        self._run_bg("Preparing read-only car stick...", work, self._on_write_complete)

    def _build_and_write_usb(self) -> None:
        usb = self._require_usb_ready()
        if usb is None:
            return

        sun_cfg: Optional[SunConfig] = None
        if self.var_patch_sun.get():
            try:
                sun_cfg = self._sun_config()
            except PatchError as e:
                messagebox.showwarning("Day / Night by Sunrise & Sunset", str(e))
                return

        walls: tuple = ()
        if self.var_patch_wallpaper.get():
            try:
                own = Path(self.var_wall_own.get()).read_bytes() if self.var_wall_own.get() else None
                walls = wallmod.default_set(own, self._theme_accent())
            except (OSError, wallmod.WallpaperError, ReskinError) as e:
                messagebox.showwarning("Charcoal Wallpapers", str(e))
                return
        theme_used = (self.var_patch_reskin_settings.get() or self.var_patch_reskin_highlight.get()
                      or self.var_patch_reskin_home.get() or self.var_patch_reskin_clock.get())
        try:
            accent = self._theme_accent() if theme_used else THEME_COLOURS["Amber"]
        except ReskinError as e:
            messagebox.showwarning("Theme colour", str(e))
            return

        sel = PatchSelection(
            emperor_restore=self.var_patch_emperor.get(),
            daynight_ill=self.var_patch_daynight.get(),
            ui_strings=self.var_patch_strings.get(),
            wifi40=self.var_patch_wifi40.get(),
            diag_extras=self.var_diag_extras.get(),
            reskin_settings=self.var_patch_reskin_settings.get(),
            reskin_highlight=self.var_patch_reskin_highlight.get(),
            reskin_home=self.var_patch_reskin_home.get(),
            reskin_clock=self.var_patch_reskin_clock.get(),
            theme_accent=accent,
            random_shuffle=self.var_patch_shuffle.get(),
            eq_user_curve=self.var_patch_audio.get() and self.var_audio_eq_user.get(),
            filter_off=self.var_patch_audio.get() and self.var_audio_filter_off.get(),
            dps_off=self.var_patch_audio.get() and self.var_audio_dps_off.get(),
            daynight_sun=self.var_patch_sun.get(),
            sun=sun_cfg,
            wallpapers=walls,
        )
        if not sel.needs_libinfomodule and not sel.wifi40 and not sel.needs_reskin:
            # Diagnostics-only stick!
            def work_diag() -> WriteResult:
                return prepare_read_from_car_stick(
                    usb,
                    diag_extras=sel.diag_extras,
                    progress=lambda msg: self.after(0, lambda m=msg: self._status_label.configure(text=m)),
                )

            self._run_bg("Preparing diagnostics-only USB stick...", work_diag, self._on_write_complete)
            return

        if sel.needs_libinfomodule and self._stock_result is None:
            messagebox.showwarning(
                "Stock Firmware Needed",
                "The selected library patches need your stock libinfomodule.so (X3_20250718 or X3_20250812).\n\n"
                "Go to Step 1 and either:\n"
                "  • Choose your firmware ZIP / ISPBOOOT.BIN / stock .so, OR\n"
                "  • Click 'Prepare Read-Only Car Stick' to dump it safely from your car first.",
            )
            self._show_page("setup")
            return

        if sel.needs_reskin:
            need = stock_needed(sel.reskin_settings, sel.reskin_highlight, sel.reskin_home, sel.reskin_clock,
                                sel.random_shuffle, sel.eq_user_curve, sel.dps_off, sel.filter_off)
            missing = [n for n in need if n not in self._reskin_stock]
            if missing:
                messagebox.showwarning(
                    "Stock UI Libraries Needed",
                    "The colour theme / audio fixes need these stock X3_20250718 libraries:\n  " + "\n  ".join(missing) + "\n\n"
                    "Go to Step 1 and either:\n"
                    "  • Choose your firmware ZIP / ISPBOOOT.BIN (a single .so file is not enough), OR\n"
                    "  • Plug a Read-Only Car Stick into the car once, then inspect it here (it copies them to reskin/stock/).",
                )
                self._show_page("setup")
                return

        stock_bytes = self._stock_result.data if self._stock_result else None
        reskin_stock = dict(self._reskin_stock)

        def work() -> WriteResult:
            return prepare_install_stick(
                usb,
                sel,
                stock_bytes=stock_bytes,
                progress=lambda msg: self.after(0, lambda m=msg: self._status_label.configure(text=m)),
                reskin_stock=reskin_stock,
            )

        self._run_bg("Building patches & writing USB stick...", work, self._on_write_complete)

    def _prepare_uninstall_stick(self) -> None:
        usb = self._require_usb_ready()
        if usb is None:
            return
        u_lib = self.var_undo_lib.get()
        u_wifi = self.var_undo_wifi40.get()
        groups = [g for g, var in self.var_undo_reskin.items() if var.get()]
        if not u_lib and not u_wifi and not groups:
            messagebox.showwarning("Nothing Selected", "Select at least one item to uninstall / undo.")
            return

        def work() -> WriteResult:
            return prepare_uninstall_stick(
                usb,
                uninstall_lib=u_lib,
                undo_wifi40=u_wifi,
                progress=lambda msg: self.after(0, lambda m=msg: self._status_label.configure(text=m)),
                reskin_groups=groups,
            )

        self._run_bg("Writing uninstall / recovery USB stick...", work, self._on_write_complete)

    def _on_write_complete(self, res: object) -> None:
        assert isinstance(res, WriteResult)
        self._last_write = res
        titles = {
            "install": "USB Stick Ready — Install Patches",
            "read_from_car": "USB Stick Ready — Read From Car (Read-Only)",
            "uninstall": "USB Stick Ready — Uninstall / Restore Stock",
        }
        self._guide_title.configure(text=titles.get(res.action, "USB Stick Ready"))
        body = ["What was written to your USB stick:"]
        body.extend(f"  • {s}" for s in res.summary_lines)
        if res.payload:
            body.append(f"  • Verified payload MD5: {res.payload.md5}")
        if res.reskin:
            for name, md5 in res.reskin.md5s.items():
                body.append(f"  • Verified {name} MD5: {md5}")
        body.append("")
        body.append("Steps to follow in your car:")
        for i, step in enumerate(res.car_steps, 1):
            body.append(f"  {i}. {step}")
        self._guide_text.configure(text="\n".join(body))
        self._status_label.configure(text=f"USB stick prepared successfully at {res.usb_root}")
        self._show_page("status")
        messagebox.showinfo(
            "USB Stick Ready!",
            f"Your USB stick at {res.usb_root} is ready.\n\n"
            "Safely eject the USB stick from your computer and follow the numbered steps in Step 3.",
        )

    def _inspect_current_stick(self, quiet: bool = False) -> None:
        if self._selected_drive is None:
            if not quiet:
                messagebox.showwarning("No USB Stick Selected", "Select your USB stick in Step 1 first.")
            return
        usb = Path(self._selected_drive.path)

        def work() -> tuple[StickStatus, Optional[StockLibraryResult]]:
            st = inspect_usb_stick(usb)
            auto_stock: Optional[StockLibraryResult] = None
            if st.stock_lib_path and st.stock_is_supported and self._stock_result is None:
                try:
                    auto_stock = load_stock_libinfomodule(st.stock_lib_path)
                except FirmwareError:
                    auto_stock = None
            for name, p in st.reskin_stock_paths.items():
                if name not in self._reskin_stock:
                    data = Path(p).read_bytes()
                    if hashlib.md5(data).hexdigest() == RESKIN_STOCK_MD5[name]:
                        self._reskin_stock[name] = data
            return st, auto_stock

        self._run_bg(
            "Inspecting USB stick...",
            work,
            lambda pair: self._on_inspect_done(pair, quiet=quiet),
        )

    def _on_inspect_done(self, pair: object, quiet: bool) -> None:
        st, auto_stock = pair  # type: ignore[misc]
        assert isinstance(st, StickStatus)
        self._stick_status = st

        if auto_stock is not None and auto_stock.is_supported and auto_stock.firmware is not None:
            fw = auto_stock.firmware
            note = "" if fw.tested_on_unit else " — disassembly-verified, first on-unit test"
            self._stock_result = auto_stock
            self._fw_status_label.configure(
                text=f"Auto-loaded stock library from USB stick: {fw.label} (MD5 {auto_stock.md5}{note})",
                fg_color=SUCCESS_BG,
                text_color=SUCCESS_FG,
            )
        elif st.stock_lib_path and not st.stock_is_supported and self._stock_result is None:
            self._fw_status_label.configure(
                text=(
                    f"Stock library found on stick, but MD5 ({st.stock_lib_md5}) is not a supported firmware yet. "
                    "Export diagnostics in Step 3 and attach x3patch/stock/libinfomodule.so on GitHub."
                ),
                fg_color=ERR_BG,
                text_color=ERR_FG,
            )

        self._set_textbox(self._status_summary_box, "\n".join(st.human_summary()))

        if st.wifi40_auto_undone:
            self._retry_wifi_btn.grid()
        else:
            self._retry_wifi_btn.grid_remove()

        log_sections: list[str] = []
        if st.x3patch_log_tail:
            log_sections.append("=== x3patch/log.txt (tail) ===\n" + st.x3patch_log_tail)
        if st.wifi40_log_tail:
            log_sections.append("=== wifi40/log.txt (tail) ===\n" + st.wifi40_log_tail)
        if st.reskin_log_tail:
            log_sections.append("=== reskin/log.txt (tail) ===\n" + st.reskin_log_tail)
        if st.diag_runs_tail:
            log_sections.append("=== diag/runs.txt (tail) ===\n" + st.diag_runs_tail)
        self._set_textbox(
            self._raw_log_box,
            "\n\n".join(log_sections) if log_sections else "(No car logs found on this USB stick yet.)",
        )
        if not quiet:
            self._status_label.configure(text=f"Inspected {st.usb_root}: {st.diag_snapshot_count} diagnostic snapshot(s).")

    def _clear_wifi_auto_undo(self) -> None:
        if self._selected_drive is None:
            return
        if clear_wifi40_auto_undone(self._selected_drive.path):
            messagebox.showinfo(
                "Cleared",
                "Removed wifi40/auto_undone. You can now re-enable Wi-Fi 40 MHz in Step 2 if you want to retry.",
            )
            self._inspect_current_stick(quiet=True)

    def _export_diagnostics(self) -> None:
        if self._selected_drive is None:
            messagebox.showwarning("No USB Stick Selected", "Select your USB stick in Step 1 first.")
            return
        usb = Path(self._selected_drive.path)
        default_dir = Path.home() / "Desktop"
        if not default_dir.is_dir():
            default_dir = Path.home()
        out_path = filedialog.asksaveasfilename(
            title="Save Safe Diagnostics ZIP",
            initialdir=str(default_dir),
            initialfile="eanon-x3-diagnostics.zip",
            defaultextension=".zip",
            filetypes=[("ZIP archive", "*.zip")],
        )
        if not out_path:
            return

        def work() -> tuple[Path, list[str]]:
            return export_safe_diagnostics_zip(usb, out_path)

        def done(res: object) -> None:
            zpath, files = res  # type: ignore[misc]
            self._status_label.configure(text=f"Exported {len(files)} redacted log file(s) to {zpath.name}")
            open_now = messagebox.askyesno(
                "Diagnostics Exported",
                f"Saved {len(files)} redacted diagnostic file(s) to:\n{zpath}\n\n"
                "Raw settings backups (nvm/*.ini), Wi-Fi passphrases, device names, and firmware binaries "
                "were excluded/redacted.\n\nOpen the folder so you can attach this zip to a GitHub issue?",
            )
            if open_now:
                _open_folder_in_file_manager(zpath.parent)

        self._run_bg("Packing privacy-redacted diagnostics...", work, done)


def launch_gui() -> int:
    app = X3PatcherApp()
    app.mainloop()
    return 0
