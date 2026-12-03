#!/bin/sh
# Library override installer for the Eanon X3, called from gemn_auto.sh on USB insert.
#
# The UI loads libinfomodule.so by name, and /media/flash/nvm is first in
# LD_LIBRARY_PATH (rootfs init.gui.rc:4), so a copy placed there is loaded instead of
# /application/lib/module/default/libinfomodule.so. Takes effect on the next boot.
# The stock file is never touched; deleting our copy restores stock behaviour.
#
# Controlled by <usb>/x3patch/mode (one word):
#   install    copy payload/libinfomodule.so into nvm (if checks pass), and the wallpaper
#              files in payload/wallpaper/ (each with a .md5) into nvm/wallpaper/
#   uninstall  remove our copy and nvm/wallpaper/ from nvm
#   status     change nothing, just report
# Every run appends to <usb>/x3patch/log.txt, and (once) copies the stock library to
# <usb>/x3patch/stock/ so a payload can be built without the firmware zip.
# The payload must be built for the exact stock firmware on the unit: its target stock
# md5 (payload/libinfomodule.so.stock_md5, or X3_20250718 for legacy sticks) must match
# the unit's stock library, and its md5 must match payload/libinfomodule.so.md5 or the
# per-firmware KNOWN_MD5 list below.

P=$(dirname "$0")
LOG=$P/log.txt
T=${X3PATCH_TEST_ROOT:-}           # test hook: prefix for unit paths (empty on the unit)
NVM=$T/media/flash/nvm
NAME=libinfomodule.so
STOCK=$T/application/lib/module/default/$NAME
TARGET=$NVM/$NAME
PAYLOAD=$P/payload/$NAME
WALLDIR=$NVM/wallpaper              # wallpaper files a patched build points its picker slots at

# md5s of stock libinfomodule.so in supported firmwares:
#   f00b52a7... = X3_20250718 (Jul 2025)
#   6a5ce057... = X3_20250812 (Aug 12 2025 / 7047-XBB_UI02)
STOCK_MD5_20250718=f00b52a739bb333307ee9a841bd02369
STOCK_MD5_20250812=6a5ce057b32f19576dfd8b60645d3923
SUPPORTED_STOCK_MD5="$STOCK_MD5_20250718 $STOCK_MD5_20250812"

# payloads we know about per firmware:
# X3_20250718: stock copy, patch B (FINDINGS 9), string fixes (FINDINGS 12), patch C builds
KNOWN_MD5_20250718="f00b52a739bb333307ee9a841bd02369 fae35255cfc28d530fa100af5cab4c4d c8fceef18c51ab983634744470663672 573843500395e13431fde51d2d5f1422 c749a7ef61fd4f1b61bbcb6f5884e00e 8379496265baa6a790f6f1998e6cc051 cf3cb416b72f7fb4d576e95095c2b7a7"
# X3_20250812 (FINDINGS 18.2): stock copy, patch B, B+strings, B+strings+C
KNOWN_MD5_20250812="6a5ce057b32f19576dfd8b60645d3923 b6e16e0272070e2bbe0cbd4f2ee8cc9d e86ad71d591090a4bed9becb41f9f3ca e55d9270791f0402fa85975c6776dca0"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; sync; }
md5of() { md5sum "$1" 2>/dev/null | cut -d' ' -f1; }

# copy $1 to $2 through $2.tmp: 0 when the copy's md5 is $3 (then in place with mode $4), else 1 ($2 untouched)
put_verified() {
	cp "$1" "$2.tmp" && sync
	if [ "$(md5of "$2.tmp")" != "$3" ]; then
		rm -f "$2.tmp"; sync; return 1
	fi
	chmod "$4" "$2.tmp"
	mv "$2.tmp" "$2" && sync
}

# Wallpapers (payload/wallpaper/*, each with a .md5) go in three steps so a library that points at
# them never runs without its files: wall_check (no changes) and wall_add before the library is
# installed, wall_prune (drop files this payload no longer has) only after it is in place.

