OUTPUT_ARCH(loongarch)
ENTRY(_start)

MEMORY
{
    DDR (rwx) : ORIGIN = 0x1c000000, LENGTH = 16M
}

SECTIONS
{
    . = ORIGIN(DDR);
    .text : ALIGN(4) { KEEP(*(.text.start)) *(.text .text.*) } > DDR
    .rodata : ALIGN(4) { *(.rodata .rodata.*) } > DDR
    .preinit_array : ALIGN(4)
    {
        PROVIDE_HIDDEN(__preinit_array_start = .);
        KEEP(*(.preinit_array))
        PROVIDE_HIDDEN(__preinit_array_end = .);
    } > DDR
    .init_array : ALIGN(4)
    {
        PROVIDE_HIDDEN(__init_array_start = .);
        KEEP(*(SORT_BY_INIT_PRIORITY(.init_array.*)))
        KEEP(*(.init_array))
        PROVIDE_HIDDEN(__init_array_end = .);
    } > DDR
    .data : ALIGN(4) { *(.data .data.*) *(.sdata .sdata.*) } > DDR
    . = ALIGN(4);
    __bss_start = .;
    .bss (NOLOAD) : ALIGN(4) { *(.bss .bss.*) *(.sbss .sbss.*) *(COMMON) } > DDR
    . = ALIGN(4);
    __bss_end = .;
    ASSERT(__bss_end <= 0x1cfff000, "application overlaps the stack")
    PROVIDE(__stack_top = 0x1cfff000);
    /DISCARD/ :
    {
        *(.comment) *(.note*) *(.eh_frame*) *(.gcc_except_table*)
        *(.fini_array*) *(.dtors*)
    }
}
