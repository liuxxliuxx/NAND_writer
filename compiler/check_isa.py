#!/usr/bin/env python3
"""Machine-code allowlist for the instructions implemented by CPU.v."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import struct
import sys


class IsaCheckError(RuntimeError):
    pass


@dataclass(frozen=True)
class Pattern:
    name: str
    mask: int
    value: int


@dataclass(frozen=True)
class ElfSection:
    name: str
    section_type: int
    flags: int
    address: int
    size: int
    data: bytes


SHF_ALLOC = 0x2
SHF_EXECINSTR = 0x4
SHT_NOBITS = 8
EM_LOONGARCH = 258


def _p17(name: str, opcode: int) -> Pattern:
    return Pattern(name, 0xFFFF8000, opcode << 15)


def _p10(name: str, opcode: int) -> Pattern:
    return Pattern(name, 0xFFC00000, opcode << 22)


def _p22(name: str, opcode: int) -> Pattern:
    return Pattern(name, 0xFFFFFC00, opcode << 10)


def _p8(name: str, opcode: int) -> Pattern:
    return Pattern(name, 0xFF000000, opcode << 24)


def _p7(name: str, opcode: int) -> Pattern:
    return Pattern(name, 0xFE000000, opcode << 25)


def _p6(name: str, opcode: int) -> Pattern:
    return Pattern(name, 0xFC000000, opcode << 26)


# Keep this list aligned with the instructions contributing to inst_valid in
# CPU.v/Control_Unit. bstrins.w and bstrpick.w are deliberately absent because
# the RTL recognizes their opcode but does not implement their execution.
PATTERNS = [
    Pattern("nop", 0xFFFFFFFF, 0x03400000),
    Pattern("ertn", 0xFFFFFFFF, 0x06483800),
    *[_p17(name, opcode) for name, opcode in [
        ("add.w", 0x00020), ("sub.w", 0x00022), ("slt", 0x00024), ("sltu", 0x00025),
        ("nor", 0x00028), ("and", 0x00029), ("or", 0x0002A), ("xor", 0x0002B),
        ("andn", 0x0002C), ("orn", 0x0002D), ("sll.w", 0x0002E), ("srl.w", 0x0002F),
        ("sra.w", 0x00030), ("mul.w", 0x00038), ("mulh.w", 0x00039), ("mulh.wu", 0x0003A),
        ("div.w", 0x00040), ("mod.w", 0x00041), ("div.wu", 0x00042), ("mod.wu", 0x00043),
        ("break", 0x00054),
        ("syscall", 0x00056), ("cpucfg", 0x0000B),
        ("dbar", 0x070E4), ("ibar", 0x070E5), ("idle", 0x00C91),
        ("slli.w", 0x00081), ("srli.w", 0x00089), ("srai.w", 0x00091),
        ("ext.w.h", 0x00002), ("ext.w.b", 0x00003), ("clz.w", 0x00004), ("ctz.w", 0x00005),
        ("clo.w", 0x00006), ("cto.w", 0x00007), ("maskeqz", 0x00070), ("masknez", 0x00071),
    ]],
    Pattern("alsl.w", 0xFFFE0000, 0x00040000),
    Pattern("csr", 0xFF000000, 0x04000000),
    _p8("ll.w", 0x20), _p8("sc.w", 0x21),
    _p22("rdtimel.w", 0x18), _p22("rdtimeh.w", 0x19),
    _p22("fmov.s", 0x004525), _p22("movgr2fr.w", 0x004529),
    _p22("movfr2gr.s", 0x00452D),
    *[_p17(name, opcode) for name, opcode in [
        ("fadd.s", 0x00201), ("fsub.s", 0x00205), ("fmul.s", 0x00209),
    ]],
    *[_p10(name, opcode) for name, opcode in [
        ("slti", 0x008), ("sltui", 0x009), ("addi.w", 0x00A), ("andi", 0x00D),
        ("ori", 0x00E), ("xori", 0x00F), ("ld.b", 0x0A0), ("ld.h", 0x0A1),
        ("ld.w", 0x0A2), ("st.b", 0x0A4), ("st.h", 0x0A5), ("st.w", 0x0A6),
        ("ld.bu", 0x0A8), ("ld.hu", 0x0A9),
        ("fld.s", 0x0AC), ("fst.s", 0x0AD), ("cacop", 0x018),
    ]],
    *[_p7(name, opcode) for name, opcode in [
        ("lu12i.w", 0x0A), ("pcaddi", 0x0C), ("pcalau12i", 0x0D), ("pcaddu12i", 0x0E),
    ]],
    *[_p6(name, opcode) for name, opcode in [
        ("beqz", 0x10), ("bnez", 0x11), ("jirl", 0x13), ("b", 0x14), ("bl", 0x15),
        ("beq", 0x16), ("bne", 0x17), ("blt", 0x18), ("bge", 0x19), ("bltu", 0x1A), ("bgeu", 0x1B),
    ]],
]

LINE_RE = re.compile(
    r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+([^\s#]+)(?:\s+.*)?$"
)


def decode(word: int) -> str | None:
    for pattern in PATTERNS:
        if word & pattern.mask == pattern.value:
            return pattern.name
    return None


def parse_disassembly(text: str):
    for line in text.splitlines():
        match = LINE_RE.match(line)
        if match:
            yield int(match.group(1), 16), int(match.group(2), 16), match.group(3), line


def _elf_section_header(data: bytes, shoff: int, shentsize: int, index: int) -> tuple[int, ...]:
    offset = shoff + shentsize * index
    if offset < 0 or offset + 40 > len(data):
        raise IsaCheckError(f"ELF 节头 {index} 超出文件范围")
    return struct.unpack_from("<10I", data, offset)


def parse_elf32_sections(data: bytes) -> list[ElfSection]:
    if len(data) < 52 or data[:4] != b"\x7fELF":
        raise IsaCheckError("ISA 检查失败：输入不是 ELF 文件")
    if data[4] != 1:
        raise IsaCheckError("ISA 检查失败：输入不是 ELF32 文件")
    if data[5] != 1:
        raise IsaCheckError("ISA 检查失败：只支持小端 ELF")
    if data[6] != 1:
        raise IsaCheckError("ISA 检查失败：ELF ident 版本无效")
    machine = struct.unpack_from("<H", data, 18)[0]
    if machine != EM_LOONGARCH:
        raise IsaCheckError(f"ISA 检查失败：ELF e_machine={machine}，不是 LoongArch")

    shoff = struct.unpack_from("<I", data, 32)[0]
    shentsize = struct.unpack_from("<H", data, 46)[0]
    shnum = struct.unpack_from("<H", data, 48)[0]
    shstrndx = struct.unpack_from("<H", data, 50)[0]
    if shoff == 0 or shentsize < 40:
        raise IsaCheckError("ISA 检查失败：ELF 没有有效节头表")

    section_zero = _elf_section_header(data, shoff, shentsize, 0)
    if shnum == 0:
        shnum = section_zero[5]
    if shstrndx == 0xFFFF:
        shstrndx = section_zero[6]
    if shnum == 0 or shnum > (len(data) - shoff) // shentsize:
        raise IsaCheckError(f"ISA 检查失败：ELF 节数量 {shnum} 无效")
    if shstrndx >= shnum:
        raise IsaCheckError("ISA 检查失败：ELF 节名字符串表索引无效")

    headers = [_elf_section_header(data, shoff, shentsize, index) for index in range(shnum)]
    string_header = headers[shstrndx]
    string_offset, string_size = string_header[4], string_header[5]
    if string_offset + string_size > len(data):
        raise IsaCheckError("ISA 检查失败：ELF 节名字符串表超出文件范围")
    strings = data[string_offset:string_offset + string_size]

    sections: list[ElfSection] = []
    for index, header in enumerate(headers):
        name_offset, section_type, flags, address = header[:4]
        file_offset, size = header[4], header[5]
        if name_offset >= len(strings):
            raise IsaCheckError(f"ISA 检查失败：ELF 节 {index} 名称偏移无效")
        name_end = strings.find(b"\x00", name_offset)
        if name_end < 0:
            raise IsaCheckError(f"ISA 检查失败：ELF 节 {index} 名称没有终止符")
        name = strings[name_offset:name_end].decode("ascii", errors="replace")
        if section_type == SHT_NOBITS:
            section_data = b""
        else:
            if file_offset + size > len(data):
                raise IsaCheckError(f"ISA 检查失败：ELF 节 {name or index} 超出文件范围")
            section_data = data[file_offset:file_offset + size]
        sections.append(ElfSection(name, section_type, flags, address, size, section_data))
    return sections


def _raise_failures(failures: list[str]) -> None:
    if not failures:
        return
    detail = "\n".join(failures[:50])
    extra = f"\n  ...另有 {len(failures) - 50} 条" if len(failures) > 50 else ""
    raise IsaCheckError(
        "ISA 检查失败：程序包含当前 CPU 未完整实现的指令。\n"
        + detail + extra
        + "\n请改写源码或降低编译器 ISA 目标；bstrins.w/bstrpick.w、rotate、LSX/LASX 均不受支持。"
    )


def check_disassembly(text: str) -> int:
    failures: list[str] = []
    count = 0
    for address, word, mnemonic, _line in parse_disassembly(text):
        count += 1
        expected = decode(word)
        if expected is None:
            failures.append(f"  0x{address:08x}: 0x{word:08x}  {mnemonic}")
    if count == 0:
        raise IsaCheckError("ISA 检查失败：objdump -d 中没有找到可执行指令")
    _raise_failures(failures)
    return count


def check_elf_bytes(data: bytes, disassembly: str = "") -> int:
    mnemonic_by_address = {
        address: mnemonic for address, _word, mnemonic, _line in parse_disassembly(disassembly)
    }
    failures: list[str] = []
    count = 0
    executable_sections = 0
    for section in parse_elf32_sections(data):
        if not (section.flags & SHF_EXECINSTR) or section.size == 0:
            continue
        executable_sections += 1
        if section.section_type == SHT_NOBITS:
            raise IsaCheckError(f"ISA 检查失败：可执行节 {section.name} 不能是 NOBITS")
        if section.address & 3:
            raise IsaCheckError(
                f"ISA 检查失败：可执行节 {section.name} 地址 0x{section.address:08x} 未按 4 字节对齐"
            )
        if section.size & 3:
            raise IsaCheckError(
                f"ISA 检查失败：可执行节 {section.name} 长度 {section.size} 不是 4 的倍数"
            )
        for offset in range(0, section.size, 4):
            address = section.address + offset
            word = struct.unpack_from("<I", section.data, offset)[0]
            count += 1
            if decode(word) is None:
                mnemonic = mnemonic_by_address.get(address, "<objdump 未输出>")
                failures.append(f"  0x{address:08x}: 0x{word:08x}  {mnemonic}")

    if executable_sections == 0 or count == 0:
        raise IsaCheckError("ISA 检查失败：ELF 中没有非空可执行节")
    _raise_failures(failures)
    return count


def check_elf(path: str | Path, disassembly: str = "") -> int:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise IsaCheckError(f"ISA 检查失败：无法读取 ELF: {exc}") from exc
    return check_elf_bytes(data, disassembly)


def verify_elf_binary(elf_path: str | Path, binary: bytes, load_address: int) -> None:
    try:
        sections = parse_elf32_sections(Path(elf_path).read_bytes())
    except OSError as exc:
        raise IsaCheckError(f"无法读取 ELF: {exc}") from exc

    allocated = [
        section for section in sections
        if (section.flags & SHF_ALLOC) and section.section_type != SHT_NOBITS and section.size
    ]
    if not allocated:
        raise IsaCheckError("ELF 没有可装载的文件数据节")
    image_end = 0
    for section in allocated:
        if section.address < load_address:
            raise IsaCheckError(
                f"ELF 节 {section.name} 地址 0x{section.address:08x} 低于加载地址 0x{load_address:08x}"
            )
        image_end = max(image_end, section.address - load_address + section.size)
    expected = bytearray(image_end)
    written = bytearray(image_end)
    for section in allocated:
        offset = section.address - load_address
        for index, value in enumerate(section.data):
            target = offset + index
            if written[target] and expected[target] != value:
                raise IsaCheckError(f"ELF 可装载节 {section.name} 与其他节重叠且内容冲突")
            expected[target] = value
            written[target] = 1
    if binary != bytes(expected):
        raise IsaCheckError("objcopy 二进制与 ELF 可装载节内容不一致")


def main() -> int:
    parser = argparse.ArgumentParser(description="逐字检查 ELF 可执行节是否只使用 CPU 支持的指令")
    parser.add_argument("elf")
    parser.add_argument("--disassembly", help="可选的 objdump -d 文本，仅用于错误助记符")
    args = parser.parse_args()
    try:
        disassembly = ""
        if args.disassembly:
            disassembly = Path(args.disassembly).read_text(encoding="utf-8", errors="replace")
        count = check_elf(args.elf, disassembly)
    except (OSError, IsaCheckError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"ISA 检查通过: {count} 条指令")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
