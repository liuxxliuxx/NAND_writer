#include "mini_libc.h"

#include <stdarg.h>
#include <stdint.h>

#include "board.h"

void *memcpy(void *dst, const void *src, size_t n)
{
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    while (n-- != 0u) {
        *d++ = *s++;
    }
    return dst;
}

void *memset(void *dst, int value, size_t n)
{
    uint8_t *d = (uint8_t *)dst;
    while (n-- != 0u) {
        *d++ = (uint8_t)value;
    }
    return dst;
}

size_t strlen(const char *s)
{
    const char *p = s;
    while (*p) {
        ++p;
    }
    return (size_t)(p - s);
}

int strcmp(const char *a, const char *b)
{
    while (*a && (*a == *b)) {
        ++a;
        ++b;
    }
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

int putchar(int ch)
{
    uart_putc((char)ch);
    return ch;
}

int puts(const char *s)
{
    uart_puts(s);
    uart_putc('\n');
    return 0;
}

static void print_unsigned(unsigned int value, unsigned int base, int width, char pad)
{
    char buf[33];
    int pos = 0;
    do {
        unsigned int digit = value % base;
        buf[pos++] = (char)(digit < 10u ? ('0' + digit) : ('a' + digit - 10u));
        value /= base;
    } while (value != 0u);

    while (pos < width) {
        uart_putc(pad);
        --width;
    }
    while (pos != 0) {
        uart_putc(buf[--pos]);
    }
}

static void print_signed(int value)
{
    if (value < 0) {
        uart_putc('-');
        print_unsigned((unsigned int)(-value), 10u, 0, ' ');
    } else {
        print_unsigned((unsigned int)value, 10u, 0, ' ');
    }
}

int printf(const char *fmt, ...)
{
    va_list ap;
    int count = 0;
    va_start(ap, fmt);
    while (*fmt) {
        if (*fmt != '%') {
            uart_putc(*fmt++);
            ++count;
            continue;
        }

        ++fmt;
        char pad = ' ';
        int width = 0;
        if (*fmt == '0') {
            pad = '0';
            ++fmt;
        }
        while (*fmt >= '0' && *fmt <= '9') {
            width = width * 10 + (*fmt - '0');
            ++fmt;
        }

        switch (*fmt) {
        case 'c':
            uart_putc((char)va_arg(ap, int));
            break;
        case 's': {
            const char *s = va_arg(ap, const char *);
            uart_puts(s ? s : "(null)");
            break;
        }
        case 'd':
            print_signed(va_arg(ap, int));
            break;
        case 'u':
            print_unsigned(va_arg(ap, unsigned int), 10u, width, pad);
            break;
        case 'x':
        case 'X':
            print_unsigned(va_arg(ap, unsigned int), 16u, width, pad);
            break;
        case '%':
            uart_putc('%');
            break;
        default:
            uart_putc('%');
            uart_putc(*fmt);
            break;
        }
        if (*fmt) {
            ++fmt;
        }
    }
    va_end(ap);
    return count;
}
