#include <stdint.h>

template <uint16_t Value>
struct Constant {
    static constexpr uint16_t value = Value;
};

extern "C" uint16_t MixedCppValue(void)
{
    return Constant<0x1234u>::value;
}
