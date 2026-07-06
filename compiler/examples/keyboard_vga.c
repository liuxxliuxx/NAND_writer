#include "board.h"
#include "mini_libc.h"

int main(void)
{
    unsigned int x = 0;
    unsigned int y = 2;

    vga_clear();
    vga_puts_xy(0, 0, "PS/2 keyboard echo");
    vga_puts_xy(0, 1, "Typed chars appear below and on UART.");
    uart_puts("keyboard_vga ready\n");
    led_write(0x55);

    while (1) {
        int ch = ps2_getchar_nonblock();
        if (ch < 0) {
            continue;
        }
        uart_putc((char)ch);
        if (ch == '\r') {
            x = 0;
            if (++y >= VGA_ROWS) {
                y = 2;
                vga_clear();
            }
            continue;
        }
        if (ch == '\b') {
            if (x != 0) {
                --x;
                vga_putc_xy(x, y, ' ');
            }
            continue;
        }
        vga_putc_xy(x, y, (char)ch);
        if (++x >= VGA_COLS) {
            x = 0;
            if (++y >= VGA_ROWS) {
                y = 2;
                vga_clear();
            }
        }
    }
}
