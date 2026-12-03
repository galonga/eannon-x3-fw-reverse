@ Keep the EQ "User" curve when a preset is chosen, for libcomeqviews.so.1 and libcomdspviews.so.1
@ (X3_20250718). Source of tools/patcher/core/eq_user_cave.py; rebuild with tools/patcher/asm/build_caves.py.
@ Design and evidence: docs/discoveries/audio-fixes.md, FINDINGS 5.4 / 22.1.
@
@ Stock: both EQ views (ComEqView, DspEQView) keep one curve per mode in memory, but save only one
@ list, audio.EQ.custom (setupAEQCustom). Choosing a preset saves the preset's curve there; at boot
@ libsetupmodule applies that key to the DSP (it is the "current curve"), and the view's User mode
@ (7) is read back from the same key. So after a restart with a preset selected, User shows the
@ preset. Fix: also keep the User curve under its own key, audio.EQ.user, and read User from it.
@ audio.EQ.custom keeps its stock meaning, so the boot restore is unchanged.
@
@ The blob goes in the zero padding after the text segment (the patcher grows PT_LOAD[0] over it)
@ and is position independent: every outside reference is a placeholder filled by the patcher
@ (labels listed in eq_user_cave.py), every literal is a GOT-relative offset.
@
@ Stock-function patches made by the patcher (per library; S = saveEqSetting, R = readEqSetting):
@   S+0x00  push.w {r4-r10,lr}            -> b.w save_hook
@   S+0x8c  ldr r3,[pc,#..]; ldr r0,[r7,r3] (key = GOT setupAEQCustom) -> ldr r0,[sp,#0x30]; nop
@   S+0xa8  pop.w {r4-r10,pc}             -> pop.w {r2,r3,r4-r10,pc}
@           (save_key pushes r2,r3 too, so the saved key sits at [sp,#0x30] in S's frame)
@   R+key   ldr r2,[pc,#..]; ldr r1,[r3,r2] -> nop; nop  (R does not touch r1 before: the key
@           comes in r1 from read_user / read_reset)
@   the two callers of R: initData/initEQData -> bl read_user, resetEqDataDefault -> bl read_reset
@
@ Placeholders (4-byte Thumb-2 unless noted):
@   MODE_LOAD    16-bit `ldr r2,[r0,#mode]` (ComEqView +0x30, DspEQView +0x48)
@   J_SAVE_BODY  b.w S+4 (the stock `sub sp,#0x30` and the rest of S)
@   CALL_READ    blx DataSaveControl::readSettingData (PLT, ARM)
@   CALL_VDTOR   blx QVariant::~QVariant (PLT, ARM)
@   BL_READ_U, BL_READ_S, BL_READ_R   bl R (Thumb)
@   LIT_KEY_<x>  word: GOT slot of setupAEQCustom - (ADD_KEY_<x> + 4)
@   LIT_NULL     word: GOT slot of QArrayData::shared_null - (ADD_NULL + 4)

	.syntax unified
	.thumb
	.text
	.global start
start:

@ ---- save side ---------------------------------------------------------------------------------

	.thumb_func
save_hook:			@ saveEqSetting(this r0, list r1): every caller lands here
MODE_LOAD:
	ldr	r2, [r0, #0x30]		@ placeholder: the view's current mode
	cmp	r2, #7
	bne	save_stock
	push.w	{r0, r1, r4, lr}
	bl	save_user		@ User mode: also keep the curve as audio.EQ.user
	pop.w	{r0, r1, r4, lr}
	@ fall through: and as audio.EQ.custom, as stock

save_stock:			@ (r0, r1) -> stock save under setupAEQCustom
	ldr	r2, LIT_KEY_S
ADD_KEY_S:
	add	r2, pc
	ldr	r2, [r2]		@ &SetupStrIdConst::setupAEQCustom (a QString)
	@ fall through

	.thumb_func
save_key:			@ (r0, r1, r2 = key QString*): stock body with the key from [sp,#0x30]
	push.w	{r2, r3, r4, r5, r6, r7, r8, r9, r10, lr}
J_SAVE_BODY:
	.inst.w	0xf000b800		@ placeholder: b.w saveEqSetting+4

	.thumb_func
save_user:			@ (r0 ignored, r1 = list) -> save under audio.EQ.user
	push	{r4, lr}
	sub	sp, #8
	adr	r2, user_qdata
	str	r2, [sp]		@ a QString on the stack, d -> static data
	mov	r2, sp
	bl	save_key
	add	sp, #8
	pop	{r4, pc}

@ ---- read side ---------------------------------------------------------------------------------

	.thumb_func
read_user:			@ out r0: User curve = audio.EQ.user if saved, else audio.EQ.custom (stock)
	push	{r4, r5, r6, lr}
	sub	sp, #0x28		@ +0 result QVariant, +0x10 default QVariant, +0x20 group, +0x24 key
	mov	r4, r0
	adr	r3, user_qdata
	str	r3, [sp, #0x24]
	movs	r3, #0
	str	r3, [sp, #0x10]
	str	r3, [sp, #0x14]
	mov.w	r3, #0x80000000		@ invalid, is_null
	str	r3, [sp, #0x18]
	ldr	r3, LIT_NULL
ADD_NULL:
	add	r3, pc
	ldr	r3, [r3]		@ &QArrayData::shared_null: QString()
	str	r3, [sp, #0x20]
	mov	r0, sp
	add	r1, sp, #0x24
	add	r2, sp, #0x10
	add	r3, sp, #0x20
CALL_READ:
	.inst.w	0xf000e800		@ placeholder: blx readSettingData(&res, key, default, group)
	ldr	r5, [sp, #8]
	lsls	r5, r5, #2		@ type (low 30 bits) != 0: the key exists
	mov	r0, sp
CALL_VDTOR:
	.inst.w	0xf000e800		@ placeholder: blx QVariant::~QVariant
	mov	r0, r4
	cbz	r5, 1f
	add	r1, sp, #0x24
BL_READ_U:
	.inst.w	0xf000f800		@ placeholder: bl readEqSetting (key audio.EQ.user)
	b	2f
1:	ldr	r1, LIT_KEY_U
ADD_KEY_U:
	add	r1, pc
	ldr	r1, [r1]
BL_READ_S:
	.inst.w	0xf000f800		@ placeholder: bl readEqSetting (key audio.EQ.custom)
2:	add	sp, #0x28
	pop	{r4, r5, r6, pc}

	.thumb_func
read_reset:			@ out r0 (resetEqDataDefault): as stock, User = the reset curve; keep it
	push	{r4, lr}
	mov	r4, r0
	ldr	r1, LIT_KEY_R
ADD_KEY_R:
	add	r1, pc
	ldr	r1, [r1]
BL_READ_R:
	.inst.w	0xf000f800		@ placeholder: bl readEqSetting (key audio.EQ.custom)
	mov	r1, r4
	bl	save_user		@ ...and store it as the User curve too
	mov	r0, r4
	pop	{r4, pc}

@ ---- data --------------------------------------------------------------------------------------
	.p2align 2
LIT_KEY_S:	.word	0
LIT_KEY_U:	.word	0
LIT_KEY_R:	.word	0
LIT_NULL:	.word	0
user_qdata:			@ static QStringData (QArrayData: ref -1 = static, size, alloc 0, offset 16)
	.word	-1, 13, 0, 16
	.short	'a','u','d','i','o','.','E','Q','.','u','s','e','r', 0
	.p2align 2
end:
