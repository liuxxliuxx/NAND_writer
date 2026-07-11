#!/usr/bin/env python3
"""Build a bare-metal application and atomically prepare NAND_writer's ROM."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Iterable, Sequence

from boot_image import (
    BOOT_MAGIC, BOOT_VERSION, ENTRY_ADDRESS, LOAD_ADDRESS, MAX_PAGES,
    MAX_PAYLOAD_BYTES, PAGE_BYTES, BootImageError, build_boot_image,
)
from check_isa import IsaCheckError, check_elf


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


class BuildError(RuntimeError):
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
    if text.startswith("/mnt/") and len(text) > 7:
        return Path(f"{text[5].upper()}:\\{text[7:].replace('/', chr(92))}")
    return Path(text)


def find_toolchain_bin_dir(toolchain_dir: str | Path) -> Path | str:
    text = str(toolchain_dir).strip().strip('"')
    if not text:
        raise BuildError("交叉编译工具链目录不能为空")
    if text.startswith("/"):
        return text.rstrip("/") if text.rstrip("/").endswith("/bin") else text.rstrip("/") + "/bin"
    root = normalize_windows_path(text)
    gcc = f"{TOOL_PREFIX}-gcc"
    if (root / gcc).exists():
        return root
    if (root / "bin" / gcc).exists():
        return root / "bin"
    return root if root.name.lower() == "bin" else root / "bin"


def tool_path(toolchain_dir: str | Path, suffix: str) -> str:
    return f"{windows_to_wsl_path(find_toolchain_bin_dir(toolchain_dir))}/{TOOL_PREFIX}-{suffix}"


def run_command(cmd: Sequence[str], label: str, echo: bool = True) -> str:
    print(f"\n[{label}] {' '.join(cmd)}")
    try:
        completed = subprocess.run(
            list(cmd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        raise BuildError(f"无法启动 {label}: {exc}") from exc
    output = (completed.stdout or "").replace("\x00", "")
    if output and echo:
        print(output, end="" if output.endswith("\n") else "\n")
    if completed.returncode:
        raise BuildError(f"{label} 失败，退出码 {completed.returncode}")
    return output


def run_tool(toolchain_dir: str | Path, suffix: str, args: Sequence[str], label: str, echo: bool = True) -> str:
    return run_command(["wsl", tool_path(toolchain_dir, suffix), *args], label, echo)


def ensure_sources(sources: Iterable[str | Path]) -> list[Path]:
    result = [Path(item).resolve() for item in sources]
    if not result:
        raise BuildError("没有选择 C 源文件")
    missing = [str(path) for path in result if not path.is_file()]
    if missing:
        raise BuildError("源文件不存在: " + ", ".join(missing))
    return result


def app_paths(output_dir: str | Path, app_name: str) -> dict[str, Path]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", app_name):
        raise BuildError("程序名只能包含字母、数字、点、下划线和短横线")
    out = Path(output_dir).resolve()
    return {
        "out": out, "elf": out / f"{app_name}.elf", "bin": out / f"{app_name}.bin",
        "map": out / f"{app_name}.map", "dis": out / f"{app_name}.dis",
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


def validate_elf_header(header: str) -> None:
    elf_class = re.search(r"^\s*Class:\s*(\S+)", header, re.MULTILINE)
    machine = re.search(r"^\s*Machine:\s*(.+)$", header, re.MULTILINE)
    entry = re.search(r"^\s*Entry point address:\s*(0x[0-9a-fA-F]+)", header, re.MULTILINE)
    if not elf_class or elf_class.group(1) != "ELF32":
        raise BuildError("输出不是 ELF32 文件")
    if not machine or "loongarch" not in machine.group(1).lower():
        raise BuildError(f"ELF 目标架构不是 LoongArch: {machine.group(1).strip() if machine else '未知'}")
    if not entry or int(entry.group(1), 16) != ENTRY_ADDRESS:
        actual = entry.group(1) if entry else "未知"
        raise BuildError(f"ELF 入口为 {actual}，必须是 0x{ENTRY_ADDRESS:08x}")


def build_application(
    toolchain_dir: str | Path, sources: Iterable[str | Path], output_dir: str | Path,
    app_name: str = "app", opt_level: str = "-O0",
) -> dict[str, Path]:
    selected = ensure_sources(sources)
    paths = app_paths(output_dir, app_name)
    paths["out"].mkdir(parents=True, exist_ok=True)
    sdk_sources = [SDK_DIR / "crt0.S", SDK_DIR / "board.c", SDK_DIR / "mini_libc.c"]
    missing = [str(path) for path in sdk_sources if not path.is_file()]
    if missing:
        raise BuildError("SDK 文件缺失: " + ", ".join(missing))
    if opt_level not in ("-O0", "-O1", "-O2", "-Os"):
        raise BuildError("优化级别只能是 -O0/-O1/-O2/-Os")

    # Never leave a stale binary/payload that could be packed after a failed
    # rebuild. The already-generated payload_rom.v remains untouched.
    for stale in (paths["bin"], paths["payload"], paths["payload_info"]):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass

    gcc_args = [
        "-nostdlib", "-nostartfiles", "-ffreestanding", "-fno-builtin", "-fno-pic",
        "-mabi=ilp32s", "-Wall", "-Wextra", "-Wno-unused-parameter",
        "-ffunction-sections", "-fdata-sections",
        "-falign-functions=4", "-falign-labels=4", "-falign-loops=4", "-falign-jumps=4",
        opt_level,
        "-I", windows_to_wsl_path(SDK_DIR), "-T", windows_to_wsl_path(SDK_DIR / "linker.ld"),
        "-Wl,--gc-sections", "-Wl,--build-id=none",
        f"-Wl,-Map,{windows_to_wsl_path(paths['map'])}",
        "-o", windows_to_wsl_path(paths["elf"]),
        *[windows_to_wsl_path(path) for path in [*sdk_sources, *selected]], "-lgcc",
    ]
    run_tool(toolchain_dir, "gcc", gcc_args, "gcc")

    header = run_tool(toolchain_dir, "readelf", ["-h", windows_to_wsl_path(paths["elf"])], "readelf -h", False)
    validate_elf_header(header)
    disassembly = run_tool(toolchain_dir, "objdump", ["-d", windows_to_wsl_path(paths["elf"])], "objdump -d", False)
    try:
        count = check_elf(paths["elf"], disassembly)
    except IsaCheckError as exc:
        raise BuildError(str(exc)) from exc
    paths["dis"].write_text(disassembly, encoding="utf-8", newline="\n")
    print(f"ISA 检查通过: {count} 条可执行指令")

    # The binary is deliberately created only after every ELF/ISA check passed.
    run_tool(toolchain_dir, "objcopy", ["-O", "binary", windows_to_wsl_path(paths["elf"]), windows_to_wsl_path(paths["bin"])], "objcopy")
    size_text = run_tool(toolchain_dir, "size", [windows_to_wsl_path(paths["elf"])], "size", False)
    paths["size"].write_text(size_text, encoding="utf-8", newline="\n")
    print(f"生成 {paths['elf']}\n生成 {paths['bin']}\n生成 {paths['dis']}")
    return paths


def make_nand_main_payload(input_bin: str | Path, output_payload: str | Path, info_path: str | Path | None = None) -> dict[str, int | Path]:
    src, dst = Path(input_bin).resolve(), Path(output_payload).resolve()
    if dst in (PRODUCTION_ROM.resolve(), PRODUCTION_META.resolve()):
        raise BuildError("pack 只生成独立镜像文件，禁止直接覆盖生产 payload_rom.v/payload_meta.txt")
    if not src.is_file():
        raise BuildError(f"二进制文件不存在: {src}")
    payload = src.read_bytes()
    try:
        image, image_info = build_boot_image(payload)
    except BootImageError as exc:
        raise BuildError(str(exc)) from exc
    _atomic_write(dst, image)
    info = {
        "source": src, "output": dst, **image_info,
    }
    if info_path is not None:
        lines = [
            f"source={src}", f"output={dst}", "format=nand-boot-v1", f"magic=0x{BOOT_MAGIC:08x}",
            f"version={BOOT_VERSION}", f"payload_bytes={info['payload_bytes']}", f"pages={info['pages']}",
            f"max_pages={MAX_PAGES}", f"load_address=0x{LOAD_ADDRESS:08x}",
            f"entry_address=0x{ENTRY_ADDRESS:08x}", f"crc32=0x{info['crc32']:08x}", "flags=0x00000000", "",
        ]
        _atomic_write(Path(info_path).resolve(), "\n".join(lines).encode("utf-8"))
    print(
        f"生成 {dst}: payload={info['payload_bytes']} bytes, "
        f"pages={info['pages']}/{MAX_PAGES}, CRC32=0x{info['crc32']:08x}"
    )
    return info


def update_payload_rom(
    payload: str | Path, elf: str | Path, binary: str | Path,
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
    parser.add_argument("action", choices=["build", "pack", "all"])
    parser.add_argument("--toolchain-dir", default=DEFAULT_TOOLCHAIN_DIR)
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--output-dir", default=str(DEFAULT_BUILD_DIR))
    parser.add_argument("--app-name", default="app")
    parser.add_argument("--input-bin")
    parser.add_argument("--payload")
    parser.add_argument("--opt", default="-O0")
    return parser


def normalize_argv(argv: Sequence[str] | None) -> list[str]:
    source = list(sys.argv[1:] if argv is None else argv)
    result: list[str] = []
    index = 0
    while index < len(source):
        if source[index] == "--opt" and index + 1 < len(source) and source[index + 1].startswith("-O"):
            result.append("--opt=" + source[index + 1]); index += 2
        else:
            result.append(source[index]); index += 1
    return result


def main(argv: Sequence[str] | None = None) -> int:
    args = create_parser().parse_args(normalize_argv(argv))
    try:
        paths = app_paths(args.output_dir, args.app_name)
        if args.action != "pack" and args.input_bin:
            raise BuildError("--input-bin 仅允许用于低级 pack；build/all 必须使用本次构建的 binary")
        if args.action != "pack" and args.payload:
            raise BuildError("--payload 仅允许用于低级 pack；all 使用本次构建目录中的固定镜像路径")
        if args.action == "build":
            paths = build_application(args.toolchain_dir, args.source, args.output_dir, args.app_name, args.opt)
        elif args.action == "pack":
            make_nand_main_payload(args.input_bin or paths["bin"], args.payload or paths["payload"], paths["payload_info"])
        else:
            paths = build_application(args.toolchain_dir, args.source, args.output_dir, args.app_name, args.opt)
            make_nand_main_payload(paths["bin"], paths["payload"], paths["payload_info"])
            update_payload_rom(paths["payload"], paths["elf"], paths["bin"], paths["dis"])
    except (BuildError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
