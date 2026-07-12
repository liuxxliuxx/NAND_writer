# NAND_writer 双模式编辑器、裸机 C++17 与板级 SDK

本工具把 C、裸机 C++17 或 LoongArch 汇编程序链接到目的板 DDR 启动地址，检查 ELF 中每一条可执行机器指令，生成 NAND Boot v1 镜像，并且只在全部检查成功后更新 NAND_writer 的 `payload_rom.v`。

CPU 本身不区分 C、C++ 和汇编，只执行最终机器码。因此 `g++` 可以使用，但 C++ 代码生成的全部指令仍必须通过当前 CPU 的 ISA 白名单。

## 1. 环境与启动

默认交叉工具链目录：

```text
C:\Users\liuxx\Downloads\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin
```

该目录应同时包含以下 Linux 版工具：

```text
loongarch32r-linux-gnusf-gcc
loongarch32r-linux-gnusf-g++
loongarch32r-linux-gnusf-readelf
loongarch32r-linux-gnusf-objdump
loongarch32r-linux-gnusf-objcopy
loongarch32r-linux-gnusf-size
```

Windows GUI 通过默认 WSL 发行版调用这些工具。先在 PowerShell 中确认 WSL 能看到工具链：

```powershell
wsl /mnt/c/Users/liuxx/Downloads/loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0/bin/loongarch32r-linux-gnusf-gcc --version
wsl /mnt/c/Users/liuxx/Downloads/loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0/bin/loongarch32r-linux-gnusf-g++ --version
python compiler_gui.py
```

GUI 只依赖 Python 自带的 Tkinter，不需要安装第三方编辑器组件。Windows 下调用 WSL、gcc/g++、objdump、objcopy 和 ROM 生成器时统一使用隐藏子进程，不会反复弹出控制台窗口或抢走编辑器输入焦点。

硬件启动契约固定，GUI 中只显示、不允许修改：

| 项目 | 固定值 |
|---|---:|
| 加载地址 / ELF 入口 | `0x1c000000` |
| 栈顶 | `0x1cfff000` |
| NAND 页大小 | 2048 字节 |
| 最大页数 | 64（1 页头部 + 63 页程序） |
| 最大程序文件镜像 | 129024 字节 |

## 2. GUI 布局与文件操作

主界面菜单为 `文件 / 构建 / 设置 / 帮助`。工具链目录、输出目录、程序名、优化级别、附加源文件和固定内存布局位于：

```text
设置 -> 编译与输出...
```

主界面上方约占四分之三：左侧是源码编辑器，右侧是机器码或反汇编；下方约占四分之一，用于显示完整构建日志。三个区域的分隔条都可以拖动。

工具栏提供：

- `编译 / 汇编` 模式；
- 编译模式下的 `C / C++` 选择；
- 汇编模式下的 `高级修改`；
- `编译检查` 和 `更新 ROM`；
- 当前构建状态。

左侧编辑器支持：

- C、C++17 和 LoongArch 汇编语法高亮；
- 行号、当前行和错误行高亮；
- 括号、方括号、花括号和引号自动补全；
- 选区自动包围、重复右括号跳过、成对退格；
- 四空格 Tab、Shift-Tab 反缩进；
- C/C++ 花括号缩进和汇编标签缩进；
- Undo/Redo、手动输入和未保存修改确认。

文件菜单支持新建、导入、保存、另存为和最近文件恢复。可导入：

```text
.c .h .cpp .cc .cxx .hpp .s .S .asm .txt
```

扩展名会自动选择 C、C++ 或汇编模式；`.txt` 保持当前模式。文件优先按 UTF-8/UTF-8 BOM 读取，失败后回退到 GB18030。正式构建始终使用左侧尚未保存的当前缓冲区，不会误编译磁盘上的旧内容；设置中的附加源文件则从磁盘读取。

## 3. 编译模式

编译模式支持 C11 和裸机 C++17：

| 主语言 | 编译器 | 主要选项 | 右侧结果 |
|---|---|---|---|
| C | `gcc` | `-std=c11`、freestanding | 最终 ELF 反汇编 |
| C++ | `g++` | `-std=c++17`、无异常/RTTI | 最终 ELF 反汇编 |

