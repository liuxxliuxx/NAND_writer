#include <stddef.h>

typedef void (*init_function)(void);

extern init_function __preinit_array_start[];
extern init_function __preinit_array_end[];
extern init_function __init_array_start[];
extern init_function __init_array_end[];

/* Required by C++ objects even though this target never unloads an image. */
void *__dso_handle;

void __libc_init_array(void)
{
    init_function *function;
    for (function = __preinit_array_start; function != __preinit_array_end; ++function) {
        (*function)();
    }
    for (function = __init_array_start; function != __init_array_end; ++function) {
        (*function)();
    }
}

int atexit(void (*function)(void))
{
    (void)function;
    return 0;
}

int __cxa_atexit(void (*function)(void *), void *argument, void *dso)
{
    (void)function;
    (void)argument;
    (void)dso;
    return 0;
}

void __cxa_pure_virtual(void)
{
    for (;;) {
    }
}
