#include "board.h"

#include <stdio.h>

static int expect(char actual, char expected, const char *name)
{
    if (actual == expected) return 0;
    fprintf(stderr, "%s: got 0x%02x, expected 0x%02x\n",
            name, (unsigned char)actual, (unsigned char)expected);
    return 1;
}

int main(void)
{
    int failed = 0;
    failed |= expect(BoardTestPS2Translate(0x1c, 0, 0, 0), 'a', "a plain");
    failed |= expect(BoardTestPS2Translate(0x1c, 0, 1, 0), 'A', "a shift");
    failed |= expect(BoardTestPS2Translate(0x1c, 0, 0, 1), 'A', "a caps");
    failed |= expect(BoardTestPS2Translate(0x1c, 0, 1, 1), 'a', "a shift+caps");
    failed |= expect(BoardTestPS2Translate(0x16, 0, 1, 0), '!', "shift+1");
    failed |= expect(BoardTestPS2Translate(0x5a, 1, 1, 0), '\r', "extended enter+shift");
    failed |= expect(BoardTestPS2Translate(0x5a, 1, 0, 1), '\r', "extended enter+caps");
    failed |= expect(BoardTestPS2Translate(0x4a, 1, 1, 1), '/', "keypad slash");
    failed |= expect(BoardTestPS2Translate(0x75, 1, 0, 0), 0, "extended arrow");
    return failed;
}
