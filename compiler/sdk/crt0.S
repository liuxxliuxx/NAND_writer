    .section .text.start, "ax"
    .globl _start
    .align 2

#ifndef STACK_TOP
#define STACK_TOP 0x81000000
#endif

    .macro LI reg, val
        lu12i.w \reg, (((((\val) >> 12) & 0xfffff) ^ 0x80000) - 0x80000)
        .if ((\val) & 0xfff)
        ori     \reg, \reg, ((\val) & 0xfff)
        .endif
    .endm

_start:
    LI      $sp, STACK_TOP

    la.local $r12, __bss_start
    la.local $r13, __bss_end
1:
    beq     $r12, $r13, 2f
    st.w    $zero, $r12, 0
    addi.w  $r12, $r12, 4
    b       1b
2:
    bl      main
3:
    b       3b
