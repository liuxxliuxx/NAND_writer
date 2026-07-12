#!/usr/bin/env python3
"""Build bare-metal C, C++17, or assembly applications for NAND Boot v1."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
from typing import Iterable, Sequence

from boot_image import (
    BOOT_MAGIC, BOOT_VERSION, ENTRY_ADDRESS, LOAD_ADDRESS, MAX_PAGES,
    MAX_PAYLOAD_BYTES, BootImageError, build_boot_image,
)
from check_isa import (
    SHF_ALLOC, SHF_TLS, SHT_NOBITS, IsaCheckError, IsaScanResult, InstructionRecord,
    parse_elf32_sections, scan_elf, verify_elf_binary,
)


PROJECT_DIR = Path(__file__).resolve().parents[1]
COMPILER_DIR = Path(__file__).resolve().parent
SDK_DIR = COMPILER_DIR / "sdk"
DEFAULT_BUILD_DIR = COMPILER_DIR / "build"
DEFAULT_TOOLCHAIN_DIR = (
    r"C:\Users\liuxx\Downloads"
    r"\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin"
)
TOOL_PREFIX = "loongarch32r-linux-gnusf"
PRODUCTION_ROM = PROJECT_DIR / "NAND_writer.srcs" / "sources_1" / "new" / "payload_rom.v"
PRODUCTION_META = PROJECT_DIR / "NAND_writer.srcs" / "sources_1" / "new" / "payload_meta.txt"

STACK_TOP = 0x1CFFF000
SDK_CACHE_ROOT = Path(tempfile.gettempdir()) / "nand_writer_sdk_cache_v1"
LANGUAGES = ("auto", "c", "cpp", "asm")
OPT_LEVELS = ("-O0", "-O1", "-O2", "-Os")
C_SUFFIXES = {".c"}
CXX_SUFFIXES = {".cc", ".cpp", ".cxx"}
ASM_SUFFIXES = {".s", ".asm"}
START_LABEL_RE = re.compile(r"^\s*_start\s*:", re.MULTILINE)
GLOBAL_START_RE = re.compile(r"^\s*\.glob(?:l|al)\s+([^#;\r\n]+)", re.MULTILINE)

COMMON_COMPILE_FLAGS = (
    "-ffreestanding", "-fno-builtin", "-fno-pic", "-mabi=ilp32s",
    "-Wall", "-Wextra", "-Wno-unused-parameter",
    "-ffunction-sections", "-fdata-sections", "-fno-common",
    "-falign-functions=4", "-falign-labels=4", "-falign-loops=4",
    "-falign-jumps=4", "-g",
)
CXX_FLAGS = (
    "-std=c++17", "-nostdinc++", "-fno-exceptions", "-fno-rtti",
    "-fno-threadsafe-statics", "-fno-use-cxa-atexit",
    "-fno-unwind-tables", "-fno-asynchronous-unwind-tables",
)


class BuildError(RuntimeError):
    def __init__(
        self,
        message: str,
        diagnostics: list[dict[str, object]] | None = None,
        instructions: list[dict[str, object]] | None = None,
        disassembly: str = "",
        primary_source: str | None = None,
    ):
        super().__init__(message)
        self.diagnostics = diagnostics or []
        self.instructions = instructions or []
        self.disassembly = disassembly
        self.primary_source = primary_source


@dataclass
class SourceUnit:
    path: Path
    language: str
    is_sdk: bool = False


class BuildProducts(dict[str, Path]):
    """Path mapping compatible with the original backend plus GUI metadata."""

    def __init__(
        self,
        paths: dict[str, Path],
        scan: IsaScanResult | None = None,
        disassembly: str = "",
        primary_source: Path | None = None,
        diagnostics: list[dict[str, object]] | None = None,
        language: str = "auto",
    ):
        super().__init__(paths)
        self.scan = scan
        self.disassembly_text = disassembly
        self.primary_source = primary_source
        self.diagnostics = diagnostics or []
        self.language = language

    def instruction_dicts(self) -> list[dict[str, object]]:
        return self.scan.instruction_dicts() if self.scan else []

    def current_source_disassembly(self) -> str:
        if not self.scan or self.primary_source is None:
            return ""
        selected = [
            item for item in self.scan.instructions
            if item.source and _same_source(item.source, self.primary_source)
        ]
        return "\n".join(_format_instruction(item) for item in selected)


def _configure_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def _write_console(text: str, stream=None) -> None:
    target = stream or sys.stdout
    try:
        target.write(text)
    except UnicodeEncodeError:
        encoding = getattr(target, "encoding", None) or "utf-8"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        try:
            target.write(safe)
        except (BrokenPipeError, OSError):
            return
    except (BrokenPipeError, OSError):
        return
    try:
        target.flush()
    except (AttributeError, OSError):
        pass


def windows_to_wsl_path(value: str | Path) -> str:
    text = str(value).strip().strip('"').replace("\\", "/")
    if not text:
        raise BuildError("路径不能为空")
    if text.startswith("/"):
        return text
    if len(text) >= 2 and text[1] == ":":
        return f"/mnt/{text[0].lower()}/{text[2:].lstrip('/')}"
    return windows_to_wsl_path(Path(text).resolve())


def normalize_windows_path(value: str | Path) -> Path:
    text = str(value).strip().strip('"')
    if os.name == "nt" and text.startswith("/mnt/") and len(text) > 7:
        return Path(f"{text[5].upper()}:\\{text[7:].replace('/', chr(92))}")
    return Path(text)


def find_toolchain_bin_dir(toolchain_dir: str | Path) -> Path | str:
    text = str(toolchain_dir).strip().strip('"')
    if not text:
        raise BuildError("交叉编译工具链目录不能为空")
    if text.startswith("/"):
        root = text.rstrip("/")
        return root if root.endswith("/bin") else root + "/bin"
    root = normalize_windows_path(text)
    gcc = f"{TOOL_PREFIX}-gcc"
    if (root / gcc).exists() or (root / (gcc + ".exe")).exists():
        return root
    if (root / "bin" / gcc).exists() or (root / "bin" / (gcc + ".exe")).exists():
        return root / "bin"
    return root if root.name.lower() == "bin" else root / "bin"


def tool_path(toolchain_dir: str | Path, suffix: str) -> str:
    return f"{windows_to_wsl_path(find_toolchain_bin_dir(toolchain_dir))}/{TOOL_PREFIX}-{suffix}"


TOOL_DIAGNOSTIC_RE = re.compile(
    r"^(.+?):(\d+)(?::(\d+))?:\s+(fatal error|error|warning|note):\s+(.*)$"
)


def _diagnostics_from_output(output: str, stage: str) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for line in output.splitlines():
        match = TOOL_DIAGNOSTIC_RE.match(line.strip())
        if not match:
            continue
        raw_severity = match.group(4)
        severity = "error" if "error" in raw_severity else ("info" if raw_severity == "note" else raw_severity)
        result.append({
            "severity": severity,
            "stage": stage,
            "address": None,
            "machine": None,
            "mnemonic": None,
            "source": str(normalize_windows_path(match.group(1))),
            "line": int(match.group(2)),
            "reason": match.group(5).strip(),
        })
    return result


def _hidden_subprocess_options() -> dict[str, object]:
    if os.name != "nt":
        return {}
    options: dict[str, object] = {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
    }
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
        startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        options["startupinfo"] = startupinfo
    except AttributeError:
        pass
    return options


def run_command(cmd: Sequence[str], label: str, echo: bool = True) -> str:
    _write_console(f"\n[{label}] {' '.join(cmd)}\n")
    try:
        completed = subprocess.run(
            list(cmd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            **_hidden_subprocess_options(),
        )
    except OSError as exc:
        raise BuildError(f"无法启动 {label}: {exc}") from exc
    output = (completed.stdout or "").replace("\x00", "")
    if output and echo:
        _write_console(output if output.endswith("\n") else output + "\n")
    if completed.returncode:
        diagnostics = _diagnostics_from_output(output, label)
        if not diagnostics:
            diagnostics = [{
                "severity": "error", "stage": label, "address": None,
                "machine": None, "mnemonic": None, "source": None, "line": None,
                "reason": output.strip() or f"退出码 {completed.returncode}",
            }]
        raise BuildError(f"{label} 失败，退出码 {completed.returncode}", diagnostics)
    return output


def run_tool(
    toolchain_dir: str | Path, suffix: str, args: Sequence[str],
    label: str, echo: bool = True,
) -> str:
    executable = tool_path(toolchain_dir, suffix)
    command = ["wsl", executable, *args] if os.name == "nt" else [executable, *args]
    return run_command(command, label, echo)


def ensure_sources(sources: Iterable[str | Path]) -> list[Path]:
    result = [Path(item).resolve() for item in sources]
    if not result:
        raise BuildError("没有选择源文件")
    missing = [str(path) for path in result if not path.is_file()]
    if missing:
        raise BuildError("源文件不存在: " + ", ".join(missing))
    return result


def _source_language(path: Path, requested: str, primary: bool) -> str:
    if requested not in LANGUAGES:
        raise BuildError("语言必须是 auto/c/cpp/asm")
    if primary and requested != "auto":
        return requested
    suffix = path.suffix
    lower = suffix.lower()
    if lower in C_SUFFIXES:
        return "c"
    if lower in CXX_SUFFIXES:
        return "cpp"
    if lower in ASM_SUFFIXES or suffix == ".S":
        return "asm"
    raise BuildError(
        f"无法从扩展名判断源文件语言: {path}；请使用 --language c/cpp/asm"
        if primary else f"附加源文件扩展名不受支持: {path}"
    )


def classify_sources(sources: Iterable[str | Path], language: str = "auto") -> list[SourceUnit]:
    selected = ensure_sources(sources)
    return [
        SourceUnit(path, _source_language(path, language, index == 0))
        for index, path in enumerate(selected)
    ]


def validate_start_definition(units: Sequence[SourceUnit], assembly_mode: bool) -> None:
    definitions: list[tuple[Path, int]] = []
    global_sources: set[Path] = set()
    for unit in units:
        if unit.language != "asm":
            continue
        text = unit.path.read_text(encoding="utf-8", errors="replace")
        for declaration in GLOBAL_START_RE.finditer(text):
            names = re.split(r"[\s,]+", declaration.group(1).strip())
            if "_start" in names:
                global_sources.add(unit.path)
        for match in START_LABEL_RE.finditer(text):
            definitions.append((unit.path, text.count("\n", 0, match.start()) + 1))
    if assembly_mode and len(definitions) == 1 and definitions[0][0] in global_sources:
        return
    if not assembly_mode and not definitions:
        return
    diagnostics = [{
        "severity": "error",
        "stage": "source",
        "address": None,
        "machine": None,
        "mnemonic": None,
        "source": str(path),
        "line": line,
        "reason": (
            "汇编模式必须恰好定义一个全局入口 _start"
            if assembly_mode else "编译模式的 _start 由 SDK crt0.S 提供，附加汇编不得重复定义"
        ),
    } for path, line in definitions]
    if not diagnostics:
        diagnostics.append({
            "severity": "error", "stage": "source", "address": None,
            "machine": None, "mnemonic": None, "source": str(units[0].path),
            "line": None, "reason": "汇编模式源码缺少 _start: 入口定义",
        })
    if assembly_mode:
        if not definitions:
            message = "汇编模式源码缺少 _start: 入口定义"
        elif len(definitions) != 1:
            message = f"汇编模式发现 {len(definitions)} 个 _start: 定义，必须恰好为 1 个"
        else:
            message = "汇编模式的 _start 必须使用 .globl _start 或 .global _start 导出"
            diagnostics[0]["reason"] = message
    else:
        message = "编译模式检测到用户定义的 _start:，会与 SDK crt0.S 冲突"
    raise BuildError(message, diagnostics, primary_source=str(units[0].path))


def _validated_include_dirs(
    units: Sequence[SourceUnit], include_dirs: Iterable[str | Path],
) -> list[Path]:
    candidates = [SDK_DIR, *[unit.path.parent for unit in units], *[Path(item) for item in include_dirs]]
    result: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        key = os.path.normcase(str(resolved))
        if key in seen:
            continue
        if not resolved.is_dir():
            raise BuildError(f"头文件目录不存在: {resolved}")
        seen.add(key)
        result.append(resolved)
    return result


def app_paths(output_dir: str | Path, app_name: str) -> dict[str, Path]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", app_name):
        raise BuildError("程序名只能包含字母、数字、点、下划线和短横线")
    out = Path(output_dir).resolve()
    return {
        "out": out,
        "elf": out / f"{app_name}.elf",
        "bin": out / f"{app_name}.bin",
        "map": out / f"{app_name}.map",
        "dis": out / f"{app_name}.dis",
        "size": out / f"{app_name}.size.txt",
        "payload": out / f"{app_name}_nand_main.bin",
        "payload_info": out / f"{app_name}_nand_main.txt",
    }


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _paths_alias(left: str | Path, right: str | Path) -> bool:
    first = Path(left).resolve()
    second = Path(right).resolve()
    if os.path.normcase(str(first)) == os.path.normcase(str(second)):
        return True
    try:
        return first.exists() and second.exists() and os.path.samefile(first, second)
    except OSError:
        return False


def _protected_write_target(path: str | Path, label: str) -> Path:
    candidate = Path(path).resolve()
    for protected in (PRODUCTION_ROM.resolve(), PRODUCTION_META.resolve()):
        if _paths_alias(candidate, protected):
            raise BuildError(f"{label} 禁止指向生产文件或其链接别名: {protected}")
    return candidate


def _validate_result_target(args, paths: dict[str, Path]) -> Path | None:
    if not args.result_json:
        return None
    destination = _protected_write_target(args.result_json, "--result-json")
    conflicts: list[tuple[str, str | Path]] = [
        ("源文件", source) for source in args.source
    ]
    if args.action == "pack":
        conflicts.append(("输入二进制", args.input_bin or paths["bin"]))
    elif args.input_bin:
        conflicts.append(("输入二进制", args.input_bin))
    if args.action in ("build", "all"):
        conflicts.extend(("构建产物", path) for key, path in paths.items() if key != "out")
    elif args.action == "pack":
        conflicts.extend([
            ("Boot 镜像", args.payload or paths["payload"]),
            ("Boot 信息文件", paths["payload_info"]),
        ])
    for label, conflict in conflicts:
        if _paths_alias(destination, conflict):
            raise BuildError(f"--result-json 不能覆盖{label}: {Path(conflict).resolve()}")
    return destination


def _atomic_json(path: str | Path, payload: dict[str, object]) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write(_protected_write_target(path, "--result-json"), encoded)


def validate_elf_header(header: str) -> None:
    elf_class = re.search(r"^\s*Class:\s*(\S+)", header, re.MULTILINE)
    machine = re.search(r"^\s*Machine:\s*(.+)$", header, re.MULTILINE)
    entry = re.search(r"^\s*Entry point address:\s*(0x[0-9a-fA-F]+)", header, re.MULTILINE)
    if not elf_class or elf_class.group(1) != "ELF32":
        raise BuildError("输出不是 ELF32 文件")
    if not machine or "loongarch" not in machine.group(1).lower():
        actual = machine.group(1).strip() if machine else "未知"
        raise BuildError(f"ELF 目标架构不是 LoongArch: {actual}")
    if not entry or int(entry.group(1), 16) != ENTRY_ADDRESS:
        actual = entry.group(1) if entry else "未知"
        raise BuildError(f"ELF 入口为 {actual}，必须是 0x{ENTRY_ADDRESS:08x}")


def validate_elf_file_header(elf_path: str | Path) -> None:
    try:
        data = Path(elf_path).read_bytes()
    except OSError as exc:
        raise BuildError(f"无法读取 ELF: {exc}") from exc
    if len(data) < 52 or data[:4] != b"\x7fELF":
        raise BuildError("输出不是 ELF 文件")
    if data[4] != 1 or data[5] != 1:
        raise BuildError("输出必须是小端 ELF32 文件")
    machine = int.from_bytes(data[18:20], "little")
    if machine != 258:
        raise BuildError(f"ELF e_machine={machine}，不是 LoongArch")
    entry = int.from_bytes(data[24:28], "little")
    if entry != ENTRY_ADDRESS:
        raise BuildError(f"ELF 入口为 0x{entry:08x}，必须是 0x{ENTRY_ADDRESS:08x}")


def validate_global_start_symbol(elf_path: str | Path) -> None:
    try:
        data = Path(elf_path).read_bytes()
    except OSError as exc:
        raise BuildError(f"无法读取 ELF 符号表: {exc}") from exc
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4:6] != b"\x01\x01":
        raise BuildError("无法检查 _start：输入不是小端 ELF32 文件")
    section_offset = struct.unpack_from("<I", data, 32)[0]
    section_entry_size = struct.unpack_from("<H", data, 46)[0]
    section_count = struct.unpack_from("<H", data, 48)[0]
    if not section_offset or section_entry_size < 40:
        raise BuildError("无法检查 _start：ELF 没有有效节头表")
    if section_count == 0:
        if section_offset + 40 > len(data):
            raise BuildError("无法检查 _start：ELF 节头表越界")
        section_count = struct.unpack_from("<I", data, section_offset + 20)[0]
    if not section_count or section_offset + section_entry_size * section_count > len(data):
        raise BuildError("无法检查 _start：ELF 节数量无效")
    headers = [
        struct.unpack_from("<10I", data, section_offset + index * section_entry_size)
        for index in range(section_count)
    ]
    starts: list[tuple[int, int]] = []
    for header in headers:
        if header[1] != 2:  # SHT_SYMTAB
            continue
        symbol_offset, symbol_size, string_index, symbol_entry_size = (
            header[4], header[5], header[6], header[9],
        )
        if symbol_entry_size < 16 or symbol_size % symbol_entry_size:
            raise BuildError("无法检查 _start：ELF 符号表格式无效")
        if string_index >= section_count or symbol_offset + symbol_size > len(data):
            raise BuildError("无法检查 _start：ELF 符号表越界")
        string_header = headers[string_index]
        string_offset, string_size = string_header[4], string_header[5]
        if string_offset + string_size > len(data):
            raise BuildError("无法检查 _start：ELF 符号字符串表越界")
        strings = data[string_offset:string_offset + string_size]
        for offset in range(symbol_offset, symbol_offset + symbol_size, symbol_entry_size):
            name_offset, value, _size, info, _other, section_index = struct.unpack_from(
                "<IIIBBH", data, offset,
            )
            if name_offset >= len(strings):
                raise BuildError("无法检查 _start：ELF 符号名偏移无效")
            name_end = strings.find(b"\x00", name_offset)
            if name_end < 0:
                raise BuildError("无法检查 _start：ELF 符号名没有终止符")
            name = strings[name_offset:name_end]
            binding = info >> 4
            if name == b"_start" and binding == 1 and section_index != 0:
                starts.append((value, section_index))
    if len(starts) != 1:
        raise BuildError(
            f"链接后的 ELF 必须恰有一个已定义 GLOBAL _start，实际找到 {len(starts)} 个"
        )
    start_value, start_section_index = starts[0]
    if start_section_index >= section_count:
        raise BuildError("GLOBAL _start 必须属于普通 ELF 节，禁止 ABS/COMMON/保留节索引")
    start_section = headers[start_section_index]
    section_flags, section_address, section_size = (
        start_section[2], start_section[3], start_section[5],
    )
    if (section_flags & (SHF_ALLOC | 0x4)) != (SHF_ALLOC | 0x4):
        raise BuildError("GLOBAL _start 必须属于同时具有 ALLOC 和 EXECINSTR 标志的节")
    if not section_size or not (section_address <= start_value < section_address + section_size):
        raise BuildError("GLOBAL _start 的值没有落在其可执行节地址范围内")
    if start_value != ENTRY_ADDRESS:
        raise BuildError(
            f"GLOBAL _start=0x{start_value:08x}，必须位于 0x{ENTRY_ADDRESS:08x}"
        )


def validate_elf_payload_extent(elf_path: str | Path) -> int:
    try:
        sections = parse_elf32_sections(Path(elf_path).read_bytes())
    except (OSError, IsaCheckError) as exc:
        raise BuildError(f"无法检查 ELF 镜像范围: {exc}") from exc
    image_end = 0
    found = False
    for section in sections:
        if (section.flags & SHF_TLS) or section.name.startswith((".tdata", ".tbss")):
            raise BuildError(
                f"当前裸机运行时未初始化 $tp，禁止 TLS 节 {section.name or '<unnamed>'}"
            )
        if not (section.flags & SHF_ALLOC) or section.section_type == SHT_NOBITS or not section.size:
            continue
        found = True
        if section.address < LOAD_ADDRESS:
            raise BuildError(
                f"ELF 节 {section.name} 地址 0x{section.address:08x} 低于加载地址 "
                f"0x{LOAD_ADDRESS:08x}"
            )
        image_end = max(image_end, section.address - LOAD_ADDRESS + section.size)
    if not found:
        raise BuildError("ELF 没有可装载的文件数据节")
    if image_end > MAX_PAYLOAD_BYTES:
        raise BuildError(
            f"ELF 文件镜像跨度为 {image_end} 字节，最大允许 {MAX_PAYLOAD_BYTES} 字节"
        )
    return image_end


def _sdk_units(include_crt: bool) -> list[SourceUnit]:
    units = [
        SourceUnit(SDK_DIR / "board.c", "c", True),
        SourceUnit(SDK_DIR / "mini_libc.c", "c", True),
        SourceUnit(SDK_DIR / "cpp_runtime.c", "c", True),
    ]
    if include_crt:
        units.insert(0, SourceUnit(SDK_DIR / "crt0.S", "asm", True))
    missing = [str(unit.path) for unit in units if not unit.path.is_file()]
    if missing:
        raise BuildError("SDK 文件缺失: " + ", ".join(missing))
    return units


def _sdk_cache_key(toolchain_dir: str | Path, opt_level: str) -> str:
    digest = hashlib.sha256()
    digest.update(b"nand-writer-sdk-object-cache-v1\0")
    digest.update(tool_path(toolchain_dir, "gcc").encode("utf-8", errors="surrogateescape"))
    digest.update(b"\0")
    digest.update(str(SDK_DIR.resolve()).encode("utf-8", errors="surrogateescape"))
    digest.update(b"\0")
    digest.update(opt_level.encode("ascii"))
    digest.update(b"\0")
    compile_signature = (
        "c", "-x", "c", "-std=c11", *COMMON_COMPILE_FLAGS,
        "asm", "-x", "assembler-with-cpp", "-mabi=ilp32s", "-fno-pic", "-g",
    )
    digest.update("\0".join(compile_signature).encode("ascii"))
    for path in sorted((item for item in SDK_DIR.iterdir() if item.is_file()), key=lambda item: item.name):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _cached_object_valid(object_path: Path, checksum_path: Path) -> bool:
    try:
        data = object_path.read_bytes()
        expected = checksum_path.read_text(encoding="ascii").strip().lower()
    except OSError:
        return False
    if len(data) < 20 or data[:4] != b"\x7fELF" or data[4:6] != b"\x01\x01":
        return False
    if int.from_bytes(data[18:20], "little") != 258:
        return False
    return bool(re.fullmatch(r"[0-9a-f]{64}", expected)) and hashlib.sha256(data).hexdigest() == expected


def _store_cached_object(source: Path, object_path: Path, checksum_path: Path) -> None:
    data = source.read_bytes()
    if len(data) < 20 or data[:4] != b"\x7fELF":
        raise BuildError(f"编译器生成的 SDK 对象不是 ELF 文件: {source}")
    _atomic_write(object_path, data)
    _atomic_write(checksum_path, (hashlib.sha256(data).hexdigest() + "\n").encode("ascii"))


def _compile_args(
    unit: SourceUnit, object_path: Path, include_dirs: Sequence[Path], opt_level: str,
) -> tuple[str, list[str]]:
    includes: list[str] = []
    for directory in [unit.path.parent.resolve(), *include_dirs]:
        value = windows_to_wsl_path(directory)
        if value not in includes:
            includes.append(value)
    include_args = [item for directory in includes for item in ("-I", directory)]
    if unit.language == "asm":
        return "gcc", [
            "-x", "assembler-with-cpp", "-mabi=ilp32s", "-fno-pic", "-g",
            *include_args, "-c", windows_to_wsl_path(unit.path),
            "-o", windows_to_wsl_path(object_path),
        ]
    language_flags = ["-x", "c", "-std=c11"] if unit.language == "c" else [
        "-x", "c++", *CXX_FLAGS,
    ]
    return ("gcc" if unit.language == "c" else "g++"), [
        *language_flags, *COMMON_COMPILE_FLAGS, opt_level, *include_args,
        "-c", windows_to_wsl_path(unit.path), "-o", windows_to_wsl_path(object_path),
    ]


def _same_source(debug_source: str, source: Path) -> bool:
    def portable(value: str | Path) -> str:
        text = str(value).strip().strip('"').replace("\\", "/")
        drive = re.match(r"^([A-Za-z]):/(.*)$", text)
        if drive:
            text = f"/mnt/{drive.group(1).lower()}/{drive.group(2)}"
        return re.sub(r"/+", "/", text).rstrip("/").casefold()

    left = portable(debug_source)
    right = portable(source.resolve())
    return left == right or left.rsplit("/", 1)[-1] == right.rsplit("/", 1)[-1]


def _format_instruction(item: InstructionRecord) -> str:
    operation = item.mnemonic + (" " + item.operands if item.operands else "")
    return (
        f"0x{item.address:08x} | 0x{item.machine:08x} | "
        f"{item.little_endian_bytes} | {operation}"
    )


def _perform_build(
    toolchain_dir: str | Path,
    source_units: Sequence[SourceUnit],
    staging_dir: Path,
    app_name: str,
    opt_level: str,
    include_dirs: Iterable[str | Path],
    language: str,
    create_binary: bool,
    create_payload: bool,
    use_sdk_cache: bool,
) -> BuildProducts:
    if opt_level not in OPT_LEVELS:
        raise BuildError("优化级别只能是 -O0/-O1/-O2/-Os")
    if language not in LANGUAGES:
        raise BuildError("语言必须是 auto/c/cpp/asm")

    asm_program = source_units[0].language == "asm"
    validate_start_definition(source_units, asm_program)
    all_units = [*_sdk_units(include_crt=not asm_program), *source_units]
    includes = _validated_include_dirs(source_units, include_dirs)
    paths = app_paths(staging_dir, app_name)
    paths["out"].mkdir(parents=True, exist_ok=True)
    objects: list[Path] = []
    warnings: list[dict[str, object]] = []
    cache_dir: Path | None = None
    if use_sdk_cache:
        cache_dir = SDK_CACHE_ROOT / _sdk_cache_key(toolchain_dir, opt_level)

    for index, unit in enumerate(all_units):
        object_path = staging_dir / f"{index:03d}_{unit.path.stem}.o"
        cached_object: Path | None = None
        cached_checksum: Path | None = None
        if cache_dir is not None and unit.is_sdk:
            cached_object = cache_dir / f"{unit.path.name}.o"
            cached_checksum = cache_dir / f"{unit.path.name}.o.sha256"
            if _cached_object_valid(cached_object, cached_checksum):
                print(f"SDK 缓存命中: {unit.path.name}")
                objects.append(cached_object)
                continue
        unit_includes = [SDK_DIR] if unit.is_sdk else includes
        driver, args = _compile_args(unit, object_path, unit_includes, opt_level)
        output = run_tool(toolchain_dir, driver, args, f"编译 {unit.path.name}")
        warnings.extend(_diagnostics_from_output(output, "compile"))
        if cached_object is not None and cached_checksum is not None:
            _store_cached_object(object_path, cached_object, cached_checksum)
            objects.append(cached_object)
        else:
            objects.append(object_path)

    link_driver = "g++" if any(unit.language == "cpp" for unit in source_units) else "gcc"
    link_args = [
        "-nostdlib", "-nostartfiles", "-nodefaultlibs", "-static", "-mabi=ilp32s",
        "-T", windows_to_wsl_path(SDK_DIR / "linker.ld"),
        "-Wl,--gc-sections", "-Wl,--build-id=none", "-Wl,--no-undefined", "-Wl,-e,_start",
        f"-Wl,-Map,{windows_to_wsl_path(paths['map'])}",
        "-o", windows_to_wsl_path(paths["elf"]),
        *[windows_to_wsl_path(path) for path in objects],
        "-lgcc",
    ]
    output = run_tool(toolchain_dir, link_driver, link_args, f"{link_driver} 链接")
    warnings.extend(_diagnostics_from_output(output, "link"))

    validate_elf_file_header(paths["elf"])
    validate_global_start_symbol(paths["elf"])
    validate_elf_payload_extent(paths["elf"])
    disassembly = run_tool(
        toolchain_dir, "objdump", ["-d", "-l", windows_to_wsl_path(paths["elf"])],
        "objdump -d -l", False,
    )
    try:
        scan = scan_elf(paths["elf"], disassembly)
    except IsaCheckError as exc:
        raise BuildError(
            str(exc), exc.diagnostics, [], disassembly, str(source_units[0].path),
        ) from exc
    if not scan.ok:
        diagnostics = scan.diagnostic_dicts()
        failures = [
            f"0x{item.address:08x}: 0x{item.machine:08x} {item.mnemonic}"
            for item in scan.instructions if not item.supported
        ]
        raise BuildError(
            "ISA 检查失败：程序包含当前 CPU 未实现的指令\n" + "\n".join(failures[:50]),
            diagnostics, scan.instruction_dicts(), disassembly, str(source_units[0].path),
        )
    _atomic_write(paths["dis"], disassembly.encode("utf-8"))
    print(f"ISA 检查通过: {scan.count} 条可执行指令")

    if create_binary:
        run_tool(
            toolchain_dir, "objcopy",
            ["-O", "binary", windows_to_wsl_path(paths["elf"]), windows_to_wsl_path(paths["bin"])],
            "objcopy",
        )
        if not paths["bin"].is_file():
            raise BuildError("objcopy 未生成程序二进制")
        binary = paths["bin"].read_bytes()
        if not binary:
            raise BuildError("objcopy 生成的程序二进制为空")
        if len(binary) > MAX_PAYLOAD_BYTES:
            raise BuildError(
                f"程序为 {len(binary)} 字节，最大允许 {MAX_PAYLOAD_BYTES} 字节"
            )
        try:
            verify_elf_binary(paths["elf"], binary, LOAD_ADDRESS)
        except IsaCheckError as exc:
            raise BuildError(str(exc), getattr(exc, "diagnostics", [])) from exc
        size_text = run_tool(
            toolchain_dir, "size", [windows_to_wsl_path(paths["elf"])], "size", False,
        )
        _atomic_write(paths["size"], size_text.encode("utf-8"))
        if create_payload:
            make_nand_main_payload(paths["bin"], paths["payload"], paths["payload_info"])

    return BuildProducts(
        paths, scan, disassembly, source_units[0].path, warnings, source_units[0].language,
    )


def _publish_products(
    staged: BuildProducts, output_dir: str | Path, app_name: str, include_payload: bool,
) -> BuildProducts:
    final_paths = app_paths(output_dir, app_name)
    keys = ["elf", "map", "dis"]
    if "bin" in staged and staged["bin"].is_file():
        keys.extend(["bin", "size"])
    if include_payload:
        keys.extend(["payload", "payload_info"])
    for key in keys:
        source = staged[key]
        if not source.is_file():
            raise BuildError(f"staging 产物缺失: {source}")
    safe_destinations = {
        key: _protected_write_target(final_paths[key], f"构建产物 {key}") for key in keys
    }
    for key in keys:
        _atomic_write(safe_destinations[key], staged[key].read_bytes())
    published_paths = {"out": final_paths["out"]}
    published_paths.update({key: final_paths[key] for key in keys})
    return BuildProducts(
        published_paths, staged.scan, staged.disassembly_text, staged.primary_source,
        staged.diagnostics, staged.language,
    )


def build_application(
    toolchain_dir: str | Path,
    sources: Iterable[str | Path],
    output_dir: str | Path,
    app_name: str = "app",
    opt_level: str = "-O0",
    language: str = "auto",
    include_dirs: Iterable[str | Path] = (),
    make_payload: bool = False,
) -> BuildProducts:
    units = classify_sources(sources, language)
    planned = app_paths(output_dir, app_name)
    planned_keys = ["elf", "bin", "map", "dis", "size"]
    if make_payload:
        planned_keys.extend(["payload", "payload_info"])
    destinations = {
        key: _protected_write_target(planned[key], f"构建产物 {key}") for key in planned_keys
    }
    for index, key in enumerate(planned_keys):
        destination = destinations[key]
        for unit in units:
            if _paths_alias(destination, unit.path):
                raise BuildError(f"构建产物 {destination} 不能覆盖源文件 {unit.path}")
        for other_key in planned_keys[:index]:
            if _paths_alias(destination, destinations[other_key]):
                raise BuildError(f"构建产物 {key} 与 {other_key} 指向同一文件或链接别名")
    with tempfile.TemporaryDirectory(prefix="nand-app-build-") as directory:
        staged = _perform_build(
            toolchain_dir, units, Path(directory), app_name, opt_level,
            include_dirs, language, create_binary=True, create_payload=make_payload,
            use_sdk_cache=False,
        )
        published = _publish_products(staged, output_dir, app_name, make_payload)
    print(f"生成 {published['elf']}\n生成 {published['bin']}\n生成 {published['dis']}")
    return published


def preview_application(
    toolchain_dir: str | Path,
    sources: Iterable[str | Path],
    app_name: str = "preview",
    opt_level: str = "-O0",
    language: str = "auto",
    include_dirs: Iterable[str | Path] = (),
) -> BuildProducts:
    units = classify_sources(sources, language)
    with tempfile.TemporaryDirectory(prefix="nand-app-preview-") as directory:
        staged = _perform_build(
            toolchain_dir, units, Path(directory), app_name, opt_level,
            include_dirs, language, create_binary=False, create_payload=False,
            use_sdk_cache=True,
        )
        # Preview deliberately returns no paths into its deleted temporary directory.
        return BuildProducts(
            {}, staged.scan, staged.disassembly_text, staged.primary_source,
            staged.diagnostics, staged.language,
        )


def make_nand_main_payload(
    input_bin: str | Path,
    output_payload: str | Path,
    info_path: str | Path | None = None,
) -> dict[str, int | Path]:
    src = Path(input_bin).resolve()
    dst = _protected_write_target(output_payload, "pack --payload")
    safe_info = _protected_write_target(info_path, "pack 信息文件") if info_path is not None else None
    if _paths_alias(src, dst):
        raise BuildError("pack 输入二进制与输出镜像不能是同一文件或链接别名")
    if safe_info is not None and (_paths_alias(src, safe_info) or _paths_alias(dst, safe_info)):
        raise BuildError("pack 信息文件不能与输入二进制或输出镜像冲突")
    if not src.is_file():
        raise BuildError(f"二进制文件不存在: {src}")
    payload = src.read_bytes()
    try:
        image, image_info = build_boot_image(payload)
    except BootImageError as exc:
        raise BuildError(str(exc)) from exc
    _atomic_write(dst, image)
    info: dict[str, int | Path] = {"source": src, "output": dst, **image_info}
    if safe_info is not None:
        lines = [
            f"source={src}", f"output={dst}", "format=nand-boot-v1",
            f"magic=0x{BOOT_MAGIC:08x}", f"version={BOOT_VERSION}",
            f"payload_bytes={info['payload_bytes']}", f"pages={info['pages']}",
            f"max_pages={MAX_PAGES}", f"load_address=0x{LOAD_ADDRESS:08x}",
            f"entry_address=0x{ENTRY_ADDRESS:08x}", f"crc32=0x{info['crc32']:08x}",
            "flags=0x00000000", "",
        ]
        _atomic_write(safe_info, "\n".join(lines).encode("utf-8"))
    print(
        f"生成 {dst}: payload={info['payload_bytes']} bytes, "
        f"pages={info['pages']}/{MAX_PAGES}, CRC32=0x{info['crc32']:08x}"
    )
    return info


def update_payload_rom(
    payload: str | Path,
    elf: str | Path,
    binary: str | Path,
    disassembly: str | Path | None = None,
) -> None:
    script = PROJECT_DIR / "scripts" / "regenerate_payload_rom.py"
    if not script.is_file():
        raise BuildError(f"ROM 生成脚本不存在: {script}")
    command = [
        sys.executable, str(script), str(Path(payload).resolve()),
        "--verified-elf", str(Path(elf).resolve()),
        "--verified-bin", str(Path(binary).resolve()),
        "--max-pages", str(MAX_PAGES),
    ]
    if disassembly is not None:
        command.extend(["--disassembly", str(Path(disassembly).resolve())])
    run_command(command, "更新 payload_rom.v")


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="为当前 CPU/Boot 构建 LoongArch32 NAND 镜像")
    parser.add_argument("action", choices=["build", "pack", "all", "preview"])
    parser.add_argument("--toolchain-dir", default=DEFAULT_TOOLCHAIN_DIR)
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--include-dir", action="append", default=[])
    parser.add_argument("--language", choices=LANGUAGES, default="auto")
    parser.add_argument("--output-dir", default=str(DEFAULT_BUILD_DIR))
    parser.add_argument("--app-name", default="app")
    parser.add_argument("--input-bin")
    parser.add_argument("--payload")
    parser.add_argument("--opt", default="-O0")
    parser.add_argument("--result-json", help="原子写入供 GUI 使用的结构化结果")
    return parser


def normalize_argv(argv: Sequence[str] | None) -> list[str]:
    source = list(sys.argv[1:] if argv is None else argv)
    result: list[str] = []
    index = 0
    while index < len(source):
        if source[index] == "--opt" and index + 1 < len(source) and source[index + 1].startswith("-O"):
            result.append("--opt=" + source[index + 1])
            index += 2
        else:
            result.append(source[index])
            index += 1
    return result


def _result_path_from_argv(argv: Sequence[str]) -> str | None:
    for index, value in enumerate(argv):
        if value == "--result-json" and index + 1 < len(argv):
            return argv[index + 1]
        if value.startswith("--result-json="):
            return value.split("=", 1)[1]
    return None


def _base_result(command: str, language: str) -> dict[str, object]:
    return {
        "schema_version": 1,
        "ok": False,
        "command": command,
        "language": language,
        "message": "",
        "primary_source": None,
        "diagnostics": [],
        "artifacts": {},
        "instructions": [],
        "disassembly": {"current_source": "", "full_image": ""},
    }


def _products_result(
    command: str, language: str, products: BuildProducts, message: str,
) -> dict[str, object]:
    result = _base_result(command, language)
    result.update({
        "ok": True,
        "language": products.language,
        "message": message,
        "primary_source": str(products.primary_source) if products.primary_source else None,
        "diagnostics": products.diagnostics,
        "artifacts": {
            key: str(value) for key, value in products.items()
            if key != "out" and Path(value).is_file()
        },
        "instructions": products.instruction_dicts(),
        "disassembly": {
            "current_source": products.current_source_disassembly(),
            "full_image": products.disassembly_text,
        },
    })
    return result


def _error_result(command: str, language: str, exc: BaseException) -> dict[str, object]:
    result = _base_result(command, language)
    result["message"] = str(exc)
    if isinstance(exc, BuildError):
        result["primary_source"] = exc.primary_source
        result["diagnostics"] = exc.diagnostics
        result["instructions"] = exc.instructions
        current = ""
        if exc.primary_source:
            selected = []
            for item in exc.instructions:
                source = item.get("source")
                if source and _same_source(str(source), Path(exc.primary_source)):
                    operation = str(item.get("mnemonic") or "")
                    if item.get("operands"):
                        operation += " " + str(item["operands"])
                    selected.append(
                        f"{item.get('address')} | {item.get('machine')} | "
                        f"{item.get('bytes')} | {operation}"
                    )
            current = "\n".join(selected)
        result["disassembly"] = {
            "current_source": current,
            "full_image": exc.disassembly,
        }
    elif isinstance(exc, IsaCheckError):
        result["diagnostics"] = exc.diagnostics
    if not result["diagnostics"]:
        result["diagnostics"] = [{
            "severity": "error",
            "stage": "isa" if isinstance(exc, IsaCheckError) else "build",
            "address": None,
            "machine": None,
            "mnemonic": None,
            "source": result.get("primary_source"),
            "line": None,
            "reason": str(exc),
        }]
    return result


def main(argv: Sequence[str] | None = None) -> int:
    _configure_standard_streams()
    normalized = normalize_argv(argv)
    result_path = _result_path_from_argv(normalized)
    try:
        args = create_parser().parse_args(normalized)
    except SystemExit as exc:
        # Do not trust any write path until argparse has produced a complete,
        # validated namespace. This prevents malformed commands from using a
        # raw --result-json value to overwrite a source or production file.
        return int(exc.code or 0)

    command = args.action
    language = args.language
    result_language = language
    if language == "auto" and args.source:
        try:
            result_language = _source_language(Path(args.source[0]), "auto", True)
        except BuildError:
            pass
    try:
        paths = app_paths(args.output_dir, args.app_name)
        validated_result_path = _validate_result_target(args, paths)
        result_path = str(validated_result_path) if validated_result_path is not None else None
    except BuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        result_precommitted = False
        if args.action != "pack" and args.input_bin:
            raise BuildError("--input-bin 仅允许用于低级 pack；build/all/preview 必须使用本次链接的 ELF")
        if args.action != "pack" and args.payload:
            raise BuildError("--payload 仅允许用于低级 pack；all 使用固定构建产物路径")

        if args.action == "preview":
            products = preview_application(
                args.toolchain_dir, args.source, args.app_name, args.opt,
                args.language, args.include_dir,
            )
            result = _products_result(command, result_language, products, "预览编译和 ISA 检查通过")
        elif args.action == "build":
            products = build_application(
                args.toolchain_dir, args.source, args.output_dir, args.app_name,
                args.opt, args.language, args.include_dir,
            )
            result = _products_result(command, result_language, products, "编译和 ISA 检查通过")
        elif args.action == "pack":
            make_nand_main_payload(
                args.input_bin or paths["bin"], args.payload or paths["payload"],
                paths["payload_info"],
            )
            products = BuildProducts({
                "payload": Path(args.payload).resolve() if args.payload else paths["payload"],
                "payload_info": paths["payload_info"],
            }, language=result_language)
            result = _products_result(command, result_language, products, "Boot v1 镜像生成完成")
        else:
            products = build_application(
                args.toolchain_dir, args.source, args.output_dir, args.app_name,
                args.opt, args.language, args.include_dir, make_payload=True,
            )
            products["payload_rom"] = PRODUCTION_ROM
            products["payload_meta"] = PRODUCTION_META
            result = _products_result(command, result_language, products, "编译、检查并更新 ROM 完成")
            if result_path:
                # Stage the success result before the production commit. The
                # ROM update is then the final external filesystem write on a
                # successful `all` action, so JSON failure can never turn a
                # committed ROM update into a return-code 2 result.
                _atomic_json(result_path, result)
                result_precommitted = True
            update_payload_rom(
                products["payload"], products["elf"], products["bin"], products["dis"],
            )
    except (BuildError, BootImageError, IsaCheckError, OSError) as exc:
        if isinstance(exc, BuildError) and not exc.primary_source and args.source:
            exc.primary_source = str(Path(args.source[0]).resolve())
        print(f"ERROR: {exc}", file=sys.stderr)
        result = _error_result(command, result_language, exc)
        if result_path:
            try:
                _atomic_json(result_path, result)
            except (OSError, BuildError) as json_error:
                print(f"ERROR: 无法写入结果 JSON: {json_error}", file=sys.stderr)
        return 2

    if result_path and not result_precommitted:
        try:
            _atomic_json(result_path, result)
        except (OSError, BuildError) as exc:
            print(f"ERROR: 无法写入结果 JSON: {exc}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
