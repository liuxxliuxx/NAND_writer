#include "board.h"

#define VGA_CLEAR_ADDR (VGA_BASE + (0xfffu << 2))
#define PS2_DATA_ADDR  (PS2_BASE + 4u)
#define PS2_CLEAR_ADDR (PS2_BASE + 8u)
#define SEG_DATA0_ADDR (SEG_BASE + 0u)
#define SEG_DATA1_ADDR (SEG_BASE + 4u)
#define SEG_ENABLE_ADDR (SEG_BASE + 8u)

static uint32_t segment_words[2];
static uint8_t ps2_break;
static uint8_t ps2_extended;
static uint8_t ps2_left_shift;
static uint8_t ps2_right_shift;
static uint8_t ps2_caps_lock;
static char ps2_chars[16];
static uint8_t ps2_q_read;
static uint8_t ps2_q_write;

static uint32_t vga_addr(unsigned int x, unsigned int y)
{
    return VGA_BASE + (((y * VGA_COLS) + x) << 2);
}

static void vga_wait_idle(void)
{
    while (mmio_read32(VGA_CLEAR_ADDR) & 1u) {
    }
}

void LEDWrite(uint16_t value)
{
    mmio_write32(LED_BASE, value);
}

void LEDClear(void)
{
    LEDWrite(0u);
}

static uint8_t segment_encode(char ch)
{
    /* bit0..7 = A,B,C,D,E,F,G,DP; one means illuminated. */
    if (ch >= 'a' && ch <= 'z') {
        ch = (char)(ch - 'a' + 'A');
    }
    switch (ch) {
    case '0': return 0x3fu;
    case '1': return 0x06u;
    case '2': return 0x5bu;
    case '3': return 0x4fu;
    case '4': return 0x66u;
    case '5': return 0x6du;
    case '6': return 0x7du;
    case '7': return 0x07u;
    case '8': return 0x7fu;
    case '9': return 0x6fu;
    case 'A': return 0x77u;
    case 'B': return 0x7cu;
    case 'C': return 0x39u;
    case 'D': return 0x5eu;
    case 'E': return 0x79u;
    case 'F': return 0x71u;
    case 'H': return 0x76u;
    case 'L': return 0x38u;
    case 'P': return 0x73u;
    case 'U': return 0x3eu;
    case '-': return 0x40u;
    default: return 0u;
    }
}

static void segment_commit(void)
{
    mmio_write32(SEG_DATA0_ADDR, segment_words[0]);
    mmio_write32(SEG_DATA1_ADDR, segment_words[1]);
    mmio_write32(SEG_ENABLE_ADDR, 0xffu);
}

void SEGWriteChar(uint8_t position, char ch, int decimal_point)
{
    uint8_t pattern;
    uint32_t shift;
    uint32_t index;
    if (position >= 8u) {
        return;
    }
    pattern = segment_encode(ch);
    if (decimal_point) {
        pattern |= 0x80u;
    }
    index = position >> 2;
    shift = ((uint32_t)position & 3u) * 8u;
    segment_words[index] = (segment_words[index] & ~(0xffu << shift)) | ((uint32_t)pattern << shift);
    segment_commit();
}

void SEGWriteHex(uint32_t value)
{
    int position;
    static const char hex[] = "0123456789ABCDEF";
    for (position = 7; position >= 0; --position) {
        uint8_t digit = (uint8_t)(value & 0x0fu);
        uint32_t index = (uint32_t)position >> 2;
        uint32_t shift = ((uint32_t)position & 3u) * 8u;
        segment_words[index] = (segment_words[index] & ~(0xffu << shift)) |
                               ((uint32_t)segment_encode(hex[digit]) << shift);
        value >>= 4;
    }
    segment_commit();
}

void SEGWriteText(const char *text)
{
    uint8_t position;
    for (position = 0; position < 8u; ++position) {
        char ch = (text && *text) ? *text++ : ' ';
        uint32_t index = position >> 2;
        uint32_t shift = ((uint32_t)position & 3u) * 8u;
        segment_words[index] = (segment_words[index] & ~(0xffu << shift)) |
                               ((uint32_t)segment_encode(ch) << shift);
    }
    segment_commit();
}

void SEGClear(void)
{
    segment_words[0] = 0u;
    segment_words[1] = 0u;
    mmio_write32(SEG_DATA0_ADDR, 0u);
    mmio_write32(SEG_DATA1_ADDR, 0u);
    mmio_write32(SEG_ENABLE_ADDR, 0u);
}

