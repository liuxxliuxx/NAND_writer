#!/usr/bin/env python3
"""Build a bare-metal LoongArch app and prepare a NAND_writer payload.

This script intentionally does not call Vivado and does not generate a .bit.
It only produces software outputs and updates NAND_writer payload_rom.v.
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path, PureWindowsPath
import struct
import subprocess
import sys
from typing import Iterable, List, Sequence


PROJECT_DIR = Path(__file__).resolve().parents[1]
COMPILER_DIR = Path(__file__).resolve().parent
SDK_DIR = COMPILER_DIR / "sdk"
DEFAULT_BUILD_DIR = COMPILER_DIR / "build"
DEFAULT_TOOLCHAIN_DIR = (
    r"C:\Users\liuxx\Downloads"
    r"\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin"
)
TOOL_PREFIX = "loongarch32r-linux-gnusf"

BOOT_MAGIC = 0x4E424F54
PAGE_BYTES = 2048
DEFAULT_LOAD_ADDRESS = 0x80000000
DEFAULT_ENTRY_ADDRESS = 0x80000000
DEFAULT_STACK_TOP = 0x81000000
DEFAULT_MAX_PAGES = 64


class BuildError(RuntimeError):
    """A user-facing build failure."""


def parse_int(value: str | int) -> int:
    if isinstance(value, int):
        return value
    return int(value, 0)


def windows_to_wsl_path(value: str | Path) -> str:
    text = str(value).strip().strip('"')
    if not text:
        raise BuildError("empty path")
    text = text.replace("\\", "/")
    if text.startswith("/"):
        return text
    if len(text) >= 2 and text[1] == ":":
        drive = text[0].lower()
        rest = text[2:].lstrip("/")
        return f"/mnt/{drive}/{rest}"
    return windows_to_wsl_path(Path(text).resolve())


def normalize_windows_path(value: str | Path) -> Path:
    text = str(value).strip().strip('"')
    if text.startswith("/mnt/") and len(text) > 6:
        drive = text[5].upper()
        rest = text[7:].replace("/", "\\")
        return Path(f"{drive}:\\{rest}")
    return Path(text)


def find_toolchain_bin_dir(toolchain_dir: str | Path) -> Path | str:
    text = str(toolchain_dir).strip().strip('"')
    if not text:
        raise BuildError("toolchain directory is empty")

    if text.startswith("/"):
        cleaned = text.rstrip("/")
        if cleaned.endswith("/bin"):
            return cleaned
        return f"{cleaned}/bin"

    root = normalize_windows_path(text)
    gcc_name = f"{TOOL_PREFIX}-gcc"
    if (root / gcc_name).exists():
        return root
    if (root / "bin" / gcc_name).exists():
        return root / "bin"
    if root.name.lower() == "bin":
        return root
    return root / "bin"


def tool_path(toolchain_dir: str | Path, suffix: str) -> str:
    bin_dir = find_toolchain_bin_dir(toolchain_dir)
    return f"{windows_to_wsl_path(bin_dir)}/{TOOL_PREFIX}-{suffix}"


def run_command(cmd: Sequence[str], label: str, echo_output: bool = True) -> str:
    printable = " ".join(cmd)
    print(f"\n[{label}] {printable}")
    completed = subprocess.run(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = clean_output(completed.stdout or "")
    if output and echo_output:
        encoding = sys.stdout.encoding or "utf-8"
        safe_stdout = output.encode(encoding, errors="replace").decode(encoding)
        print(safe_stdout, end="" if safe_stdout.endswith("\n") else "\n")
    if completed.returncode != 0:
        raise BuildError(f"{label} failed with exit code {completed.returncode}")
    return output


def clean_output(text: str) -> str:
    return text.replace("\x00", "")


def strip_before_marker(text: str, marker: str) -> str:
    index = text.find(marker)
    return text[index:] if index >= 0 else text


def run_wsl_tool(
    toolchain_dir: str | Path,
    suffix: str,
    args: Sequence[str],
    label: str,
    echo_output: bool = True,
) -> str:
    return run_command(["wsl", tool_path(toolchain_dir, suffix), *args], label, echo_output)


def ensure_sources(sources: Iterable[str | Path]) -> List[Path]:
    paths = [Path(src).resolve() for src in sources]
    if not paths:
        raise BuildError("no source files selected")
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise BuildError("source file not found: " + ", ".join(missing))
    return paths


def app_paths(output_dir: str | Path, app_name: str) -> dict[str, Path]:
    out = Path(output_dir).resolve()
    return {
        "out": out,
        "elf": out / f"{app_name}.elf",
        "bin": out / f"{app_name}.bin",
        "map": out / f"{app_name}.map",
        "dis": out / f"{app_name}.dis",
        "payload": out / f"{app_name}_nand_main.bin",
        "payload_info": out / f"{app_name}_nand_main.txt",
        "size": out / f"{app_name}.size.txt",
    }


def build_application(
    toolchain_dir: str | Path,
    sources: Iterable[str | Path],
    output_dir: str | Path,
    app_name: str = "app",
    stack_top: int = DEFAULT_STACK_TOP,
    opt_level: str = "-O2",
) -> dict[str, Path]:
    selected_sources = ensure_sources(sources)
    paths = app_paths(output_dir, app_name)
    paths["out"].mkdir(parents=True, exist_ok=True)

    sdk_sources = [
        SDK_DIR / "crt0.S",
        SDK_DIR / "board.c",
        SDK_DIR / "mini_libc.c",
    ]
    missing_sdk = [str(path) for path in sdk_sources if not path.exists()]
    if missing_sdk:
        raise BuildError("SDK file missing: " + ", ".join(missing_sdk))

    source_args = [windows_to_wsl_path(path) for path in [*sdk_sources, *selected_sources]]
    gcc_args = [
        "-nostdlib",
        "-nostartfiles",
        "-ffreestanding",
        "-fno-builtin",
        "-fno-pic",
        "-Wall",
        "-Wextra",
        "-Wno-unused-parameter",
        "-ffunction-sections",
        "-fdata-sections",
        opt_level,
        f"-DSTACK_TOP=0x{stack_top:08x}",
        "-I",
        windows_to_wsl_path(SDK_DIR),
        "-T",
        windows_to_wsl_path(SDK_DIR / "linker.ld"),
        "-Wl,--gc-sections",
        "-Wl,--build-id=none",
        f"-Wl,-Map,{windows_to_wsl_path(paths['map'])}",
        "-o",
        windows_to_wsl_path(paths["elf"]),
        *source_args,
        "-lgcc",
    ]
    run_wsl_tool(toolchain_dir, "gcc", gcc_args, "gcc")
    run_wsl_tool(
        toolchain_dir,
        "objcopy",
        ["-O", "binary", windows_to_wsl_path(paths["elf"]), windows_to_wsl_path(paths["bin"])],
        "objcopy",
    )
    disassembly = run_wsl_tool(
        toolchain_dir,
        "objdump",
        ["-D", windows_to_wsl_path(paths["elf"])],
        "objdump",
        echo_output=False,
    )
    disassembly = strip_before_marker(disassembly, f"{windows_to_wsl_path(paths['elf'])}:")
    paths["dis"].write_text(disassembly, encoding="utf-8", newline="\n")
    size_text = run_wsl_tool(toolchain_dir, "size", [windows_to_wsl_path(paths["elf"])], "size")
    size_text = strip_before_marker(size_text, "text")
    paths["size"].write_text(size_text, encoding="utf-8", newline="\n")
    print(f"\nwrote {paths['elf']}")
    print(f"wrote {paths['bin']}")
    print(f"wrote {paths['map']}")
    print(f"wrote {paths['dis']}")
    return paths


def pad_to_page(data: bytes, fill: int = 0xFF) -> bytes:
    if len(data) % PAGE_BYTES == 0:
        return data
    return data + bytes([fill]) * (PAGE_BYTES - (len(data) % PAGE_BYTES))


def make_nand_main_payload(
    input_bin: str | Path,
    output_payload: str | Path,
    load_address: int = DEFAULT_LOAD_ADDRESS,
    entry_address: int = DEFAULT_ENTRY_ADDRESS,
    max_pages: int = DEFAULT_MAX_PAGES,
    info_path: str | Path | None = None,
) -> dict[str, int | Path]:
    src = Path(input_bin).resolve()
    dst = Path(output_payload).resolve()
    if max_pages <= 0:
        raise BuildError("--max-pages must be positive")
    if not src.exists():
        raise BuildError(f"input binary not found: {src}")

    payload = src.read_bytes()
    word_count = math.ceil(len(payload) / 4)
    payload_words = payload + bytes(word_count * 4 - len(payload))
    data_pages = math.ceil(len(payload_words) / PAGE_BYTES) if payload_words else 0
    total_pages = 1 + data_pages
    if total_pages > max_pages:
        limit = (max_pages - 1) * PAGE_BYTES
        raise BuildError(
            f"program is too large: {len(payload)} bytes needs {total_pages} pages; "
            f"limit is {limit} program bytes plus page 0 header"
        )

    header = struct.pack("<IIII", BOOT_MAGIC, load_address, word_count, entry_address)
    image = bytearray(pad_to_page(header, 0xFF))
    for offset in range(0, len(payload_words), PAGE_BYTES):
        image.extend(pad_to_page(payload_words[offset : offset + PAGE_BYTES], 0xFF))

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(bytes(image))

    info = {
        "source": src,
        "output": dst,
        "payload_bytes": len(payload),
        "payload_words": word_count,
        "pages": total_pages,
        "max_pages": max_pages,
        "load_address": load_address,
        "entry_address": entry_address,
    }
    if info_path is not None:
        info_file = Path(info_path).resolve()
        info_file.write_text(
            "\n".join(
                [
                    f"source={src}",
                    f"output={dst}",
                    f"format=2048-byte-main-area-pages",
                    f"magic=0x{BOOT_MAGIC:08x}",
                    f"payload_bytes={len(payload)}",
                    f"payload_words={word_count}",
                    f"pages={total_pages}",
                    f"max_pages={max_pages}",
                    f"load_address=0x{load_address:08x}",
                    f"entry_address=0x{entry_address:08x}",
                    "",
                ]
            ),
            encoding="ascii",
            newline="\n",
        )
    print(f"wrote {dst}")
    print(
        f"payload_bytes={len(payload)} payload_words={word_count} "
        f"pages={total_pages}/{max_pages}"
    )
    print(f"load_address=0x{load_address:08x} entry_address=0x{entry_address:08x}")
    return info


def update_payload_rom(payload: str | Path, max_pages: int = DEFAULT_MAX_PAGES) -> None:
    script = PROJECT_DIR / "scripts" / "regenerate_payload_rom.py"
    if not script.exists():
        raise BuildError(f"regenerate script not found: {script}")
    run_command(
        [
            sys.executable,
            str(script),
            str(Path(payload).resolve()),
            "--max-pages",
            str(max_pages),
        ],
        "regenerate payload_rom.v",
    )


def build_then_pack(args: argparse.Namespace) -> dict[str, Path]:
    paths = build_application(
        args.toolchain_dir,
        args.source,
        args.output_dir,
        args.app_name,
        parse_int(args.stack_top),
        args.opt,
    )
    make_nand_main_payload(
        paths["bin"],
        paths["payload"],
        parse_int(args.load_address),
        parse_int(args.entry_address),
        args.max_pages,
        paths["payload_info"],
    )
    return paths


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build LoongArch C code for NAND_writer.")
    parser.add_argument(
        "action",
        choices=["build", "pack", "update-rom", "all"],
        help="build software, pack NAND payload, update payload_rom.v, or run all steps",
    )
    parser.add_argument("--toolchain-dir", default=DEFAULT_TOOLCHAIN_DIR)
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--output-dir", default=str(DEFAULT_BUILD_DIR))
    parser.add_argument("--app-name", default="app")
    parser.add_argument("--input-bin", default=None)
    parser.add_argument("--payload", default=None)
    parser.add_argument("--load-address", default=f"0x{DEFAULT_LOAD_ADDRESS:08x}")
    parser.add_argument("--entry-address", default=f"0x{DEFAULT_ENTRY_ADDRESS:08x}")
    parser.add_argument("--stack-top", default=f"0x{DEFAULT_STACK_TOP:08x}")
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    parser.add_argument("--opt", default="-O2")
    return parser


def normalize_argv(argv: Sequence[str] | None) -> List[str] | None:
    if argv is None:
        argv = sys.argv[1:]
    fixed: List[str] = []
    index = 0
    while index < len(argv):
        if argv[index] == "--opt" and index + 1 < len(argv) and argv[index + 1].startswith("-O"):
            fixed.append(f"--opt={argv[index + 1]}")
            index += 2
        else:
            fixed.append(argv[index])
            index += 1
    return fixed


def main(argv: Sequence[str] | None = None) -> int:
    parser = create_parser()
    args = parser.parse_args(normalize_argv(argv))
    try:
        paths = app_paths(args.output_dir, args.app_name)
        if args.action == "build":
            build_application(
                args.toolchain_dir,
                args.source,
                args.output_dir,
                args.app_name,
                parse_int(args.stack_top),
                args.opt,
            )
        elif args.action == "pack":
            input_bin = args.input_bin or paths["bin"]
            payload = args.payload or paths["payload"]
            make_nand_main_payload(
                input_bin,
                payload,
                parse_int(args.load_address),
                parse_int(args.entry_address),
                args.max_pages,
                paths["payload_info"],
            )
        elif args.action == "update-rom":
            payload = args.payload or paths["payload"]
            update_payload_rom(payload, args.max_pages)
        elif args.action == "all":
            paths = build_then_pack(args)
            update_payload_rom(paths["payload"], args.max_pages)
        else:
            parser.error(f"unknown action: {args.action}")
    except BuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
