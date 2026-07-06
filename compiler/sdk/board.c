#include "board.h"

#define VGA_CLEAR_ADDR (VGA_BASE + (0xfffu << 2))
#define VGA_FRAME_ADDR (VGA_BASE + (0xffeu << 2))

static uint32_t vga_addr(unsigned int x, unsigned int y)
{
    return VGA_BASE + (((y * VGA_COLS) + x) << 2);
}

static void vga_wait_idle(void)
{
    while (mmio_read32(VGA_CLEAR_ADDR) & 1u) {
    }
}

void vga_clear(void)
{
    mmio_write32(VGA_CLEAR_ADDR, 1u);
    vga_wait_idle();
}

void vga_draw_frame(void)
{
    mmio_write32(VGA_FRAME_ADDR, 1u);
    vga_wait_idle();
}

void vga_putc_xy(unsigned int x, unsigned int y, char ch)
{
    if (x >= VGA_COLS || y >= VGA_ROWS) {
        return;
    }
    mmio_write32(vga_addr(x, y), (uint32_t)(uint8_t)ch);
}

void vga_puts_xy(unsigned int x, unsigned int y, const char *text)
{
    while (*text && x < VGA_COLS) {
        vga_putc_xy(x, y, *text);
        ++x;
        ++text;
    }
}

char vga_getc_xy(unsigned int x, unsigned int y)
{
    if (x >= VGA_COLS || y >= VGA_ROWS) {
        return 0;
    }
    return (char)(mmio_read32(vga_addr(x, y)) & 0xffu);
}

uint32_t ps2_status(void)
{
    return mmio_read32(PS2_BASE);
}

int ps2_getchar_nonblock(void)
{
    if (ps2_status() & PS2_STATUS_EMPTY) {
        return -1;
    }
    return (int)(mmio_read32(PS2_BASE + 4u) & 0xffu);
}

char ps2_getchar(void)
{
    int ch;
    do {
        ch = ps2_getchar_nonblock();
    } while (ch < 0);
    return (char)ch;
}

void uart_putc(char ch)
{
    while (mmio_read32(UART_BASE) & 1u) {
    }
    mmio_write32(UART_BASE, (uint32_t)(uint8_t)ch);
}

void uart_puts(const char *text)
{
    while (*text) {
        if (*text == '\n') {
            uart_putc('\r');
        }
        uart_putc(*text);
        ++text;
    }
}

uint32_t timer_read(void)
{
    return mmio_read32(TIMER_BASE);
}

void delay_cycles(uint32_t cycles)
{
    uint32_t start = timer_read();
    while ((uint32_t)(timer_read() - start) < cycles) {
    }
}

void delay_ms(uint32_t ms)
{
    while (ms != 0u) {
        delay_cycles(100000u);
        --ms;
    }
}

void led_write(uint8_t value)
{
    mmio_write32(LED_BASE, value);
}

void diag_write(uint32_t value)
{
    mmio_write32(LED_BASE + 4u, value);
}
