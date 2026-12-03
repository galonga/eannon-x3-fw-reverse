@ Day/night from sunrise/sunset ("sun only"), for libinfomodule.so (X3_20250718).
@ Source of tools/patcher/core/sun_cave.py; rebuild with tools/patcher/asm/build_caves.py.
@ Design and evidence: docs/discoveries/day-night-sun.md, FINDINGS 20.
@
@ Lives in the code that patch B makes dead (loadSystemSettings' MCU-reset branch), right after
@ patch C's 24-byte cave. Two entry points:
@   sun_tick    KeyTimer::handleTimeout's epilogue (`add sp,#0xc; pop {r4,r5,pc}`, 20 Hz) becomes
@               `b.w sun_tick`. Every 200 ticks (~10 s) it runs sun_check, then does the epilogue.
@   ill_filter  McuCallback::updateSystemILLActivation's first instruction (`push.w {r4-r11,lr}`)
@               becomes `b.w ill_filter`. Real headlight (ILL) events are dropped; only the call
@               made by sun_check runs the original function. It is recognised by its return
@               address (lr == ret_ill | 1), not by a shared flag, so an MCU event arriving on
@               another thread while sun_check is inside the call is still dropped.
@ sun_check reads the wall clock (the unit has no TZ, so toTime_t() is local wall time in seconds),
@ looks up today's sunrise/sunset (minutes of the day) and, when the wanted state changes (or during
@ the first `boot_left` checks after start), calls updateSystemILLActivation(want) exactly as a
@ headlight change would: dimmer state, MCU ILL/key light, CarPlay/Android Auto night mode.
@
@ Placeholders filled in by the patcher (labels listed in sun_cave.py):
@   CALL_* : 4-byte Thumb BL/BLX to a firmware address (PLT stubs are ARM: BLX)
@   JMP_*  : 4-byte Thumb B.W to a firmware address
@   LIT_*  : PC-relative offset word = target - (ANC_* + 4)
@
@ State block (RW, appended to the data segment by the patcher):
@   +0 u8 unused (was from_sun)   +1 u8 last_want (0 day, 1 night, 0xff none)   +2 u16 tick
@   +4 u8 boot_left  +8 table[366] of {u16 sunrise_min, u16 sunset_min} in local clock time
@   night = minute < sunrise or minute >= sunset (polar day: 0/1440, polar night: 1440/0)

	.syntax unified
	.thumb
	.text
	.global start
start:

	.thumb_func
sun_tick:
	ldr	r4, LIT_STATE_TICK
ANC_STATE_TICK:
	add	r4, pc
	ldrh	r0, [r4, #2]
	adds	r0, #1
	cmp	r0, #200
	bcs	1f
	strh	r0, [r4, #2]
	b	tick_out
1:	movs	r0, #0
	strh	r0, [r4, #2]
	mov	r0, r4
	bl	sun_check
tick_out:
	add	sp, #0xc
	pop	{r4, r5, pc}

	.thumb_func
sun_check:				@ r0 = state block
	push	{r4, r5, r6, r7, lr}
	sub	sp, #12			@ QDateTime (one d-pointer) at [sp]; keeps sp 8-aligned
	mov	r4, r0
	mov	r0, sp
CALL_CURRENT_DATETIME:
	.inst.w	0xf000f800		@ blx QDateTime::currentDateTime  (result via r0)
	mov	r0, sp
CALL_TO_TIME_T:
	.inst.w	0xf000f800		@ blx QDateTime::toTime_t -> r0
	mov	r5, r0
	mov	r0, sp
CALL_DTOR:
	.inst.w	0xf000f800		@ blx QDateTime::~QDateTime
	movw	r0, #0xcd00		@ clock not set yet (before 2023-01-01, or invalid): do nothing
	movt	r0, #0x63b0
	cmp	r5, r0
	bcc	out
	adds	r0, r5, #1
	beq	out
	lsrs	r0, r5, #7		@ days = (secs >> 7) / 675
	movw	r1, #0xb915
	movt	r1, #0x0308
	umull	r2, r3, r0, r1
	lsrs	r6, r3, #3
	movw	r1, #0x5180		@ 86400
	movt	r1, #0x0001
	mul	r2, r6, r1
	subs	r2, r5, r2		@ seconds into the day
	movw	r1, #0x4445		@ minute = seconds / 60
	movt	r1, #0x0444
	umull	r0, r3, r2, r1
	mov	r7, r3
	lsls	r0, r6, #2		@ day of year = ((days*4 + 2) mod 1461) / 4  (0..365)
	adds	r0, #2
	movw	r1, #0xdb61
	movt	r1, #0x002c
	umull	r2, r3, r0, r1
	movw	r1, #1461
	mls	r0, r3, r1, r0
	lsrs	r0, r0, #2
	add	r1, r4, r0, lsl #2
	ldrh	r2, [r1, #8]		@ sunrise
	ldrh	r3, [r1, #10]		@ sunset
	movs	r0, #1			@ night unless sunrise <= minute < sunset
	cmp	r7, r2
	bcc	have
	cmp	r7, r3
	bcs	have
	movs	r0, #0
have:
	ldrb	r1, [r4, #4]		@ first checks after start: always apply (boot code may have set night from ILL)
	cbz	r1, edge
	subs	r1, #1
	strb	r1, [r4, #4]
	b	apply
edge:
	ldrb	r1, [r4, #1]		@ otherwise only on a change, so a manual tap holds until the next sunrise/sunset
	cmp	r1, r0
	beq	out
apply:
	strb	r0, [r4, #1]
	mov	r1, r0			@ bool ill
	ldr	r0, LIT_GOT_MCUCB
ANC_GOT_MCUCB:
	add	r0, pc
	ldr	r0, [r0]		@ &McuCallback::mcuCallback (GOT)
	ldr	r0, [r0]		@ this (not used by the callee)
CALL_ILL:
	.inst.w	0xf000f800		@ bl McuCallback::updateSystemILLActivation
ret_ill:				@ ill_filter lets a call through only if it returns here
out:
	add	sp, #12
	pop	{r4, r5, r6, r7, pc}

	.thumb_func
ill_filter:
	adr.w	ip, ret_ill
	orr	ip, ip, #1		@ bl from Thumb code sets lr = return address | 1
	cmp	lr, ip
	bne	drop
	push.w	{r4, r5, r6, r7, r8, r9, r10, r11, lr}	@ the instruction we replaced
JMP_ILL_BODY:
	.inst.w	0xf000b800		@ b.w updateSystemILLActivation + 4
drop:
	bx	lr

	.align	2
LIT_STATE_TICK:
	.word	0
LIT_GOT_MCUCB:
	.word	0
end:
