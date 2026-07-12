#!/usr/bin/env python3
"""Machine-code allowlist for the instructions implemented by CPU.v."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile


class IsaCheckError(RuntimeError):
    def __init__(self, message: str, diagnostics: list[dict[str, object]] | None = None):
        super().__init__(message)
        self.diagnostics = diagnostics or []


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


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    stage: str
    address: int | None
    machine: int | None
    mnemonic: str | None
    source: str | None
    line: int | None
    reason: str

    def as_dict(self) -> dict[str, object]:
        return {
            "severity": self.severity,
            "stage": self.stage,
            "address": f"0x{self.address:08x}" if self.address is not None else None,
            "machine": f"0x{self.machine:08x}" if self.machine is not None else None,
            "mnemonic": self.mnemonic,
            "source": self.source,
            "line": self.line,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class InstructionRecord:
    address: int
    machine: int
    mnemonic: str
    operands: str
    source: str | None
    line: int | None
    supported: bool

    @property
    def little_endian_bytes(self) -> str:
        return " ".join(f"{byte:02x}" for byte in self.machine.to_bytes(4, "little"))

    def as_dict(self) -> dict[str, object]:
        return {
            "address": f"0x{self.address:08x}",
            "machine": f"0x{self.machine:08x}",
            "bytes": self.little_endian_bytes,
            "mnemonic": self.mnemonic,
            "operands": self.operands,
            "source": self.source,
            "line": self.line,
            "supported": self.supported,
        }


@dataclass(frozen=True)
class IsaScanResult:
    instructions: tuple[InstructionRecord, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def count(self) -> int:
        return len(self.instructions)

    @property
    def ok(self) -> bool:
        return not self.diagnostics

    def diagnostic_dicts(self) -> list[dict[str, object]]:
        return [item.as_dict() for item in self.diagnostics]

    def instruction_dicts(self) -> list[dict[str, object]]:
        return [item.as_dict() for item in self.instructions]


SHF_ALLOC = 0x2
SHF_EXECINSTR = 0x4
SHF_TLS = 0x400
SHT_NOBITS = 8
EM_LOONGARCH = 258
ET_EXEC = 2
EXPECTED_ENTRY = 0x1C000000
PROJECT_DIR = Path(__file__).resolve().parents[1]
PRODUCTION_ROM = PROJECT_DIR / "NAND_writer.srcs" / "sources_1" / "new" / "payload_rom.v"
PRODUCTION_META = PROJECT_DIR / "NAND_writer.srcs" / "sources_1" / "new" / "payload_meta.txt"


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
    r"^\s*([0-9a-fA-F]+):\s+"
    r"([0-9a-fA-F]{8}|[0-9a-fA-F]{2}(?:\s+[0-9a-fA-F]{2}){3})"
    r"\s+([^\s#]+)(?:\s+(.*?))?\s*$"
)
SOURCE_LINE_RE = re.compile(r"^(.+):(\d+)(?:\s+\(discriminator\s+\d+\))?\s*$")


def decode(word: int) -> str | None:
    for pattern in PATTERNS:
        if word & pattern.mask == pattern.value:
            return pattern.name
    return None


def _debug_source_name(value: str) -> str:
    value = value.strip()
    match = re.match(r"^/mnt/([A-Za-z])/(.*)$", value)
    if match and os.name == "nt":
        return f"{match.group(1).upper()}:\\{match.group(2).replace('/', chr(92))}"
    return value


def _machine_word(value: str) -> int:
    compact = value.replace(" ", "")
    if " " in value:
        return int.from_bytes(bytes.fromhex(value), "little")
    return int(compact, 16)


def parse_disassembly_details(text: str):
    source: str | None = None
    source_line: int | None = None
    for raw_line in text.splitlines():
        instruction = LINE_RE.match(raw_line)
        if instruction:
            yield (
                int(instruction.group(1), 16),
                _machine_word(instruction.group(2)),
                instruction.group(3),
                (instruction.group(4) or "").strip(),
                source,
                source_line,
                raw_line,
            )
            continue
        marker = SOURCE_LINE_RE.match(raw_line.strip())
        if marker and not re.match(r"^[0-9a-fA-F]+\s+<.*>$", marker.group(1)):
            source = _debug_source_name(marker.group(1))
            source_line = int(marker.group(2))


def parse_disassembly(text: str):
    for address, word, mnemonic, _operands, _source, _line_number, raw_line in parse_disassembly_details(text):
        yield address, word, mnemonic, raw_line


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


def validate_elf32_executable(data: bytes, expected_entry: int = EXPECTED_ENTRY) -> None:
    if len(data) < 52 or data[:4] != b"\x7fELF":
        raise IsaCheckError("ISA 检查失败：输入不是 ELF 文件")
    if data[4] != 1 or data[5] != 1:
        raise IsaCheckError("ISA 检查失败：必须是小端 ELF32 文件")
    elf_type = struct.unpack_from("<H", data, 16)[0]
    machine = struct.unpack_from("<H", data, 18)[0]
    entry = struct.unpack_from("<I", data, 24)[0]
    if elf_type != ET_EXEC:
        raise IsaCheckError(f"ISA 检查失败：ELF e_type={elf_type}，必须是可执行文件")
    if machine != EM_LOONGARCH:
        raise IsaCheckError(f"ISA 检查失败：ELF e_machine={machine}，不是 LoongArch")
    if entry != expected_entry:
        raise IsaCheckError(
            f"ISA 检查失败：ELF e_entry=0x{entry:08x}，必须为 0x{expected_entry:08x}"
        )


def _unsupported_reason(mnemonic: str) -> str:
    lower = mnemonic.lower()
    if lower in ("bstrins.w", "bstrpick.w"):
        return "RTL 仅识别该操作码，但没有实现完整执行语义"
    if "rot" in lower:
        return "当前 CPU 不支持 rotate 指令"
    if lower.startswith(("v", "xv")):
        return "当前 CPU 不支持 LSX/LASX 向量指令"
    return "当前 CPU 的 mask/value 解码表不支持该机器码"


def _diagnostic_for(instruction: InstructionRecord) -> Diagnostic:
    return Diagnostic(
        severity="error",
        stage="isa",
        address=instruction.address,
        machine=instruction.machine,
        mnemonic=instruction.mnemonic,
        source=instruction.source,
        line=instruction.line,
        reason=_unsupported_reason(instruction.mnemonic),
    )


def _raise_scan_failures(result: IsaScanResult) -> None:
    if result.ok:
        return
    failures = [
        f"  0x{item.address:08x}: 0x{item.machine:08x}  {item.mnemonic}"
        + (f"  ({item.source}:{item.line})" if item.source and item.line else "")
        for item in result.instructions if not item.supported
    ]
    detail = "\n".join(failures[:50])
    extra = f"\n  ...另有 {len(failures) - 50} 条" if len(failures) > 50 else ""
    raise IsaCheckError(
        "ISA 检查失败：程序包含当前 CPU 未完整实现的指令。\n"
        + detail + extra
        + "\n请改写源码或降低编译器 ISA 目标；bstrins.w/bstrpick.w、rotate、LSX/LASX 均不受支持。",
        result.diagnostic_dicts(),
    )


def scan_disassembly(text: str) -> IsaScanResult:
    instructions: list[InstructionRecord] = []
    diagnostics: list[Diagnostic] = []
    for address, word, mnemonic, operands, source, line_number, _raw in parse_disassembly_details(text):
        record = InstructionRecord(
            address, word, mnemonic, operands, source, line_number, decode(word) is not None,
        )
        instructions.append(record)
        if not record.supported:
            diagnostics.append(_diagnostic_for(record))
    if not instructions:
        diagnostics.append(Diagnostic(
            "error", "isa", None, None, None, None, None,
            "objdump -d 中没有找到可执行指令",
        ))
    return IsaScanResult(tuple(instructions), tuple(diagnostics))


def check_disassembly(text: str) -> int:
    result = scan_disassembly(text)
    if not result.instructions:
        raise IsaCheckError("ISA 检查失败：objdump -d 中没有找到可执行指令", result.diagnostic_dicts())
    _raise_scan_failures(result)
    return result.count


def scan_elf_bytes(data: bytes, disassembly: str = "") -> IsaScanResult:
    validate_elf32_executable(data)
    sections = parse_elf32_sections(data)
    tls_sections = [
        section.name for section in sections
        if (section.flags & SHF_TLS) or section.name.startswith((".tdata", ".tbss"))
    ]
    if tls_sections:
        raise IsaCheckError(
            "ISA 检查失败：当前裸机运行时未初始化 $tp，禁止 TLS 节: "
            + ", ".join(tls_sections)
        )
    disassembled = {
        address: (mnemonic, operands, source, line_number)
        for address, _word, mnemonic, operands, source, line_number, _raw
        in parse_disassembly_details(disassembly)
    }
    instructions: list[InstructionRecord] = []
    diagnostics: list[Diagnostic] = []
    executable_sections = 0
    for section in sections:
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
            mnemonic, operands, source, line_number = disassembled.get(
                address, ("<objdump 未输出>", "", None, None),
            )
            record = InstructionRecord(
                address, word, mnemonic, operands, source, line_number, decode(word) is not None,
            )
            instructions.append(record)
            if not record.supported:
                diagnostics.append(_diagnostic_for(record))

    if executable_sections == 0 or not instructions:
        raise IsaCheckError("ISA 检查失败：ELF 中没有非空可执行节")
    return IsaScanResult(tuple(instructions), tuple(diagnostics))


def check_elf_bytes(data: bytes, disassembly: str = "") -> int:
    result = scan_elf_bytes(data, disassembly)
    _raise_scan_failures(result)
    return result.count


def scan_elf(path: str | Path, disassembly: str = "") -> IsaScanResult:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise IsaCheckError(f"ISA 检查失败：无法读取 ELF: {exc}") from exc
    return scan_elf_bytes(data, disassembly)


def check_elf(path: str | Path, disassembly: str = "") -> int:
    result = scan_elf(path, disassembly)
    _raise_scan_failures(result)
    return result.count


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


def _paths_alias(left: str | Path, right: str | Path) -> bool:
    first = Path(left).resolve()
    second = Path(right).resolve()
    if os.path.normcase(str(first)) == os.path.normcase(str(second)):
        return True
    try:
        return first.exists() and second.exists() and os.path.samefile(first, second)
    except OSError:
        return False


def _write_result_json(path: str | Path, payload: dict[str, object]) -> None:
    destination = Path(path).resolve()
    for protected in (PRODUCTION_ROM.resolve(), PRODUCTION_META.resolve()):
        if _paths_alias(destination, protected):
            raise IsaCheckError(f"--result-json 禁止指向生产文件或其链接别名: {protected}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=destination.name + ".", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description="逐字检查 ELF 可执行节是否只使用 CPU 支持的指令")
    parser.add_argument("elf")
    parser.add_argument("--disassembly", help="可选的 objdump -d 文本，仅用于错误助记符")
    parser.add_argument("--result-json", help="原子写入结构化检查结果")
    args = parser.parse_args()
    if args.result_json:
        inputs = [args.elf] + ([args.disassembly] if args.disassembly else [])
        for input_path in inputs:
            if _paths_alias(args.result_json, input_path):
                print(f"ERROR: --result-json 不能覆盖输入文件: {Path(input_path).resolve()}", file=sys.stderr)
                return 2
    result: IsaScanResult | None = None
    try:
        disassembly = ""
        if args.disassembly:
            disassembly = Path(args.disassembly).read_text(encoding="utf-8", errors="replace")
        result = scan_elf(args.elf, disassembly)
        _raise_scan_failures(result)
    except (OSError, IsaCheckError) as exc:
        if args.result_json:
            diagnostics = exc.diagnostics if isinstance(exc, IsaCheckError) else []
            try:
                _write_result_json(args.result_json, {
                    "schema_version": 1,
                    "ok": False,
                    "message": str(exc),
                    "diagnostics": diagnostics,
                    "instructions": result.instruction_dicts() if result else [],
                })
            except (OSError, IsaCheckError) as json_error:
                print(f"ERROR: 无法写入结果 JSON: {json_error}", file=sys.stderr)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.result_json:
        try:
            _write_result_json(args.result_json, {
                "schema_version": 1,
                "ok": True,
                "message": f"ISA 检查通过: {result.count} 条指令",
                "diagnostics": [],
                "instructions": result.instruction_dicts(),
            })
        except (OSError, IsaCheckError) as exc:
            print(f"ERROR: 无法写入结果 JSON: {exc}", file=sys.stderr)
            return 2
    print(f"ISA 检查通过: {result.count} 条指令")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
