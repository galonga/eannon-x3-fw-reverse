#!/bin/sh
# Amber reskin test for the Eanon X3, called from gemn_auto.sh on USB insert.
# Background: docs/discoveries/ui-resources.md, built by tools/reskin.py.
#
# Each payload is a stock UI library with only resource images (libsetupviews), one colour
# constant (libcomwidgets) or one resource table (libcomviews: amber home icon shadows) changed,
# or a code fix: libapis (random shuffle, filter off, DPS calls off; docs/discoveries/shuffle.md,
# audio-fixes.md) and libcomeqviews/libcomdspviews (EQ User curve; audio-fixes.md).
# The loader looks for <soname> first in /media/flash/nvm (init.gui.rc:4), so a copy there
# replaces the stock one on the next boot. The stock files are never touched; removing our
# copies restores stock.
# libcomwidgets, libcomviews and libapis are linked by Launcher itself, the EQ libraries through
# the Settings/media views: if the UI does not come up after installing one, plug the stick in
# with mode=uninstall (the USB hook runs independently of the UI).
#
# Only payload files present in payload/ are installed, so stages can be tested one at a time
# (put only libsetupviews.so.1 + .md5 there first).
#
# Controlled by <usb>/reskin/mode (one word):
#   install    copy each payload/<soname> into nvm (if every check passes for it)
#   uninstall  remove every copy this script knows about from nvm
#   status     change nothing, just report
# Every run appends to <usb>/reskin/log.txt.

P=$(dirname "$0")
LOG=$P/log.txt
T=${RESKIN_TEST_ROOT:-}            # test hook: prefix for unit paths (empty on the unit)
NVM=$T/media/flash/nvm

# soname  stock file  stock md5 (X3_20250718, the only firmware this was built for)
LIBS="libsetupviews.so.1:$T/application/lib/libsetupviews.so.1.0.0:89aaa1ea3fb53adf6172592a89f29588
libcomwidgets.so.1:$T/application/lib/libcomwidgets.so.1.0.0:3672ff479db9e74d0a34172ec65268bd
libcomviews.so.1:$T/application/lib/libcomviews.so.1.0.0:7386051092f69dcdae9a59ac74ac56bb
libapis.so.1:$T/application/lib/libapis.so.1.0.0:6f02e18a787acf3ce0e5afda3b7bfec5
libcomeqviews.so.1:$T/application/lib/libcomeqviews.so.1.0.0:8e716bc40c99b5516faf4532d9758668
libcomdspviews.so.1:$T/application/lib/libcomdspviews.so.1.0.0:12a364db02859b1e72df7e68b617fea6"
# read only: the home plugin (loaded by full path, so never overridden); the patcher takes the
# home icons from it. Its mapping also shows whether Launcher had loaded it before this hook ran.
SOURCES="$T/application/lib/activity/default/libhomelauncher.so"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; sync; }
md5of() { md5sum "$1" 2>/dev/null | cut -d' ' -f1; }

MODE=$(tr -d ' \r\n' < "$P/mode" 2>/dev/null)
log "---- run: mode=${MODE:-none} uptime=$(cut -d' ' -f1 $T/proc/uptime)s"