右侧结果只在点击 `编译检查` 或 `更新 ROM` 后刷新。源码继续变化时会显示“结果已过期”。右上角可在以下两种视图之间切换：

- `当前源码`：只显示当前左侧主文件产生的指令；
- `完整镜像`：显示启动代码、SDK、主文件和附加源文件组成的完整 ELF 反汇编。

设置中可以添加 `.c/.cpp/.cc/.cxx/.s/.S/.asm` 附加源文件。每个文件按自己的扩展名选择 gcc、g++ 或 assembler；只要存在 C++ 源，最终链接就由 g++ 驱动完成。

## 4. 裸机 C++17 的支持范围

当前 C++ 是无操作系统、无完整标准库的 freestanding 子集。

可以使用：

- 类、继承和虚函数；
- 模板、lambda、`constexpr`；
- 栈对象和普通全局对象；
- 全局构造函数；
- C SDK 的 `board.h`、`mini_libc.h` 及 C 兼容头文件。

不能使用：

- 异常、`throw/try/catch`；
- RTTI、`dynamic_cast`、`typeid`；
- 线程、`thread_local`/`__thread` 和线程安全静态初始化；
- 动态内存、`new/delete`；
- `iostream`、`string`、`vector` 和完整 STL；
- Linux 系统调用或 Linux 版 `libstdc++/libsupc++`。

C++ 固定加入：

```text
-fno-exceptions
-fno-rtti
-fno-threadsafe-statics
-fno-use-cxa-atexit
-fno-unwind-tables
-fno-asynchronous-unwind-tables
-nostdinc++
```

最终只额外链接 `libgcc`。链接脚本保留 `.preinit_array/.init_array`，`crt0.S` 清零 BSS 后调用 `__libc_init_array()`，再进入 `main()`，因此全局构造函数会执行。程序不会退出，全局析构函数不执行；`atexit()`/`__cxa_atexit()` 是空实现；意外调用纯虚函数会进入停机循环。

示例：

```text
compiler/examples/hello.cpp
compiler/examples/mixed_main.c
compiler/examples/mixed_helper.cpp
```

## 5. 汇编模式与实时机器码

汇编模式左侧显示完整、可见的 `_start + main` 源码，不会在后台额外注入隐藏 crt0。

标准模式下：

- `_start` 内容来自 `compiler/sdk/crt0.S`，可见但只读；
- 保护标记和 `main` 之外的区域也不可编辑；
- 只编辑用户 `main` 区域；
- 每次 main 长度变化后都会重新计算保护边界。

勾选 `高级修改` 后可以编辑整份启动代码。取消勾选时会立即恢复标准 `crt0.S`，同时保留当前 main 区域。导入含 `_start:` 的文件会自动进入高级修改；不含 `_start:` 的汇编会被放入标准 main 区域。

后端要求汇编程序恰好提供一个全局 `_start`。缺失或重复 `_start` 都会报错。

停止输入约 600 ms 后，GUI 会在后台执行临时 preview：先链接到 `0x1c000000`，再反汇编和执行 ISA 检查。这样分支、标签、伪指令和 PC 相对重定位都已经解析。右侧每行格式为：

```text
地址 | 32位机器码 | 小端字节 | 助记符和操作数
```

例如：

```text
0x1c000000 | 0x15039fe3 | e3 9f 03 15 | lu12i.w $r3,0x1cfff
```

preview 只使用系统临时目录和经过校验的 SDK 对象缓存，不执行 objcopy、不生成 Boot 镜像、不写正式输出目录，也绝不会更新 `payload_rom.v`。新一代预览结果到达后，较旧 generation 的结果会被丢弃；在进程创建前取消的旧请求也不会再启动 WSL。语法或 ISA 错误会清空旧机器码并标红对应源码行。

示例：

```text
compiler/examples/hello.S
compiler/examples/unsupported_instruction_test.S
```

## 6. 命令行后端

后端动作：