# 0 ok, 1 ABORT logged. Sets WALL_NEED: KB the files not yet installed will take.
wall_check() {
	SRC=$P/payload/wallpaper; WALL_NEED=0
	[ -d "$SRC" ] || return 0
	for f in "$SRC"/*; do
		case "$f" in *.md5) continue ;; esac
		[ -f "$f" ] || continue
		B=$(basename "$f")
		WANT=$(tr -d ' \r\n' < "$f.md5" 2>/dev/null)
		GOT=$(md5of "$f")
		if [ -z "$WANT" ] || [ "$GOT" != "$WANT" ]; then
			log "ABORT: wallpaper $B md5 $GOT does not match $B.md5 (${WANT:-missing})"; return 1
		fi
		[ "$(md5of "$WALLDIR/$B")" = "$GOT" ] && continue
		WALL_NEED=$((WALL_NEED + $(wc -c < "$f") / 1024 + 1))
	done
	return 0
}

# copy in what is missing or different; 0 ok, 1 ABORT logged (files already in place stay valid)
wall_add() {
	SRC=$P/payload/wallpaper
	[ -d "$SRC" ] || return 0
	mkdir -p "$WALLDIR" || { log "ABORT: cannot create $WALLDIR"; return 1; }
	for f in "$SRC"/*; do
		case "$f" in *.md5) continue ;; esac
		[ -f "$f" ] || continue
		B=$(basename "$f")
		WANT=$(md5of "$f")
		if [ "$(md5of "$WALLDIR/$B")" = "$WANT" ]; then
			log "wallpaper: $B already installed ($WANT)"; continue
		fi
		put_verified "$f" "$WALLDIR/$B" "$WANT" 644 ||
			{ log "ABORT: wallpaper $B copy verify failed, removed temp file"; return 1; }
		log "wallpaper: installed $WALLDIR/$B md5 $WANT"
	done
	return 0
}

# only once the new library is installed: remove what this payload no longer has
wall_prune() {
	SRC=$P/payload/wallpaper
	if [ ! -d "$SRC" ]; then
		if [ -d "$WALLDIR" ]; then
			rm -rf "$WALLDIR" && sync && log "wallpaper: payload has none, removed $WALLDIR"
		fi
		return 0
	fi
	for f in "$WALLDIR"/*; do
		[ -f "$f" ] || continue
		B=$(basename "$f")
		if [ ! -f "$SRC/$B" ]; then
			rm -f "$f" && sync && log "wallpaper: removed $B (not in this payload)"
		fi
	done
}

MODE=$(tr -d ' \r\n' < "$P/mode" 2>/dev/null)
log "---- run: mode=${MODE:-none} uptime=$(cut -d' ' -f1 "$T/proc/uptime")s"

# --- status: what is loaded right now ---
LP=$(pidof Launcher)
for p in $LP; do
	where=$(grep "$NAME" "$T/proc/$p/maps" 2>/dev/null | awk '{print $6}' | sort -u | tr '\n' ' ')
	log "status: Launcher pid $p has $NAME from: ${where:-<not mapped>}"
done
[ -z "$LP" ] && log "status: Launcher NOT running"
log "status: nvm copy: $([ -f "$TARGET" ] && md5of "$TARGET" || echo none)"
[ -d "$WALLDIR" ] && log "status: nvm wallpapers: $(ls "$WALLDIR" | tr '\n' ' ')"
log "status: nvm free: $(df "$NVM" | awk 'NR==2{print $4" KB"}')"

# read-only on the unit: keep a copy of the stock library on the stick for building
if [ ! -f "$P/stock/$NAME" ] && [ -f "$STOCK" ]; then
	mkdir -p "$P/stock" && cp "$STOCK" "$P/stock/$NAME" && sync &&
		log "status: saved stock $NAME to stick (md5 $(md5of "$P/stock/$NAME"))"
fi

case "$MODE" in
install)
	S=$(md5of "$STOCK")
	case " $SUPPORTED_STOCK_MD5 " in
	*" $S "*) ;;
	*)
		log "ABORT: stock $STOCK md5 ${S:-missing} is not a supported firmware ($SUPPORTED_STOCK_MD5)"
		exit 1
		;;
	esac

	FOR_STOCK=$(tr -d ' \r\n' < "$PAYLOAD.stock_md5" 2>/dev/null)
	[ -z "$FOR_STOCK" ] && FOR_STOCK=$STOCK_MD5_20250718
	if [ "$S" != "$FOR_STOCK" ]; then
		log "ABORT: payload was built for stock md5 $FOR_STOCK, but unit has $S"
		exit 1
	fi

	case "$S" in
	"$STOCK_MD5_20250718") KNOWN_MD5=$KNOWN_MD5_20250718 ;;
	"$STOCK_MD5_20250812") KNOWN_MD5=$KNOWN_MD5_20250812 ;;
	*) KNOWN_MD5="" ;;
	esac

	[ -f "$PAYLOAD" ] || { log "ABORT: no payload at $PAYLOAD"; exit 1; }
	PM=$(md5of "$PAYLOAD")
	[ -n "$PM" ] || { log "ABORT: could not md5 $PAYLOAD"; exit 1; }
	WANT=$(tr -d ' \r\n' < "$PAYLOAD.md5" 2>/dev/null)
	case " $KNOWN_MD5 $WANT " in
	*" $PM "*) ;;
	*) log "ABORT: payload md5 $PM matches neither $NAME.md5 (${WANT:-missing}) nor a known build for stock $S"; exit 1 ;;
	esac
	wall_check || exit 1
	LIB_NEED=0      # KB; 0 = this library is already installed
	[ "$(md5of "$TARGET")" = "$PM" ] || LIB_NEED=$(( $(wc -c < "$PAYLOAD") / 1024 + 1 ))
	# one check for everything this run copies (files already in place need nothing), keeping 2 MB
	# spare: nvm also holds all settings
	FREE=$(df "$NVM" | awk 'NR==2{print $4}')
	if [ $((WALL_NEED + LIB_NEED)) -gt 0 ] && [ -n "$FREE" ] && [ "$FREE" -lt $((WALL_NEED + LIB_NEED + 2048)) ]; then
		log "ABORT: need $((WALL_NEED + LIB_NEED)) KB (wallpapers $WALL_NEED, library $LIB_NEED), nvm has $FREE KB free (keeping 2 MB spare)"
		exit 1
	fi
	# wallpapers before the library: a library that points at them never lands without its files
	wall_add || exit 1
	if [ $LIB_NEED = 0 ]; then
		log "install: library already installed ($PM)"
		wall_prune
		exit 0
	fi
	if [ -e "$TARGET" ]; then
		cp "$TARGET" "$P/previous_$NAME.$(date +%s)" && log "install: saved existing nvm copy to stick"
	fi
	if ! put_verified "$PAYLOAD" "$TARGET" "$PM" 755; then
		log "ABORT: copy verify failed, removed temp file (old library and its wallpapers left in place)"
		exit 1
	fi
	wall_prune
	log "install: OK, $TARGET md5 $(md5of "$TARGET"). Reboot (car off/on) to load it."
	;;
uninstall)
	if [ -e "$TARGET" ] || [ -e "$TARGET.tmp" ]; then
		rm -f "$TARGET" "$TARGET.tmp" && sync
		log "uninstall: removed $TARGET. Reboot to go back to the stock library."
	else
		log "uninstall: nothing to remove"
	fi
	if [ -d "$WALLDIR" ]; then
		rm -rf "$WALLDIR" && sync && log "uninstall: removed $WALLDIR"
	fi
	;;
status|"")
	;;
*)
	log "unknown mode '$MODE', did nothing"
	;;
esac