LP=$(pidof Launcher)
[ -z "$LP" ] && log "status: Launcher NOT running"
for entry in $LIBS; do
	NAME=${entry%%:*}; rest=${entry#*:}; STOCK=${rest%%:*}; base=${NAME%.so.1}
	for p in $LP; do
		where=$(grep "$base" $T/proc/$p/maps 2>/dev/null | awk '{print $6}' | sort -u | tr '\n' ' ')
		log "status: Launcher pid $p has $base from: ${where:-<not mapped>}"
	done
	log "status: $NAME stock md5 $(md5of "$STOCK"), nvm copy: $([ -f "$NVM/$NAME" ] && md5of "$NVM/$NAME" || echo none)"
	# read-only on the unit: keep a copy of the stock library on the stick
	if [ ! -f "$P/stock/$(basename "$STOCK")" ] && [ -f "$STOCK" ]; then
		mkdir -p "$P/stock" && cp "$STOCK" "$P/stock/" && sync &&
			log "status: saved stock $(basename "$STOCK") to stick"
	fi
done
for STOCK in $SOURCES; do
	for p in $LP; do
		where=$(grep "$(basename "$STOCK")" $T/proc/$p/maps 2>/dev/null | awk '{print $6}' | sort -u | tr '\n' ' ')
		log "status: Launcher pid $p has $(basename "$STOCK") from: ${where:-<not mapped>}"
	done
	if [ ! -f "$P/stock/$(basename "$STOCK")" ] && [ -f "$STOCK" ]; then
		mkdir -p "$P/stock" && cp "$STOCK" "$P/stock/" && sync &&
			log "status: saved stock $(basename "$STOCK") to stick"
	fi
done
log "status: nvm free: $(df "$NVM" | awk 'NR==2{print $4" KB"}')"

install_one() {    # $1 soname, $2 stock path, $3 stock md5
	NAME=$1; STOCK=$2; STOCK_MD5=$3
	TARGET=$NVM/$NAME; PAYLOAD=$P/payload/$NAME
	[ -f "$PAYLOAD" ] || { log "install: $NAME: no payload, skipped"; return 0; }
	S=$(md5of "$STOCK")
	if [ "$S" != "$STOCK_MD5" ]; then
		log "ABORT $NAME: stock md5 $S is not the expected $STOCK_MD5 (different firmware?)"; return 1
	fi
	PM=$(md5of "$PAYLOAD")
	WANT=$(tr -d ' \r\n' < "$PAYLOAD.md5" 2>/dev/null)
	if [ -z "$PM" ] || [ "$PM" != "$WANT" ]; then
		log "ABORT $NAME: payload md5 '$PM' does not match $NAME.md5 '${WANT:-missing}'"; return 1
	fi
	if [ "$(wc -c < "$PAYLOAD")" != "$(wc -c < "$STOCK")" ]; then
		log "ABORT $NAME: payload size differs from stock"; return 1
	fi
	if [ -f "$TARGET" ] && [ "$(md5of "$TARGET")" = "$PM" ]; then
		log "install: $NAME already installed ($PM)"; return 0
	fi
	# nvm also holds all settings; keep 8 MB free after the copy (KB)
	FREE=$(df "$NVM" | awk 'NR==2{print $4}')
	NEED=$(( $(wc -c < "$PAYLOAD") / 1024 + 8192 ))
	if [ "${FREE:-0}" -lt "$NEED" ]; then
		log "ABORT $NAME: nvm has ${FREE:-?} KB free, need $NEED KB"; return 1
	fi
	[ -e "$TARGET" ] && cp "$TARGET" "$P/previous_$NAME.$(date +%s)" && log "install: saved existing nvm $NAME to stick"
	cp "$PAYLOAD" "$TARGET.tmp" && sync
	if [ "$(md5of "$TARGET.tmp")" != "$PM" ]; then
		rm -f "$TARGET.tmp"; sync; log "ABORT $NAME: copy verify failed, removed temp file"; return 1
	fi
	chmod 755 "$TARGET.tmp"
	mv "$TARGET.tmp" "$TARGET" && sync
	log "install: OK $TARGET md5 $(md5of "$TARGET")"
}

case "$MODE" in
install)
	for entry in $LIBS; do
		NAME=${entry%%:*}; rest=${entry#*:}
		install_one "$NAME" "${rest%%:*}" "${rest#*:}"
	done
	log "install: finished (check for ABORT lines above). Reboot (car off/on) to load, then plug in again to check which copy Launcher maps."
	;;
uninstall)
	for entry in $LIBS; do
		NAME=${entry%%:*}
		if [ -e "$NVM/$NAME" ] || [ -e "$NVM/$NAME.tmp" ]; then
			rm -f "$NVM/$NAME" "$NVM/$NAME.tmp" && sync && log "uninstall: removed $NVM/$NAME"
		else
			log "uninstall: $NAME: nothing to remove"
		fi
	done
	log "uninstall: done. Reboot to go back to the stock libraries."
	;;
status|"")
	;;
*)
	log "unknown mode '$MODE', did nothing"
	;;
esac
