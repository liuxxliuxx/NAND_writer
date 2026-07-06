#include "board.h"

static void show_key(char ch)
{
    vga_putc_xy(13, 4, ch);
    uart_putc(ch);
    uart_putc('\n');
}

int main(void)
{
    vga_clear();
    vga_draw_frame();
    vga_puts_xy(2, 0, "Tetris key test");
    vga_puts_xy(2, 2, "Use A/D/S/W and space.");
    vga_puts_xy(2, 4, "last key: ?");
    uart_puts("tetris key test: use A/D/S/W and space\n");
    led_write(0x0f);

    while (1) {
        int ch = ps2_getchar_nonblock();
        if (ch < 0) {
            continue;
        }
        if (ch >= 'a' && ch <= 'z') {
            ch = ch - 'a' + 'A';
        }
        if (ch == 'A') {
            show_key('L');
        } else if (ch == 'D') {
            show_key('R');
        } else if (ch == 'S') {
            show_key('D');
        } else if (ch == 'W') {
            show_key('T');
        } else if (ch == ' ') {
            show_key('*');
        } else {
            show_key((char)ch);
        }
    }
}