| 动作 | 行为 |
|---|---|
| `preview` | 临时链接、反汇编、ISA 检查；不发布任何文件 |
| `build` | 生成并发布 ELF、BIN、MAP、DIS 和 size；不打包、不更新 ROM |
| `pack` | 把已有 BIN 打成独立 Boot v1 镜像；不更新 ROM |
| `all` | 构建、ISA 检查、objcopy、Boot 打包并安全更新 ROM |

C 示例：

```powershell
python compiler\build_app.py build `
  --source compiler\examples\hello.c `
  --language c `
  --output-dir compiler\build `
  --app-name hello_c
```

C++ 示例：

```powershell
python compiler\build_app.py build `
  --source compiler\examples\hello.cpp `
  --language cpp `
  --output-dir compiler\build `
  --app-name hello_cpp
```

混合 C/C++ 示例：

```powershell
python compiler\build_app.py build `
  --source compiler\examples\mixed_main.c `
  --source compiler\examples\mixed_helper.cpp `
  --language auto `
  --app-name mixed
```

完整汇编 preview：

```powershell
python compiler\build_app.py preview `
  --source compiler\examples\hello.S `
  --language asm `
  --result-json compiler\build\preview.json
```

更新生产 ROM：

```powershell
python compiler\build_app.py all `
  --source compiler\examples\hello.cpp `
  --language cpp `
  --output-dir compiler\build `
  --app-name app
```

可重复使用 `--source` 和 `--include-dir`。语言可选 `auto|c|cpp|asm`，优化级别可选 `-O0|-O1|-O2|-Os`。旧版 `build/pack/all` 参数保持兼容。

`--result-json` 供 GUI 或脚本读取，包含：

- 是否成功及错误消息；
- 实际存在的产物路径；
- 结构化诊断：源码、行号、地址、机器码、助记符和原因；
- 每条指令的结构化记录；
- 当前主源码和完整镜像两种反汇编。

## 7. 构建安全与 ISA 检查

正式构建顺序为：

1. 在 staging 临时目录逐文件编译；
2. 静态链接 ELF，要求无未定义符号；
3. 验证 ELF32、LoongArch、入口 `0x1c000000` 和镜像跨度；
4. 对全部可执行节原始机器码执行 ISA 白名单检查；
5. objcopy 并逐字节验证 ELF 的可装载内容与 BIN 一致；
6. 生成带 CRC32 的 Boot v1 镜像；
7. 再次验证 ELF/ISA/BIN/Boot 一致性；
8. metadata 提交成功后，最后原子替换 `payload_rom.v`。

任一步失败都不会发布半成品，也不会改变原有正式 ELF/BIN/DIS、Boot 镜像或生产 ROM。

ISA 检查器直接解析 ELF32 节头，只扫描带 `SHF_EXECINSTR` 的节，不扫描 `.rodata`。objdump 只用于补充源码行和助记符；即使 objdump 漏掉某行，原始机器码仍会被检查。

错误会给出类似信息：

```text
ISA 检查失败：程序包含当前 CPU 未完整实现的指令
0x1c000120 | 0x00608000 | 00 80 60 00 | bstrpick.w ...
```

明确拒绝 `bstrins.w/bstrpick.w`、rotate、LSX/LASX、未实现访存指令和其他白名单外指令。不要绕过检查手动替换 ROM；应改写源码或调整优化级别。

## 8. NAND Boot v1 镜像

NAND 第 0 页前 32 字节是八个 32 位小端字段，其余填 `0xff`。程序从第 1 页开始，末页填 `0xff`：

| 偏移 | 字段 | 值/含义 |
|---:|---|---|
| `0x00` | magic | `0x4e424f54` (`NBOT`) |
| `0x04` | version | `1` |
| `0x08` | payload_bytes | 实际程序字节数 |
| `0x0c` | load | `0x1c000000` |
| `0x10` | entry | `0x1c000000` |
| `0x14` | crc32 | 仅覆盖实际程序字节 |
| `0x18` | flags | `0` |
| `0x1c` | reserved | `0` |

CRC 使用 reflected CRC-32：多项式 `0xedb88320`，初值和最终异或均为 `0xffffffff`。Python 的 `zlib.crc32(payload)` 结果相同。CRC 不覆盖头部和页尾 `0xff`。

## 9. MMIO 与板级 SDK

| 外设 | 基址 | 主要寄存器 |
|---|---:|---|
| PS/2 | `0x1fe00000` | `+0` 状态，`+4` FIFO 数据，`+8` 清错误 |
| VGA | `0x1fe10000` | 字符索引 `((y*80+x)<<2)`，清屏命令 `0xfff<<2` |
| Timer | `0x1fe20000` | 25 MHz 自由运行计数器 |
| UART | `0x1fe30000` | 状态/发送数据，115200 8N1 |
| 数码管 | `0x1fe50000` | `+0/+4` 八个段码，`+8` 位使能，`+0xc` Boot 状态 |
| LED | `0x1fe60000` | 低 16 位逻辑灯值 |

`board.h` 和 `mini_libc.h` 都带 `extern "C"` 保护，可以直接从 C++ 调用。

### LED 与数码管

```c
LEDWrite(0x1234);          /* bit0 对应最左侧 LED，1=亮 */
LEDClear();

