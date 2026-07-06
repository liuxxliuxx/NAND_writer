# LoongArch C 编译 + NAND Payload 工具

这个目录提供一个面向板级裸机程序的图形化工具。你只需要写 C/ASM 源码，工具会完成：

- 调用 WSL 里的 `loongarch32r-linux-gnusf-*` 交叉编译器。
- 生成 `ELF / BIN / MAP / DIS / SIZE`。
- 把程序打包成 NAND_writer 使用的 2048B/page 主数据镜像。
- 更新 `NAND_writer.srcs/sources_1/new/payload_rom.v` 和 `payload_meta.txt`。

它不会生成 `.bit`，也不会调用 Vivado。更新 `payload_rom.v` 以后，你仍然按原来的 NAND_writer/Vivado 流程生成或使用烧写器 bitstream。

## 当前推荐启动链路

现在推荐使用 `Full_pipeline_CPU` 的本地 ROM loader 模式：

```verilog
// `define BOARD_EXP0_SELFTEST
`define BOARD_NAND_LOADER
```

CPU 仍从老的稳定入口 `0x1c000000` 复位启动。`0x1c000000` 里放一个很小的 loader，它会：

1. 通过 NAND MMIO 读 page 0 header。
2. 从 page 1 开始读取程序内容。
3. 把程序复制到 DDR `0x80000000`。
4. 跳转到 header 里的 entry address，默认也是 `0x80000000`。

这条路径避免了直接让硬件 boot DMA 控制 CPU reset 和 DDR reset 的复杂互锁，也保留了你原来能驱动 VGA 的本地 ROM 启动基础。

## 1. 启动 GUI

在 Windows PowerShell 里进入 NAND_writer 目录：

```powershell
cd C:\Users\liuxx\Desktop\small_term\NAND_writer
py compiler_gui.py
```

窗口默认会加载示例：

```text
compiler\examples\hello.c
```

## 2. 选择交叉编译工具链

工具链目录请选择 `bin` 目录，例如：

```text
C:\Users\liuxx\Downloads\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin
```

GUI 后端会自动把 Windows 路径转换成 WSL 路径，例如：

```text
/mnt/c/Users/liuxx/Downloads/loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0/bin
```

实际调用的工具包括：

```text
loongarch32r-linux-gnusf-gcc
loongarch32r-linux-gnusf-objcopy
loongarch32r-linux-gnusf-objdump
loongarch32r-linux-gnusf-size
```

## 3. GUI 参数说明

- `工具链目录`：LoongArch 交叉编译器的 `bin` 目录。
- `输出目录`：生成 `app.elf/app.bin/app.dis` 等文件的位置。
- `程序名`：输出文件名前缀，默认 `app`。
- `优化`：`-O0/-O1/-O2/-Os`。调试建议先用 `-O0`。
- `最大页数`：默认 64 页。每页 2048B 主数据，总主数据 128KiB。
- `load`：程序复制到 DDR 的地址，默认 `0x80000000`。
- `entry`：loader 复制完成后跳转的入口，默认 `0x80000000`。
- `stack`：C 运行时设置的栈顶，默认 `0x81000000`。
- `源文件`：可以添加一个或多个 `.c/.S/.s` 文件。

按钮含义：

- `编译`：只生成 ELF/BIN/MAP/DIS/SIZE。
- `生成 NAND Payload`：把已有 BIN 打包成 `app_nand_main.bin`。
- `更新 payload_rom.v`：把已有 payload 写入 NAND_writer 的 ROM。
- `一键编译并更新 ROM`：依次完成编译、打包、更新 ROM。

## 4. 写 C 程序

裸机程序不使用 Linux 系统调用，也不依赖完整 libc。最小例子：

```c
#include "board.h"
#include "mini_libc.h"

int main(void)
{
    diag_write(0x80000001);
    vga_clear();
    vga_puts_xy(0, 0, "hello from DDR");
    uart_puts("hello uart\n");
    led_write(0xff);

    while (1) {
    }
}
```

建议每个大程序一开始先写一次 `diag_write()`。如果 VGA 黑屏，七段管还能告诉你程序有没有进 `main()`。

## 5. SDK 函数

头文件：

```c
#include "board.h"
#include "mini_libc.h"
```

常用外设函数：

```c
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

int printf(const char *fmt, ...);
```

VGA 是 80x30 文本模式。SDK 已按当前 SoC 的 word-aligned MMIO 处理 VGA 地址，C 程序里不要再手写旧 demo 里的地址偏移。

## 6. 输出文件

一键流程完成后，重点文件是：

```text
compiler\build\app.elf
compiler\build\app.bin
compiler\build\app.map
compiler\build\app.dis
compiler\build\app.size.txt
compiler\build\app_nand_main.bin
compiler\build\app_nand_main.txt
NAND_writer.srcs\sources_1\new\payload_rom.v
NAND_writer.srcs\sources_1\new\payload_meta.txt
```

`app.dis` 用来看第一条指令和函数地址。正常情况下 `_start`/入口应在 `0x80000000` 附近。

## 7. NAND Payload 格式

`app_nand_main.bin` 不是 2112B/page 的 raw NAND dump，而是给当前 NAND_writer 使用的 2048B/page 主数据镜像。

page 0 是 header：

```text
word0: magic = 0x4e424f54
word1: load address，默认 0x80000000
word2: payload word count
word3: entry address，默认 0x80000000
```

