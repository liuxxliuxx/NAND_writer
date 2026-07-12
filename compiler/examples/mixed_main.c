#include "board.h"

uint16_t MixedCppValue(void);

int main(void)
{
    uint16_t value = MixedCppValue();
    LEDWrite(value);
    SEGWriteHex(value);
    for (;;) {
    }
}
