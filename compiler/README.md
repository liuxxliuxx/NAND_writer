# NAND_writer LoongArch32 编译器与板级 SDK

此工具把裸机 C 程序链接到当前 CPU 的 DDR 启动地址，检查每一条可执行机器指令，生成带长度和 CRC32 的 NAND 镜像，并可在所有检查通过后更新 NAND_writer 的 `payload_rom.v`。

## 1. 环境和启动

交叉工具链默认目录：

```text
C:\Users\liuxx\Downloads\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin
```

工具实际通过 WSL 调用该目录下的 `loongarch32r-linux-gnusf-gcc`、`readelf`、`objdump`、`objcopy` 和 `size`。先在 PowerShell 中确认：

```powershell
wsl /mnt/c/Users/liuxx/Downloads/loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0/bin/loongarch32r-linux-gnusf-gcc --version
python compiler_gui.py
```

GUI 中只需选择工具链、输出目录和 C 源文件。加载地址、入口、栈顶和最大页数是硬件契约，不能修改：

| 项目 | 固定值 |
|---|---:|
| 加载地址 / ELF 入口 | `0x1c000000` |
| 栈顶 | `0x1cfff000` |
| NAND 页大小 | 2048 字节 |
| 最大页数 | 64（1 页头部 + 63 页程序） |
| 最大程序大小 | 129024 字节 |

命令行示例：

```powershell
python compiler\build_app.py all --source compiler\examples\hello.c --app-name hello
```

`build` 只编译和检查；`all` 在同一次进程内依次完成 ELF 构建、原始可执行节 ISA 检查、`objcopy`、Boot v1 打包和 ROM 更新。GUI 只提供这两个安全入口。

`pack` 是命令行低级工具，只把指定 `.bin` 打包成 NAND Boot v1 文件，**不会更新** `payload_rom.v`。它适合检查镜像格式，不得代替 `all` 生成生产烧录 ROM：

```powershell
python compiler\build_app.py pack --input-bin compiler\build\app.bin --payload compiler\build\app_nand_main.bin
```

`--input-bin` 和 `--payload` 只允许用于 `pack`；`all` 强制使用本次构建目录中的 `.bin` 和镜像路径。即使在 `pack` 中，工具也会拒绝把输出路径指向生产 `payload_rom.v` 或 `payload_meta.txt`。

没有独立的 `update-rom` 操作。ROM 生成器要求同时提供本次构建的 ELF 和 `objcopy` binary，会重新执行原始机器码白名单检查，并逐字节证明 ELF、binary 和 Boot payload 一致。任一步失败都不会替换原来的 `payload_rom.v`。

## 2. NAND Boot v1 镜像

第 0 页前 32 字节是八个 32 位小端字段，其余字节填 `0xff`；程序从第 1 页开始，末页填 `0xff`：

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

CRC 为 reflected CRC-32：多项式 `0xedb88320`，初值和最终异或均为 `0xffffffff`。Python 的 `zlib.crc32(payload)` 产生相同结果。CRC 不包含头部和页尾的 `0xff`。

## 3. MMIO 映射

| 外设 | 基址 | 主要寄存器 |
|---|---:|---|
| PS/2 | `0x1fe00000` | `+0` 状态，`+4` FIFO 数据，`+8` 清错误 |
| VGA | `0x1fe10000` | 字符索引 `((y*80+x)<<2)`，清屏命令为 `0xfff<<2` |
| Timer | `0x1fe20000` | 25 MHz 自由运行计数器 |
| UART | `0x1fe30000` | 状态/发送数据，115200 8N1 |
| 数码管 | `0x1fe50000` | `+0/+4` 八个段码，`+8` 位使能，`+0xc` Boot 状态 |
| LED | `0x1fe60000` | 低 16 位逻辑灯值 |

LED 和数码管 API 使用逻辑极性：`1` 表示点亮。`LEDWrite()` 的 bit0 对应最左侧 LED。数码管 digit0 也是最左位；段码 bit0..7 依次为 A、B、C、D、E、F、G、DP。

## 4. LED 和数码管

```c
LEDWrite(0x1234);       /* 按二进制点亮 16 个 LED */
LEDClear();

SEGWriteHex(0x1234);    /* 显示 00001234 */
SEGWriteText("B0070000");
SEGWriteChar(0, 'A', 1); /* 最左位显示 A，并点亮小数点 */
SEGClear();
```

文本支持数字、A-F、H、L、P、U、`-` 和空格；小写自动转大写，其他字符显示为空。`SEGWriteText` 总是重写全部八位，不足八位时右侧补空格，超过八位时截断。

## 5. VGA

VGA 固定为 640x480、80 列 x 30 行、每字符 8x16 像素，无需也不能在软件中改变分辨率。