page 1 开始是程序二进制内容。每页 2048B，不足补 `0xff`。

默认最大 64 页，总主数据 128KiB。page 0 被 header 占用，所以程序有效容量约 126KiB。超过容量时工具会报错，并且不会更新 `payload_rom.v`。

## 8. 检查当前 payload

可以在 PowerShell 里检查 header：

```powershell
$p='C:\Users\liuxx\Desktop\small_term\NAND_writer\compiler\build\app_nand_main.bin'
$b=[System.IO.File]::ReadAllBytes($p)
'magic=0x{0:x8} load=0x{1:x8} words={2} entry=0x{3:x8}' -f `
  [BitConverter]::ToUInt32($b,0), `
  [BitConverter]::ToUInt32($b,4), `
  [BitConverter]::ToUInt32($b,8), `
  [BitConverter]::ToUInt32($b,12)
```

正常 hello 示例应看到：

```text
magic=0x4e424f54
load=0x80000000
entry=0x80000000
```

`payload_meta.txt` 会记录 used pages。比如 `used_pages=3` 表示当前程序实际用了 3 个 NAND 主数据页。

## 9. Full_pipeline_CPU 配置

正常运行大程序时：

```verilog
// Full_pipeline_CPU.srcs/sources_1/new/stage_config.vh
// `define BOARD_EXP0_SELFTEST
`define BOARD_NAND_LOADER
```

不要启用旧的 `NAND_BOOT_TO_DDR` 直接 reset 到 DDR 方式。当前稳定方案是：

```text
CPU RESET_PC = 0x1c000000
local ROM loader reads NAND
loader copies app to DDR 0x80000000
loader jumps to 0x80000000
```

如果你只想回到老的板级自测/VGA 自测：

```verilog
`define BOARD_EXP0_SELFTEST
// `define BOARD_NAND_LOADER
```

## 10. 重新生成本地 loader ROM

如果改了 `Full_pipeline_CPU\bootloader\nand_ddr_loader.S`，需要运行：

```powershell
cd C:\Users\liuxx\Desktop\small_term
py Full_pipeline_CPU\tools\generate_nand_loader_rom.py
```

这个脚本会调用 WSL 里的 LoongArch gcc，并重写：

```text
Full_pipeline_CPU\Full_pipeline_CPU.srcs\sources_1\new\nand_loader_rom.vh
```

## 11. 上板流程

推荐顺序：

1. 用 GUI 选择 C 源文件，点击 `一键编译并更新 ROM`。
2. 确认 `payload_meta.txt` 里的 `used_pages` 没超过 `burner_pages=64`。
3. 用 NAND_writer 工程生成或使用最新的烧写器 bitstream，把 payload 写入 NAND。
4. 用 Full_pipeline_CPU 工程生成 SoC bitstream，确保 `BOARD_NAND_LOADER` 已启用。
5. 下载 SoC bitstream。
6. 观察七段管、LED、VGA、UART。

## 12. 诊断码

七段管显示的是 `diag_value`。复位后默认通常是：

```text
55550000
```

loader 会写：

```text
b0070001  loader 开始运行
b0070010  正在发 NAND reset
b0070012  NAND reset 已完成
b0070020  正在读 page 0 header
b0070022  page 0 header 已读完
b0070002  header 正确，准备复制 payload
b0070005  payload 已复制，准备跳转 entry
bad00001  page 0 magic 错
bad00002  NAND 控制器报告 error
```

等待 NAND 时会显示 `b007xxxx` 形式的实时状态。低位含义：

```text
bit0     busy
bit1     done
bit3     error
bit4     status valid
bits12:8 NAND 控制器状态机 state
bit13    外部 NAND_RDY
```

例如 `b0071511` 表示卡在 reset wait state `0x15`，busy=1，NAND_RDY=0。
`b0073511` 表示同一个 state 里 NAND_RDY=1，正常应该很快跳走。

C 程序进入 `main()` 后，建议立刻写一个自己的值，例如：

```c
diag_write(0x80000001);
```

这样能区分“loader 没跑”、“loader 跑完但没跳到 DDR”、“已经进 main 但 VGA 没显示”。

## 13. 常见问题

### GUI 里 `--opt` 报错

命令行脚本支持 `--opt=-O0`。GUI 已经按这个形式传参。不要手动写成 `--opt -O0`。

### WSL 或 gcc 找不到

先在 PowerShell 检查：

```powershell
wsl echo ok
```

再在 WSL 检查：

```sh
which loongarch32r-linux-gnusf-gcc
```

你的当前工具链路径是：

```text
/mnt/c/Users/liuxx/Downloads/loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0/bin/loongarch32r-linux-gnusf-gcc
```

### 更新 ROM 后板上还是旧程序

本工具只更新 `payload_rom.v`，不会生成 `.bit`。如果烧写器 bitstream 没重新使用新的 `payload_rom.v`，板上 NAND 仍会写入旧 payload。

### VGA 黑屏

先看七段管：

- 停在 `55550000`：CPU 可能还没有执行到 loader 的第一条 diag。
- 停在 `b0070001`：loader 启动后卡在 NAND reset/read。
- 停在 `b0070002`：header 正确，但复制 payload 或 DDR 写路径有问题。
- 停在 `b0070005`：已经准备跳到 DDR，重点看 DDR 取指/entry 程序。
- 显示 `800000xx` 或你自己写的值：C 程序已经运行，问题再看 VGA/MMIO。
