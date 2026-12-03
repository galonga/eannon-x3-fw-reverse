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
# The payload/ dir is the wanted state: install copies each payload/<soname> and then removes our
# nvm copies of the sonames that have no payload (options turned off in the patcher), so stages
# can still be tested one at a time (put only libsetupviews.so.1 + .md5 there).
# libcomeqviews and libcomdspviews (EQ User curve) only work together: both are installed or
# neither; if the second copy fails the first is put back as it was.
# libapis.so.1 is also installed by guideline/guideline.sh: an nvm libapis is only overwritten or
# removed here if it is ours, i.e. its md5 is recorded in nvm/reskin.owned (written by this script
# at each install) or is one of the patcher's builds (RESKIN_APIS_MD5, for installs made before the
# record existed).
#
# Controlled by <usb>/reskin/mode (one word):
#   install    copy each payload/<soname> into nvm (if every check passes for it), then remove
#              our copies that are no longer in payload/
#   uninstall  remove every copy this script installed from nvm; if <usb>/reskin/uninstall.list exists
#              (sonames, written by the patcher's Undo page), only those (the EQ pair always together)
#   status     change nothing, just report
# Every run appends to <usb>/reskin/log.txt.

P=$(dirname "$0")
LOG=$P/log.txt
T=${RESKIN_TEST_ROOT:-}            # test hook: prefix for unit paths (empty on the unit)
NVM=$T/media/flash/nvm
OWNED=$NVM/reskin.owned            # "<soname> <md5>" per copy this script installed

# soname  stock file  stock md5 (X3_20250718, the only firmware this was built for)
LIBS="libsetupviews.so.1:$T/application/lib/libsetupviews.so.1.0.0:89aaa1ea3fb53adf6172592a89f29588
libcomwidgets.so.1:$T/application/lib/libcomwidgets.so.1.0.0:3672ff479db9e74d0a34172ec65268bd
libcomviews.so.1:$T/application/lib/libcomviews.so.1.0.0:7386051092f69dcdae9a59ac74ac56bb
libapis.so.1:$T/application/lib/libapis.so.1.0.0:6f02e18a787acf3ce0e5afda3b7bfec5
libcomeqviews.so.1:$T/application/lib/libcomeqviews.so.1.0.0:8e716bc40c99b5516faf4532d9758668
libcomdspviews.so.1:$T/application/lib/libcomdspviews.so.1.0.0:12a364db02859b1e72df7e68b617fea6"
# the libapis builds tools/patcher can make (shuffle / DPS off / filter off, every combination;
# tools/patcher/core/apis.py, checked by tests/test_audio_fixes.py)
RESKIN_APIS_MD5="c96f0d437982e1da5dbb2afc09cf8df1 281e9641e9a2d60c2f21b6f186eee1f3 65e834055ea0920b53b7c29b50412467
0db20b428ce8d1dbf27a9d994b0d5679 8da2b86f5ddf0c6b89193fd1b32af30f 3ecc39d3bc31d464e99e7f83df414c37
9f6fd3478870939003b21b2fe69cab5e"
# installed together or not at all
PAIR="libcomeqviews.so.1 libcomdspviews.so.1"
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

# record ($2 = md5) or forget ($2 empty) what this script installed as soname $1
own_set() {
	{ grep -v "^$1 " "$OWNED" 2>/dev/null; [ -n "$2" ] && echo "$1 $2"; } > "$OWNED.tmp"
	if [ -s "$OWNED.tmp" ]; then mv "$OWNED.tmp" "$OWNED"; else rm -f "$OWNED.tmp" "$OWNED"; fi
	sync
}

# is the nvm copy $2 of soname $1 ours to replace or remove? Only libapis is shared (guideline.sh).
ours() {
	[ "$1" = libapis.so.1 ] || return 0
	M=$(md5of "$2")
	case " $(echo $RESKIN_APIS_MD5) $(grep "^$1 " "$OWNED" 2>/dev/null | cut -d' ' -f2) " in
	*" $M "*) return 0 ;;
	esac
	return 1
}