void VGAClear(void)
{
    mmio_write32(VGA_CLEAR_ADDR, 1u);
    vga_wait_idle();
}

void VGAInit(void)
{
    VGAClear();
}

void VGAWrite(uint8_t x, uint8_t y, char ch)
{
    if (x < VGA_COLS && y < VGA_ROWS) {
        mmio_write32(vga_addr(x, y), (uint32_t)(uint8_t)ch);
    }
}

void VGAWriteString(uint8_t x, uint8_t y, const char *text)
{
    if (y >= VGA_ROWS || text == 0) {
        return;
    }
    while (*text && x < VGA_COLS) {
        VGAWrite(x++, y, *text++);
    }
}

uint32_t PS2Status(void)
{
    return mmio_read32(PS2_BASE);
}

void PS2ClearErrors(void)
{
    mmio_write32(PS2_CLEAR_ADDR, 1u);
}

static char ps2_letter(uint8_t code)
{
    switch (code) {
    case 0x1c: return 'a'; case 0x32: return 'b'; case 0x21: return 'c';
    case 0x23: return 'd'; case 0x24: return 'e'; case 0x2b: return 'f';
    case 0x34: return 'g'; case 0x33: return 'h'; case 0x43: return 'i';
    case 0x3b: return 'j'; case 0x42: return 'k'; case 0x4b: return 'l';
    case 0x3a: return 'm'; case 0x31: return 'n'; case 0x44: return 'o';
    case 0x4d: return 'p'; case 0x15: return 'q'; case 0x2d: return 'r';
    case 0x1b: return 's'; case 0x2c: return 't'; case 0x3c: return 'u';
    case 0x2a: return 'v'; case 0x1d: return 'w'; case 0x22: return 'x';
    case 0x35: return 'y'; case 0x1a: return 'z'; default: return 0;
    }
}

static char ps2_symbol(uint8_t code, int shifted)
{
    switch (code) {
    case 0x16: return shifted ? '!' : '1'; case 0x1e: return shifted ? '@' : '2';
    case 0x26: return shifted ? '#' : '3'; case 0x25: return shifted ? '$' : '4';
    case 0x2e: return shifted ? '%' : '5'; case 0x36: return shifted ? '^' : '6';
    case 0x3d: return shifted ? '&' : '7'; case 0x3e: return shifted ? '*' : '8';
    case 0x46: return shifted ? '(' : '9'; case 0x45: return shifted ? ')' : '0';
    case 0x0e: return shifted ? '~' : '`'; case 0x4e: return shifted ? '_' : '-';
    case 0x55: return shifted ? '+' : '='; case 0x54: return shifted ? '{' : '[';
    case 0x5b: return shifted ? '}' : ']'; case 0x5d: return shifted ? '|' : '\\';
    case 0x4c: return shifted ? ':' : ';'; case 0x52: return shifted ? '"' : '\'';
    case 0x41: return shifted ? '<' : ','; case 0x49: return shifted ? '>' : '.';
    case 0x4a: return shifted ? '?' : '/'; case 0x29: return ' ';
    case 0x5a: return '\r'; case 0x66: return '\b'; case 0x0d: return '\t';
    default: return 0;
    }
}

static void ps2_queue(char ch)
{
    uint8_t next = (uint8_t)((ps2_q_write + 1u) & 15u);
    if (next != ps2_q_read) {
        ps2_chars[ps2_q_write] = ch;
        ps2_q_write = next;
    }
}

static char ps2_translate_make(uint8_t code, int extended, int shift, int caps)
{
    char letter;
    if (extended) {
        if (code == 0x5au) return '\r';
        if (code == 0x4au) return '/';
        return 0;
    }
    letter = ps2_letter(code);
    if (letter) {
        if ((shift != 0) ^ (caps != 0)) {
            letter = (char)(letter - 'a' + 'A');
        }
        return letter;
    }
    return ps2_symbol(code, shift);
}

#ifdef BOARD_HOST_TEST
char BoardTestPS2Translate(uint8_t code, int extended, int shift, int caps)
{
    return ps2_translate_make(code, extended, shift, caps);
}
#endif

