#ifndef BOARD_H
#define BOARD_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PS2_BASE     0x1fe00000u
#define VGA_BASE     0x1fe10000u
#define TIMER_BASE   0x1fe20000u
#define UART_BASE    0x1fe30000u
#define SEG_BASE     0x1fe50000u
#define LED_BASE     0x1fe60000u

#define VGA_COLS 80u
#define VGA_ROWS 30u

#define PS2_STATUS_EMPTY       (1u << 0)
#define PS2_STATUS_FULL        (1u << 1)
#define PS2_STATUS_OVERFLOW    (1u << 2)
#define PS2_STATUS_FRAME_ERROR (1u << 3)
/* Hardware reports start/parity/stop failures through the same error bit. */
#define PS2_STATUS_PARITY_ERROR PS2_STATUS_FRAME_ERROR

static inline void mmio_write32(uint32_t addr, uint32_t value)
{
    *(volatile uint32_t *)(uintptr_t)addr = value;
}

static inline uint32_t mmio_read32(uint32_t addr)
{
    return *(volatile uint32_t *)(uintptr_t)addr;
}

void LEDWrite(uint16_t value);
void LEDClear(void);

void SEGWriteHex(uint32_t value);
void SEGWriteText(const char *text);
void SEGWriteChar(uint8_t position, char ch, int decimal_point);
void SEGClear(void);

void VGAInit(void);
void VGAWrite(uint8_t x, uint8_t y, char ch);
void VGAWriteString(uint8_t x, uint8_t y, const char *text);
void VGAClear(void);

int PS2TryReadChar(char *out);
char PS2ReadChar(void);
int PS2ShiftActive(void);
int PS2CapsLockActive(void);
uint32_t PS2Status(void);
void PS2ClearErrors(void);

void UARTWriteChar(char ch);
void UARTWriteString(const char *text);
uint32_t TimerRead(void);
void DelayCycles(uint32_t cycles);
void DelayMs(uint32_t ms);

/* Compatibility API used by the original examples. */
void led_write(uint16_t value);
void diag_write(uint32_t value);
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

#ifdef BOARD_HOST_TEST
char BoardTestPS2Translate(uint8_t code, int extended, int shift, int caps);
#endif

#ifdef __cplusplus
}
#endif

#endif
