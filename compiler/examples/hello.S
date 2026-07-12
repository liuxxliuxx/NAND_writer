    .section .text.start, "ax"
    .globl _start
    .align 2

    .macro LI reg, val
        lu12i.w \reg, (((((\val) >> 12) & 0xfffff) ^ 0x80000) - 0x80000)
        .if ((\val) & 0xfff)
        ori     \reg, \reg, ((\val) & 0xfff)
        .endif
    .endm

_start:
    LI      $sp, 0x1cfff000
    la.local $r12, __bss_start
    la.local $r13, __bss_end
1:
    beq     $r12, $r13, 2f
    st.w    $zero, $r12, 0
    addi.w  $r12, $r12, 4
    b       1b
2:
    bl      __libc_init_array
    bl      main
3:
    b       3b

    .section .text, "ax"
    .globl main
    .align 2
main:
    LI      $a0, 0x1234
    bl      LEDWrite
    la.local $a0, message
    bl      UARTWriteString
4:
    b       4b

    .section .rodata, "a"
message:
    .asciz  "assembly application ready\n"