entry_of() {    # $1 soname -> STOCK, STOCK_MD5 from LIBS
	for e in $LIBS; do
		[ "${e%%:*}" = "$1" ] || continue
		r=${e#*:}; STOCK=${r%%:*}; STOCK_MD5=${r#*:}; return 0
	done
	return 1
}

# copy $1 to $2 through $2.tmp: 0 when the copy's md5 is $3 (then in place, mode 755), else 1 ($2 untouched)
put_verified() {
	cp "$1" "$2.tmp" && sync
	if [ "$(md5of "$2.tmp")" != "$3" ]; then
		rm -f "$2.tmp"; sync; return 1
	fi
	chmod 755 "$2.tmp"
	mv "$2.tmp" "$2" && sync
}

# checks that change nothing: 0 ok, 1 ABORT logged, 2 no payload. After 0 the payload's md5 equals its .md5.
precheck() {    # $1 soname
	NAME=$1; entry_of "$NAME"; PAYLOAD=$P/payload/$NAME
	[ -f "$PAYLOAD" ] || return 2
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
	if [ -f "$NVM/$NAME" ] && [ "$(md5of "$NVM/$NAME")" != "$PM" ] && ! ours "$NAME" "$NVM/$NAME"; then
		log "ABORT $NAME: nvm copy (md5 $(md5of "$NVM/$NAME")) was not installed by this script (guideline stick?); not overwriting it. Remove it with its own stick first."
		return 1
	fi
	return 0
}

# after precheck: copy the payload in. 0 ok (CHANGED 1 = copied, 0 = was already there; PREV = the
# stick copy of what it replaced, empty if nothing), 1 ABORT logged (nvm unchanged)
copy_one() {    # $1 soname
	NAME=$1; TARGET=$NVM/$NAME; PAYLOAD=$P/payload/$NAME; CHANGED=0; PREV=
	PM=$(tr -d ' \r\n' < "$PAYLOAD.md5")      # precheck matched the payload against it
	TM=$(md5of "$TARGET")
	if [ "$TM" = "$PM" ]; then
		own_set "$NAME" "$PM"
		log "install: $NAME already installed ($PM)"; return 0
	fi
	# nvm also holds all settings; keep 8 MB free after the copy (KB)
	FREE=$(df "$NVM" | awk 'NR==2{print $4}')
	NEED=$(( $(wc -c < "$PAYLOAD") / 1024 + 8192 ))
	if [ "${FREE:-0}" -lt "$NEED" ]; then
		log "ABORT $NAME: nvm has ${FREE:-?} KB free, need $NEED KB"; return 1
	fi
	if [ -n "$TM" ]; then
		PREV=$P/previous_$NAME.$(date +%s)
		if ! cp "$TARGET" "$PREV" || [ "$(md5of "$PREV")" != "$TM" ]; then
			rm -f "$PREV"; log "ABORT $NAME: could not save the existing nvm copy to the stick"; return 1
		fi
		log "install: saved existing nvm $NAME to stick ($(basename "$PREV"))"
	fi
	put_verified "$PAYLOAD" "$TARGET" "$PM" || { log "ABORT $NAME: copy verify failed, removed temp file"; return 1; }
	own_set "$NAME" "$PM"
	CHANGED=1
	log "install: OK $TARGET md5 $PM"
}

# put back what copy_one replaced ($1 soname, $2 PREV): the saved copy, or no file at all
restore_one() {
	if [ -n "$2" ] && [ -f "$2" ]; then
		PV=$(md5of "$2")
		if put_verified "$2" "$NVM/$1" "$PV"; then
			own_set "$1" "$PV"
			log "install: rolled back $1 to the previous nvm copy ($(basename "$2"))"
		else
			log "ERROR $1: roll back copy failed; the previous copy is on the stick as $(basename "$2")"
		fi
	else
		rm -f "$NVM/$1" && sync && own_set "$1" "" && log "install: rolled back $1 (removed, there was no copy before)"
	fi
}

remove_one() {    # $1 soname, $2 why
	TARGET=$NVM/$1
	if [ ! -e "$TARGET" ] && [ ! -e "$TARGET.tmp" ]; then
		[ "$2" = uninstall ] && log "uninstall: $1: nothing to remove"
		return 0
	fi
	if [ -e "$TARGET" ] && ! ours "$1" "$TARGET"; then
		log "$2: $1: nvm copy (md5 $(md5of "$TARGET")) was not installed by this script (guideline stick?), left in place"
		return 0
	fi
	rm -f "$TARGET" "$TARGET.tmp" && sync && own_set "$1" "" && log "$2: removed $TARGET"
}

in_pair() { case " $PAIR " in *" $1 "*) return 0 ;; esac; return 1; }