```c
VGAInit();                         /* 当前等同于清屏 */
VGAWrite(10, 5, 'A');              /* 覆盖该坐标原字符 */
VGAWriteString(0, 0, "Hello VGA");
VGAClear();
```

坐标原点在左上角，x 范围 0..79，y 范围 0..29。越界写入会被忽略。兼容接口 `vga_putc_xy`、`vga_puts_xy`、`vga_getc_xy`、`vga_clear` 仍可使用。

## 6. PS/2 键盘

硬件 FIFO 输出经过起始位、奇校验和停止位检查的原始 Set-2 扫描码。SDK 处理 `F0` 断码、`E0` 扩展前缀、左右 Shift 和 Caps Lock，并产生美式 QWERTY ASCII：

```c
char ch;
if (PS2TryReadChar(&ch)) {
    VGAWrite(0, 0, ch);
}
ch = PS2ReadChar();             /* 阻塞等待 */
if (PS2ShiftActive()) { /* ... */ }
if (PS2CapsLockActive()) { /* ... */ }
```

Caps Lock 只改变字母；Shift 与 Caps 对字母执行异或，Shift 对数字和标点选择上档字符。Enter 返回 `\r`，Backspace 返回 `\b`，Tab 返回 `\t`。当前 PS/2 为只接收接口，不控制键盘实体 Caps Lock 灯。不可转换的扩展键不会进入字符队列。

## 7. UART、定时器和兼容接口

```c
UARTWriteString("ready\n");
UARTWriteChar('A');
DelayMs(100);        /* 每毫秒 25000 个 25 MHz timer tick */
```

原接口 `led_write`、`diag_write`、`uart_putc`、`uart_puts`、`timer_read`、`delay_cycles`、`delay_ms`、`ps2_getchar` 和 `ps2_getchar_nonblock` 保留。`diag_write(value)` 现在等价于 `SEGWriteHex(value)`。

## 8. ISA 检查

后端直接解析 ELF32 节头，只遍历带 `SHF_EXECINSTR` 标志的节；每个节的地址和长度必须按 4 字节对齐，然后对原始字节逐个小端 32 位机器码解码。字符串、`.rodata` 和其他非可执行节不会被扫描。`objdump -d` 只用于在错误中补充助记符，即使 objdump 省略某一行，该机器码仍会被检查。

发现不支持指令时，构建立即失败并打印地址、32 位原始机器码和 objdump 助记符，例如：

```text
ISA 检查失败：程序包含当前 CPU 未完整实现的指令。
  0x1c000120: 0x01800000  bstrins.w
```

明确禁止 `bstrins.w/bstrpick.w`、rotate、LSX/LASX、CPU 未实现的访存指令以及其他白名单外指令。不要绕过检查直接更新 ROM；应改写产生该指令的 C 代码或调整编译选项。

## 9. 重新生成 NAND_writer bitstream

一键构建成功后，内部 ROM 生成器会完整复核 Boot v1 头、长度、固定地址、flags/reserved、头页/尾页 `0xff` 填充和 CRC，再先提交 metadata，最后原子替换：

```text
NAND_writer.srcs/sources_1/new/payload_rom.v
NAND_writer.srcs/sources_1/new/payload_meta.txt
```

在 `NAND_writer` 根目录打开已配置好 Vivado 命令行环境的 PowerShell。完整综合、布局布线、DRC、时序报告和 bitstream 使用仓库现有 watchdog 脚本：

```powershell
Set-Location C:\Users\liuxx\Desktop\small_term\NAND_writer
powershell -ExecutionPolicy Bypass -File .\scripts\build_bitstream_watchdog.ps1
```

也可在不需要 watchdog 时直接调用同一份 Tcl：

```powershell
vivado -mode batch -source .\scripts\build_bitstream.tcl
```

脚本成功时输出 `NAND_WRITER_BITSTREAM_PASS`，并更新以下真实产物：

```text
bitstream/NAND_writer.bit
reports/nand_writer_utilization_routed.rpt
reports/nand_writer_timing_summary_routed.rpt
reports/nand_writer_drc_routed.rpt
```

烧录前检查 `NAND_writer.bit` 时间戳属于本次构建、DRC 报告没有 Error，并在 timing summary 中确认 setup/hold 的 WNS/WHS 均非负。只做综合检查可运行：

```powershell
vivado -mode batch -source .\scripts\synth_check.tcl
```

随后用新的 `bitstream/NAND_writer.bit` 把镜像写入 NAND。更换 CPU 应用只需重新执行 `all` 并重建 NAND_writer 烧录 bitstream，不需要重综合目的板 SoC bitstream。
