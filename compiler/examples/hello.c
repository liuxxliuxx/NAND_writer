#include "board.h"
#include "mini_libc.h"

int main(void)
{
    unsigned int blink = 0;

    vga_clear();
    vga_puts_xy(0, 0, "Hello from DDR NAND boot");
    vga_puts_xy(0, 1, "UART: 115200 8N1");
    uart_puts("hello: booted at 0x80000000\n");

    while (1) {
        led_write((uint8_t)blink);
        diag_write(0x80000000u | (blink & 0xffu));
        printf("timer=%08x led=%02x\n", timer_read(), blink & 0xffu);
        blink++;
        delay_ms(500);
    }
}