# the EQ pair: both payloads or none, both checks pass before either is copied, and a failed second
# copy puts the first back. Sets PAIR_OK (1 = nvm matches the payload dir, so pruning is safe).
install_pair() {
	PAIR_OK=0; HAVE=0
	for NAME in $PAIR; do [ -f "$P/payload/$NAME" ] && HAVE=$((HAVE + 1)); done
	if [ $HAVE = 0 ]; then
		log "install: EQ pair: no payload"; PAIR_OK=1; return
	fi
	if [ $HAVE = 1 ]; then
		log "ABORT EQ pair ($PAIR): only one of the two payloads is on the stick; neither installed, nvm left as it was"; return
	fi
	for NAME in $PAIR; do
		precheck "$NAME" || { log "ABORT EQ pair ($PAIR): a check failed; neither installed, nvm left as it was"; return; }
	done
	set -- $PAIR
	copy_one "$1" || { log "ABORT EQ pair ($PAIR): $1 failed; $2 not copied"; return; }
	C1=$CHANGED; P1=$PREV
	if copy_one "$2"; then
		PAIR_OK=1
	else
		[ "$C1" = 1 ] && restore_one "$1" "$P1"
		log "ABORT EQ pair ($PAIR): $2 failed; $1 put back as it was"
	fi
}

case "$MODE" in
install)
	for entry in $LIBS; do
		NAME=${entry%%:*}
		in_pair "$NAME" && continue
		precheck "$NAME"; rc=$?
		[ $rc = 2 ] && { log "install: $NAME: no payload"; continue; }
		[ $rc = 0 ] && copy_one "$NAME"
	done
	install_pair
	# turned off in the patcher (no payload): remove our copy. The EQ pair only when it is consistent.
	for entry in $LIBS; do
		NAME=${entry%%:*}
		[ -f "$P/payload/$NAME" ] && continue
		in_pair "$NAME" && [ $PAIR_OK = 0 ] && continue
		remove_one "$NAME" "install (not selected)"
	done
	log "install: finished (check for ABORT lines above). Reboot (car off/on) to load, then plug in again to check which copy Launcher maps."
	;;
uninstall)
	ONLY=$(echo $(tr -s ' \r\n' ' ' < "$P/uninstall.list" 2>/dev/null))   # empty or blank = all
	for NAME in $ONLY; do in_pair "$NAME" && ONLY="$ONLY $PAIR"; done   # the EQ pair goes together
	[ -n "$ONLY" ] && log "uninstall: only $ONLY (uninstall.list)"
	for entry in $LIBS; do
		NAME=${entry%%:*}
		if [ -n "$ONLY" ]; then
			case " $ONLY " in *" $NAME "*) ;; *) continue ;; esac
		fi
		remove_one "$NAME" uninstall
	done
	log "uninstall: done. Reboot to go back to the stock libraries."
	;;
status|"")
	;;
*)
	log "unknown mode '$MODE', did nothing"
	;;
esac
