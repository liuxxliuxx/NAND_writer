#ifndef BOARD_H
#define BOARD_H

#include <stdint.h>

#define PS2_BASE   0x1fe00000u
#define VGA_BASE   0x1fe10000u
#define TIMER_BASE 0x1fe20000u
#define UART_BASE  0x1fe30000u
#define NAND_BASE  0x1fd00000u
#define LED_BASE   0x1fe60000u

#define VGA_COLS 80u
#define VGA_ROWS 30u

#define PS2_STATUS_EMPTY    (1u << 0)
#define PS2_STATUS_FULL     (1u << 1)
#define PS2_STATUS_OVERFLOW (1u << 2)
#define PS2_STATUS_SHIFT    (1u << 3)
#define PS2_STATUS_CAPS     (1u << 4)

static inline void mmio_write32(uint32_t addr, uint32_t value)
{
    *(volatile uint32_t *)addr = value;
}

static inline uint32_t mmio_read32(uint32_t addr)
{
    return *(volatile uint32_t *)addr;
}

void vga_clear(void);
void vga_draw_frame(void);
void vga_putc_xy(unsigned int x, unsigned int y, char ch);
void vga_puts_xy(unsigned int x, unsigned int y, const char *text);
char vga_getc_xy(unsigned int x, unsigned int y);

uint32_t ps2_status(void);
int ps2_getchar_nonblock(void);
char ps2_getchar(void);

void uart_putc(char ch);
void uart_puts(const char *text);

uint32_t timer_read(void);
void delay_cycles(uint32_t cycles);
void delay_ms(uint32_t ms);

void led_write(uint8_t value);
void diag_write(uint32_t value);

#endif
