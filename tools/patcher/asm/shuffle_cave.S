@ Random shuffle play, for libapis.so.1 (X3_20250718).
@ Source of tools/patcher/core/shuffle_cave.py; rebuild with tools/patcher/asm/build_caves.py.
@ Design and evidence: docs/discoveries/shuffle.md, FINDINGS 21.
@
@ MediaPlaylistNavigatorPrivate::updateShuffle(bool) builds the shuffle order in two loops: it appends
@ 0..n-1 to a local QList, then draws qrand() % size, removes that entry and appends it to the
@ navigator's list (this+0x18). qrand() is never seeded, and the draw-and-remove is O(n^2). The patcher
@ makes the fill loop append straight into this+0x18 (`mov r0,r5` -> `mov r0,r6` at 0x41d4d96a) and
@ puts this blob over the draw loop, 0x41d4d97a .. 0x41d4da06 (exactly 0x8c bytes). The local list is
@ then left empty and destroyed as before.
@
@ shuffle: in-place Fisher-Yates over the list's ints, xorshift32 seeded from the time of day in ms
@ (QTime::currentTime) mixed with the list's heap address. Called once per rebuild; no state kept.
@ On entry r0 = &QList<int> (detached by the appends; n == 0 leaves the shared null untouched).
@
@ Placeholder filled in by the patcher (label listed in shuffle_cave.py):
@   CALL_QTIME : 4-byte Thumb BLX to the QTime::currentTime() PLT stub (ARM). QTime is one int
@                (ms since midnight) and comes back in r0.
@ No literal pools and no .align: the blob starts on a 2-byte boundary.

	.syntax unified
	.thumb
	.text
	.global start
start:
	mov	r0, r6			@ &d->shuffleList (this+0x18), r6 in updateShuffle
	bl	shuffle
	b.w	resume			@ updateShuffle's code after the old draw loop

	.thumb_func
shuffle:
	push	{r4, r5, r6, lr}
	ldr	r4, [r0]		@ QListData::Data*
	ldr	r5, [r4, #8]		@ begin
	ldr	r6, [r4, #12]		@ end
	subs	r6, r6, r5		@ n
	add	r4, r4, #16		@ &array[0]
	add	r4, r4, r5, lsl #2	@ &array[begin]: the ints, in place
CALL_QTIME:
	.inst.w	0xf000f800		@ blx QTime::currentTime -> r0 = ms since midnight
	eor	r0, r0, r4		@ mix in the heap address
	movw	r1, #0x79b1
	movt	r1, #0x9e37
	mul	r0, r0, r1
	orr	r0, r0, #1		@ xorshift state must not be 0
loop:
	subs	r6, r6, #1		@ i = n-1 .. 1
	ble	done
	eor	r0, r0, r0, lsl #13	@ xorshift32
	eor	r0, r0, r0, lsr #17
	eor	r0, r0, r0, lsl #5
	add	r1, r6, #1
	umull	r2, r3, r0, r1		@ j = (x * (i+1)) >> 32, 0 <= j <= i
	ldr	r2, [r4, r6, lsl #2]
	ldr	r1, [r4, r3, lsl #2]
	str	r1, [r4, r6, lsl #2]
	str	r2, [r4, r3, lsl #2]
	b	loop
done:
	pop	{r4, r5, r6, pc}

	.fill	(0x8c - (. - start)) / 2, 2, 0xbf00	@ nop up to the old code that follows
resume:
