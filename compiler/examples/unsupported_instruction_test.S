    /* Negative ISA-check fixture: this file must never build successfully. */
    .section .text.start, "ax"
    .globl _start
_start:
    bstrpick.w $r0, $r0, 0, 0  /* decoded by the ISA, not implemented by CPU.v */
    .word 0xffffffff  /* no instruction in the CPU mask/value allowlist */
1:
    b 1b
