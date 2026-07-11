#include "board.h"

int main(void)
{
    uint8_t x = 0u, y = 2u;
    VGAInit();
    VGAWriteString(0, 0, "PS/2 Set-2 keyboard echo");
    UARTWriteString("keyboard ready\n");
    LEDWrite(0x0055u);

    for (;;) {
        char ch;
        if (!PS2TryReadChar(&ch)) continue;
        UARTWriteChar(ch);
        if (ch == '\r') {
            x = 0u;
            if (++y >= VGA_ROWS) { VGAInit(); y = 2u; }
        } else if (ch == '\b') {
            if (x) VGAWrite(--x, y, ' ');
        } else {
            VGAWrite(x++, y, ch);
            if (x >= VGA_COLS) { x = 0u; if (++y >= VGA_ROWS) { VGAInit(); y = 2u; } }
        }
    }
}
