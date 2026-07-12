#include "board.h"

template <typename T>
constexpr T doubled(T value)
{
    return value + value;
}

class LedSource {
public:
    virtual uint16_t value() const = 0;
};

class Counter final : public LedSource {
public:
    explicit Counter(uint16_t initial) : current_(initial) {}

    uint16_t value() const override { return current_; }
    void advance() { current_ = static_cast<uint16_t>(current_ + 0x0111u); }

private:
    uint16_t current_;
};

static Counter counter(doubled<uint16_t>(0x091au));

int main()
{
    VGAInit();
    VGAWriteString(0, 0, "Bare-metal C++17 ready");
    SEGWriteText("CPP-17  ");
    const auto show = [](const LedSource &source) { LEDWrite(source.value()); };
    for (;;) {
        show(counter);
        counter.advance();
        DelayMs(250u);
    }
}
