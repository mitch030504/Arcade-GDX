    .text

# A6 high-resolution guest hooks.
#
# Both hooks replace the first five bytes of a guest function with a jump,
# rewrite stack arguments in C when the call comes from the known site, then
# run the copied original prologue through a trampoline.  pushfl/pusha keep
# every register and flag the original body expects; the C helper only edits
# the argument words on the stack.

    .globl _water_hook
    .globl _water_tramp
# 0x00836FC0 APP::createWaterRT helper: this in EDI, 7 stack args, ret 0x1C.
# Stack at entry: [ret, w, h, fmt, a3, a4, a5, a6].
_water_hook:
    pushfl
    pusha
    lea 36(%esp), %eax          # &ret (pushfl 4 + pusha 32)
    push %eax
    call _highres_water
    add $4, %esp
    popa
    popfl
    jmp *_water_tramp

    .globl _qr_hook
    .globl _qr_tramp
# 0x0042A4F0 draws a rectangle normalized against [0xEC29C0]+4/+8, ret 0x10.
# Stack at entry: [ret, x, y, w, h].
_qr_hook:
    pushfl
    pusha
    lea 36(%esp), %eax
    push %eax
    call _highres_qr
    add $4, %esp
    popa
    popfl
    jmp *_qr_tramp