SEGWriteHex(0x1234);      /* 显示 00001234 */
SEGWriteText("B0070000");
SEGWriteChar(0, 'A', 1);  /* 最左位显示 A，并点亮小数点 */
SEGClear();
```

数码管 digit0 是最左位。段码 bit0..7 依次为 A、B、C、D、E、F、G、DP。文本支持数字、A-F、H、L、P、U、`-` 和空格；小写自动转大写，不能可靠显示的字符置空。

### VGA

VGA 固定 640x480、80 列 x 30 行、每字符 8x16 像素，无需设置分辨率：

```c
VGAInit();
VGAWrite(10, 5, 'A');
VGAWriteString(0, 0, "Hello VGA");
VGAClear();
```

原点在左上角，x 为 0..79，y 为 0..29。越界写入被忽略，原位置已有字符时直接覆盖。

### PS/2

硬件 FIFO 输出经过起始位、奇校验和停止位验证的 Set-2 扫描码。SDK 跟踪左右 Shift、Caps Lock、`F0` 断码和 `E0` 扩展前缀，并转换为美式 QWERTY ASCII：

```c
char ch;
if (PS2TryReadChar(&ch)) {
    VGAWrite(0, 0, ch);
}
ch = PS2ReadChar();
if (PS2ShiftActive()) { /* ... */ }
if (PS2CapsLockActive()) { /* ... */ }
```

Caps Lock 只影响字母；Shift 与 Caps 对字母执行异或，Shift 对数字和标点选择上档字符。当前接口只接收，不同步键盘实体 Caps Lock 灯。

### UART 与定时器

```c
UARTWriteString("ready\n");
UARTWriteChar('A');
DelayMs(100);             /* 每毫秒 25000 个 timer tick */
```

原小写 API 仍作为兼容包装保留。

## 10. 重新生成 NAND_writer bitstream

`all` 成功后会更新：

```text
NAND_writer.srcs/sources_1/new/payload_rom.v
NAND_writer.srcs/sources_1/new/payload_meta.txt
```

这一步只更新烧录器内部 ROM 源文件，还需重新生成 NAND_writer bitstream。在 NAND_writer 根目录、已配置 Vivado 环境的 PowerShell 中执行：

```powershell
Set-Location C:\Users\liuxx\Desktop\small_term\NAND_writer
powershell -ExecutionPolicy Bypass -File .\scripts\build_bitstream_watchdog.ps1
```

或直接运行：

```powershell
vivado -mode batch -source .\scripts\build_bitstream.tcl
```

成功标志是 `NAND_WRITER_BITSTREAM_PASS`。检查新生成的：

```text
bitstream/NAND_writer.bit
reports/nand_writer_utilization_routed.rpt
reports/nand_writer_timing_summary_routed.rpt
reports/nand_writer_drc_routed.rpt
```

确认 DRC 无 Error、setup/hold 的 WNS/WHS 非负，并核对 bitstream 时间戳后再烧录。更换 CPU 应用只需重新执行 `all`、重新生成并烧录 NAND_writer bitstream，不需要重综合目的板 SoC。
