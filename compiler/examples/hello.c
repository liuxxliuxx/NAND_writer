#include "board.h"
#include "mini_libc.h"

int main(void)
{
    uint16_t value = 0x1234u;
    VGAInit();
    VGAWriteString(0, 0, "Booted from NAND at 0x1c000000");
    UARTWriteString("NAND boot application ready\n");
    SEGWriteText("HELLO-01");

    for (;;) {
        LEDWrite(value);
        SEGWriteHex(value);
        printf("timer=%08x led=%04x\n", TimerRead(), value);
        value = (uint16_t)(value + 0x1111u);
        DelayMs(500u);
    }
}