static void ps2_process(uint8_t code)
{
    int shift;
    char ch;
    if (code == 0xe0u) { ps2_extended = 1u; return; }
    if (code == 0xf0u) { ps2_break = 1u; return; }
    if (!ps2_extended && code == 0x12u) {
        ps2_left_shift = ps2_break ? 0u : 1u;
    } else if (!ps2_extended && code == 0x59u) {
        ps2_right_shift = ps2_break ? 0u : 1u;
    } else if (!ps2_extended && code == 0x58u && !ps2_break) {
        ps2_caps_lock ^= 1u;
    } else if (!ps2_break) {
        shift = ps2_left_shift || ps2_right_shift;
        ch = ps2_translate_make(code, ps2_extended, shift, ps2_caps_lock);
        if (ch) {
            ps2_queue(ch);
        }
    }
    ps2_break = 0u;
    ps2_extended = 0u;
}

static void ps2_pump(void)
{
    uint32_t status;
    while (!((status = PS2Status()) & PS2_STATUS_EMPTY)) {
        if (status & (PS2_STATUS_OVERFLOW | PS2_STATUS_FRAME_ERROR | PS2_STATUS_PARITY_ERROR)) {
            PS2ClearErrors();
        }
        ps2_process((uint8_t)mmio_read32(PS2_DATA_ADDR));
    }
}

int PS2TryReadChar(char *out)
{
    if (out == 0) {
        return 0;
    }
    ps2_pump();
    if (ps2_q_read == ps2_q_write) {
        return 0;
    }
    *out = ps2_chars[ps2_q_read];
    ps2_q_read = (uint8_t)((ps2_q_read + 1u) & 15u);
    return 1;
}

char PS2ReadChar(void)
{
    char ch;
    while (!PS2TryReadChar(&ch)) {
    }
    return ch;
}

int PS2ShiftActive(void)
{
    ps2_pump();
    return ps2_left_shift || ps2_right_shift;
}

int PS2CapsLockActive(void)
{
    ps2_pump();
    return ps2_caps_lock != 0u;
}

void UARTWriteChar(char ch)
{
    while (mmio_read32(UART_BASE) & 1u) {
    }
    mmio_write32(UART_BASE, (uint32_t)(uint8_t)ch);
}

void UARTWriteString(const char *text)
{
    while (text && *text) {
        if (*text == '\n') UARTWriteChar('\r');
        UARTWriteChar(*text++);
    }
}

uint32_t TimerRead(void) { return mmio_read32(TIMER_BASE); }

void DelayCycles(uint32_t cycles)
{
    uint32_t start = TimerRead();
    while ((uint32_t)(TimerRead() - start) < cycles) {
    }
}

void DelayMs(uint32_t ms)
{
    while (ms--) DelayCycles(25000u);
}

void led_write(uint16_t value) { LEDWrite(value); }
void diag_write(uint32_t value) { SEGWriteHex(value); }
void vga_clear(void) { VGAClear(); }
void vga_putc_xy(unsigned int x, unsigned int y, char ch)
{
    if (x < VGA_COLS && y < VGA_ROWS) VGAWrite((uint8_t)x, (uint8_t)y, ch);
}
void vga_puts_xy(unsigned int x, unsigned int y, const char *text)
{
    if (x < VGA_COLS && y < VGA_ROWS) VGAWriteString((uint8_t)x, (uint8_t)y, text);
}
char vga_getc_xy(unsigned int x, unsigned int y)
{
    if (x >= VGA_COLS || y >= VGA_ROWS) return 0;
    return (char)(mmio_read32(vga_addr(x, y)) & 0xffu);
}
void vga_draw_frame(void)
{
    unsigned int x, y;
    for (x = 0; x < VGA_COLS; ++x) { VGAWrite((uint8_t)x, 0, '-'); VGAWrite((uint8_t)x, VGA_ROWS - 1u, '-'); }
    for (y = 1; y + 1u < VGA_ROWS; ++y) { VGAWrite(0, (uint8_t)y, '|'); VGAWrite(VGA_COLS - 1u, (uint8_t)y, '|'); }
}
uint32_t ps2_status(void) { return PS2Status(); }
int ps2_getchar_nonblock(void) { char ch; return PS2TryReadChar(&ch) ? (int)(uint8_t)ch : -1; }
char ps2_getchar(void) { return PS2ReadChar(); }
void uart_putc(char ch) { UARTWriteChar(ch); }
void uart_puts(const char *text) { UARTWriteString(text); }
uint32_t timer_read(void) { return TimerRead(); }
void delay_cycles(uint32_t cycles) { DelayCycles(cycles); }
void delay_ms(uint32_t ms) { DelayMs(ms); }
