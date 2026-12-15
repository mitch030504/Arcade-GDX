    .text
    .globl _call_cb3
# int call_cb3(void *fn, int a, int b, void *c)
# Salva esp em esi para funcionar tanto com callbacks cdecl quanto stdcall.
_call_cb3:
    push %ebp
    mov %esp, %ebp
    push %esi
    mov %esp, %esi
    push 20(%ebp)
    push 16(%ebp)
    push 12(%ebp)
    call *8(%ebp)
    mov %esi, %esp
    pop %esi
    pop %ebp
    ret

    .globl _err_hook
    .globl _err_tramp
# Hook da função de erro do jogo (this em EDI, código na pilha, ret 4).
_err_hook:
    pusha
    mov 36(%esp), %eax
    push %eax
    call _err_filter
    add $4, %esp
    test %eax, %eax
    popa
    jnz 1f
    jmp *_err_tramp
1:
    xor %eax, %eax
    ret $4

    .globl _call_cb4
# int call_cb4(void *fn, int a, int b, void *c, void *d)
_call_cb4:
    push %ebp
    mov %esp, %ebp
    push %esi
    mov %esp, %esi
    push 24(%ebp)
    push 20(%ebp)
    push 16(%ebp)
    push 12(%ebp)
    call *8(%ebp)
    mov %esi, %esp
    pop %esi
    pop %ebp
    ret


    .globl _present_stub
# Substitui 0x841C27..0x841C31 (chamada de IDXGISwapChain::Present).
#  - g_turbo != 0 (carregamento do boot) ou g_novsync != 0: SyncInterval = 0 (sem esperar o vsync);
#  - depois do Present, frame_pace() segura o jogo em 60 quadros por segundo: a logica do jogo anda
#    um passo por quadro, e num monitor de 144 Hz com vsync ele corria 2,4x mais rapido (issue #8).
_present_stub:
    incl _g_frames
    cmpl $0, _g_turbo
    jne 2f
    cmpl $0, _g_novsync
    je 1f
2:
    xor %eax, %eax
1:
    mov (%ebx), %ecx
    mov 0x20(%ecx), %edx
    push %esi
    push %eax
    push %ebx
    call *%edx
    push %eax
    call _frame_pace
    pop %eax
    jmp *_present_ret

    .globl _seq_stub
# Substitui 0x7551F7..0x7551FD (troca de sequencia: le a proxima em [esi+0x40] e chama 0x755C90).
# seq_remap() pode trocar o numero (pular aviso/logos) e desliga o turbo depois do boot.
_seq_stub:
    mov 0x40(%esi), %eax
    push %ecx
    push %edx
    push %eax
    call _seq_remap
    add $4, %esp
    pop %edx
    pop %ecx
    mov %eax, 0x40(%esi)
    push %eax
    mov %esi, %eax
    jmp *_seq_ret

    .globl _tm_switch_hook
    .globl _tm_switch_tramp
    .globl _tm_switch_board
# 0x5F9190: EAX = board, stack [ret, float dt], ret 4. Refresh the cabinet
# switch copy from the live JVS snapshot before the original rebuilds the word.
_tm_switch_hook:
    mov %eax, _tm_switch_board
    pop %eax                 # caller return address
    pop %ecx                 # dt argument
    push %eax                # restore [dt, caller_ret] after putting a dummy
    push %ecx                # return address for the original
    pushl $_tm_switch_post   # return address of our post-hook
    mov _tm_switch_board, %eax
    jmp *_tm_switch_tramp
_tm_switch_post:
    pushfl
    pusha
    push _tm_switch_board
    call _tm_switch_refresh
    add $4, %esp
    popa
    popfl
    ret

    .globl _tm_no_vendor_hook
    .globl _tm_no_vendor_tramp
# 0x601EC0: this in EDI, no stack args, plain ret. Run the original, then clear
# the runtime IC-vendor copy at [edi+0xAD8] without touching the record byte.
_tm_no_vendor_hook:
    pushl $_tm_no_vendor_post
    jmp *_tm_no_vendor_tramp
_tm_no_vendor_post:
    movl $0, 0xAD8(%edi)
    ret
