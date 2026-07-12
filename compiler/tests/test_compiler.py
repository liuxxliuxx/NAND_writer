from pathlib import Path
import hashlib
import io
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib


COMPILER_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = COMPILER_DIR.parent
SCRIPTS_DIR = PROJECT_DIR / "scripts"
sys.path.insert(0, str(COMPILER_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

import build_app
import check_isa
from boot_image import BootImageError, build_boot_image, validate_boot_image
from check_isa import (
    IsaCheckError, check_disassembly, check_elf_bytes, decode, scan_disassembly,
    scan_elf_bytes, verify_elf_binary,
)
import regenerate_payload_rom


def make_elf32(text: bytes, address: int = 0x1C000000) -> bytes:
    names = b"\x00.text\x00.shstrtab\x00"
    text_offset = 52
    names_offset = text_offset + len(text)
    section_offset = (names_offset + len(names) + 3) & ~3
    ident = b"\x7fELF" + bytes([1, 1, 1, 0, 0]) + bytes(7)
    header = struct.pack(
        "<16sHHIIIIIHHHHHH",
        ident, 2, 258, 1, address, 0, section_offset, 0,
        52, 0, 0, 40, 3, 2,
    )
    padding = bytes(section_offset - names_offset - len(names))
    null_section = bytes(40)
    text_section = struct.pack(
        "<10I", 1, 1, 0x6, address, text_offset, len(text), 0, 0, 4, 0
    )
    names_section = struct.pack(
        "<10I", 7, 3, 0, 0, names_offset, len(names), 0, 0, 1, 0
    )
    return header + text + names + padding + null_section + text_section + names_section


def words(*values: int) -> bytes:
    return b"".join(struct.pack("<I", value) for value in values)


def make_elf32_with_start(
    text: bytes, address: int = 0x1C000000, start_value: int | None = None,
    start_binding: int = 1, start_section_index: int = 1, text_flags: int = 0x6,
) -> bytes:
    start_value = address if start_value is None else start_value
    symbol_names = b"\x00_start\x00"
    section_names = b"\x00.text\x00.symtab\x00.strtab\x00.shstrtab\x00"
    text_offset = 52
    symbol_offset = (text_offset + len(text) + 3) & ~3
    symbols = bytes(16) + struct.pack(
        "<IIIBBH", 1, start_value, 0, start_binding << 4, 0, start_section_index,
    )
    string_offset = symbol_offset + len(symbols)
    section_names_offset = string_offset + len(symbol_names)
    section_offset = (section_names_offset + len(section_names) + 3) & ~3
    ident = b"\x7fELF" + bytes([1, 1, 1, 0, 0]) + bytes(7)
    header = struct.pack(
        "<16sHHIIIIIHHHHHH",
        ident, 2, 258, 1, address, 0, section_offset, 0,
        52, 0, 0, 40, 5, 4,
    )
    body = bytearray(header)
    body.extend(text)
    body.extend(bytes(symbol_offset - len(body)))
    body.extend(symbols)
    body.extend(symbol_names)
    body.extend(section_names)
    body.extend(bytes(section_offset - len(body)))
    body.extend(bytes(40))
    body.extend(struct.pack(
        "<10I", section_names.index(b".text"), 1, text_flags, address,
        text_offset, len(text), 0, 0, 4, 0,
    ))
    body.extend(struct.pack(
        "<10I", section_names.index(b".symtab"), 2, 0, 0,
        symbol_offset, len(symbols), 3, 1, 4, 16,
    ))
    body.extend(struct.pack(
        "<10I", section_names.index(b".strtab"), 3, 0, 0,
        string_offset, len(symbol_names), 0, 0, 1, 0,
    ))
    body.extend(struct.pack(
        "<10I", section_names.index(b".shstrtab"), 3, 0, 0,
        section_names_offset, len(section_names), 0, 0, 1, 0,
    ))
    return bytes(body)


class ImageTests(unittest.TestCase):
    def test_header_crc_and_padding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "app.bin"
            output = root / "nand.bin"
            source.write_bytes(b"\x01\x02\x03\x04\x05")
            info = build_app.make_nand_main_payload(source, output)
            image = output.read_bytes()
            fields = struct.unpack("<8I", image[:32])
            self.assertEqual(fields, (
                build_app.BOOT_MAGIC, 1, 5, 0x1C000000, 0x1C000000,
                zlib.crc32(b"\x01\x02\x03\x04\x05") & 0xFFFFFFFF, 0, 0,
            ))
            self.assertEqual(image[32:2048], bytes([0xFF]) * (2048 - 32))
            self.assertEqual(image[2048:2053], b"\x01\x02\x03\x04\x05")
            self.assertEqual(len(image), 4096)
            self.assertEqual(info["pages"], 2)

    def test_maximum_and_oversize(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "app.bin"
            source.write_bytes(bytes(build_app.MAX_PAYLOAD_BYTES))
            info = build_app.make_nand_main_payload(source, root / "ok.bin")
            self.assertEqual(info["pages"], 64)
            source.write_bytes(bytes(build_app.MAX_PAYLOAD_BYTES + 1))
            with self.assertRaises(build_app.BuildError):
                build_app.make_nand_main_payload(source, root / "bad.bin")

    def test_validator_rejects_every_boot_contract_field(self):
        image, _info = build_boot_image(b"payload")
        corruptions = {
            "magic": (0, 0x00),
            "version": (4, 0x02),
            "length": (8, 0x00),
            "load": (12, 0x01),
            "entry": (16, 0x01),
            "crc": (20, 0x01),
            "flags": (24, 0x01),
            "reserved": (28, 0x01),
            "header padding": (32, 0x00),
            "tail padding": (2048 + len(b"payload"), 0x00),
        }
        for name, (offset, value) in corruptions.items():
            with self.subTest(name=name):
                damaged = bytearray(image)
                damaged[offset] = value
                with self.assertRaises(BootImageError):
                    validate_boot_image(bytes(damaged))
        with self.assertRaises(BootImageError):
            validate_boot_image(image + bytes([0xFF]) * 2048)
        with self.assertRaises(BootImageError):
            validate_boot_image(image[:-1])

    def test_fixed_elf_entry(self):
        valid = "Class: ELF32\nMachine: LoongArch\nEntry point address: 0x1c000000\n"
        build_app.validate_elf_header(valid)
        with self.assertRaises(build_app.BuildError):
            build_app.validate_elf_header(valid.replace("0x1c000000", "0x80000000"))

    def test_local_elf_parser_checks_class_machine_and_entry_without_readelf(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.elf"
            valid = bytearray(make_elf32(words(0x03400000)))
            path.write_bytes(valid)
            build_app.validate_elf_file_header(path)
            for name, offset, replacement in (
                ("class", 4, bytes([2])),
                ("machine", 18, struct.pack("<H", 3)),
                ("entry", 24, struct.pack("<I", 0x80000000)),
            ):
                with self.subTest(name=name):
                    damaged = bytearray(valid)
                    damaged[offset:offset + len(replacement)] = replacement
                    path.write_bytes(damaged)
                    with self.assertRaises(build_app.BuildError):
                        build_app.validate_elf_file_header(path)

    def test_all_never_updates_rom_after_build_failure(self):
        with mock.patch.object(build_app, "build_application", side_effect=build_app.BuildError("bad ISA")), \
             mock.patch.object(build_app, "make_nand_main_payload") as pack, \
             mock.patch.object(build_app, "update_payload_rom") as update:
            result = build_app.main(["all", "--source", __file__])
        self.assertEqual(result, 2)
        pack.assert_not_called()
        update.assert_not_called()

    def test_all_rejects_external_binary_override(self):
        with mock.patch.object(build_app, "build_application") as build, \
             mock.patch.object(build_app, "update_payload_rom") as update:
            result = build_app.main(["all", "--source", __file__, "--input-bin", __file__])
        self.assertEqual(result, 2)
        build.assert_not_called()
        update.assert_not_called()

    def test_all_rejects_external_payload_path(self):
        with mock.patch.object(build_app, "build_application") as build, \
             mock.patch.object(build_app, "update_payload_rom") as update:
            result = build_app.main(["all", "--source", __file__, "--payload", __file__])
        self.assertEqual(result, 2)
        build.assert_not_called()
        update.assert_not_called()

    def test_pack_never_updates_rom(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "raw.bin"
            source.write_bytes(b"abcd")
            with mock.patch.object(build_app, "update_payload_rom") as update:
                result = build_app.main([
                    "pack", "--input-bin", str(source), "--output-dir", directory,
                ])
            self.assertEqual(result, 0)
            update.assert_not_called()

    def test_pack_cannot_target_production_rom(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "raw.bin"
            source.write_bytes(b"abcd")
            with self.assertRaises(build_app.BuildError):
                build_app.make_nand_main_payload(source, build_app.PRODUCTION_ROM)


class IsaTests(unittest.TestCase):
    def test_check_isa_result_json_cannot_alias_production_rom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            elf = root / "app.elf"
            elf.write_bytes(make_elf32(words(0x03400000)))
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"PRODUCTION ROM")
            meta.write_bytes(b"PRODUCTION META")
            before = hashlib.sha256(rom.read_bytes()).digest()
            with mock.patch.object(check_isa, "PRODUCTION_ROM", rom), \
                 mock.patch.object(check_isa, "PRODUCTION_META", meta), \
                 mock.patch.object(sys, "argv", [
                     "check_isa.py", str(elf), "--result-json", str(rom),
                 ]):
                code = check_isa.main()
            self.assertEqual(code, 2)
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

    def test_check_isa_result_json_cannot_overwrite_input_elf(self):
        with tempfile.TemporaryDirectory() as directory:
            elf = Path(directory) / "app.elf"
            elf.write_bytes(make_elf32(words(0x03400000)))
            before = elf.read_bytes()
            with mock.patch.object(sys, "argv", [
                "check_isa.py", str(elf), "--result-json", str(elf),
            ]):
                code = check_isa.main()
            self.assertEqual(code, 2)
            self.assertEqual(elf.read_bytes(), before)

    def test_supported_words(self):
        text = """
1c000000: 15039fe3 lu12i.w $r3,0x1cfff
1c000004: 02800484 addi.w $r4,$r4,1
1c000008: 29800085 st.w $r5,$r4,0
1c00000c: 4c000020 jirl $r0,$r1,0
"""
        self.assertEqual(check_disassembly(text), 4)
        elf = make_elf32(words(0x15039FE3, 0x02800484, 0x29800085, 0x4C000020))
        self.assertEqual(check_elf_bytes(elf, text), 4)

    def test_raw_elf_rejects_word_omitted_by_disassembly(self):
        elf = make_elf32(words(0x03400000, 0x01800000))
        disassembly = "1c000000: 03400000 andi $r0,$r0,0\n"
        with self.assertRaises(IsaCheckError) as caught:
            check_elf_bytes(elf, disassembly)
        self.assertIn("0x1c000004", str(caught.exception))
        self.assertIn("0x01800000", str(caught.exception))
        self.assertIn("objdump 未输出", str(caught.exception))

    def test_rejects_unaligned_executable_section(self):
        with self.assertRaises(IsaCheckError):
            check_elf_bytes(make_elf32(words(0x03400000), 0x1C000002))
        with self.assertRaises(IsaCheckError):
            check_elf_bytes(make_elf32(words(0x03400000) + b"\x00"))

    def test_reject_bstrpick(self):
        with self.assertRaises(IsaCheckError) as caught:
            check_disassembly("1c000100: 01c00000 bstrpick.w $r0,$r0,0,0\n")
        self.assertIn("0x1c000100", str(caught.exception))
        self.assertIn("0x01c00000", str(caught.exception))
        self.assertIn("bstrpick.w", str(caught.exception))

    def test_rodata_is_not_scanned(self):
        elf = bytearray(make_elf32(words(0x03400000)))
        self.assertEqual(check_elf_bytes(bytes(elf)), 1)
        self.assertIsNone(decode(0x01800000))

    def test_binary_must_match_elf_allocated_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            elf_path = Path(directory) / "app.elf"
            elf_path.write_bytes(make_elf32(words(0x03400000)))
            verify_elf_binary(elf_path, words(0x03400000), 0x1C000000)
            with self.assertRaises(IsaCheckError):
                verify_elf_binary(elf_path, words(0x02800484), 0x1C000000)

    def test_final_isa_scan_rejects_wrong_elf_entry(self):
        elf = bytearray(make_elf32(words(0x03400000)))
        struct.pack_into("<I", elf, 24, 0x80000000)
        with self.assertRaises(IsaCheckError) as caught:
            check_elf_bytes(bytes(elf))
        self.assertIn("e_entry=0x80000000", str(caught.exception))

    def test_final_elf_scan_rejects_tls_sections(self):
        elf = bytearray(make_elf32(words(0x03400000)))
        section_offset = struct.unpack_from("<I", elf, 32)[0]
        text_flags_offset = section_offset + 40 + 8
        struct.pack_into("<I", elf, text_flags_offset, 0x6 | 0x400)
        with self.assertRaises(IsaCheckError) as caught:
            check_elf_bytes(bytes(elf))
        self.assertIn("未初始化 $tp", str(caught.exception))

    def test_structured_scan_reports_source_bytes_and_reason(self):
        disassembly = """
C:\\work\\main.S:12
1c000000: 03400000 nop
C:\\work\\main.S:13
1c000004: 01c00000 bstrpick.w $r0,$r0,0,0
"""
        result = scan_elf_bytes(
            make_elf32(words(0x03400000, 0x01C00000)), disassembly,
        )
        self.assertFalse(result.ok)
        first, second = result.instruction_dicts()
        self.assertEqual(first["bytes"], "00 00 40 03")
        self.assertEqual(first["source"], r"C:\work\main.S")
        self.assertEqual(second["line"], 13)
        self.assertFalse(second["supported"])
        diagnostic = result.diagnostic_dicts()[0]
        self.assertEqual(diagnostic["address"], "0x1c000004")
        self.assertIn("完整执行语义", diagnostic["reason"])

    def test_disassembly_scanner_accepts_spaced_little_endian_bytes(self):
        result = scan_disassembly("1c000000: 00 00 40 03 nop\n")
        self.assertTrue(result.ok)
        self.assertEqual(result.instructions[0].machine, 0x03400000)


class FakeToolchain:
    def __init__(self, primary_source: Path, machine_words=(0x03400000, 0x4C000020)):
        self.primary_source = primary_source
        self.machine_words = machine_words
        self.calls = []

    @staticmethod
    def local_path(value: str) -> Path:
        return build_app.normalize_windows_path(value)

    def __call__(self, _toolchain, suffix, args, label, echo=True):
        args = list(args)
        self.calls.append((suffix, args, label, echo))
        if "-c" in args:
            output = self.local_path(args[args.index("-o") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(make_elf32(words(0x03400000)))
            return ""
        if suffix in ("gcc", "g++") and "-o" in args:
            output = self.local_path(args[args.index("-o") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(make_elf32_with_start(words(*self.machine_words)))
            for argument in args:
                if argument.startswith("-Wl,-Map,"):
                    self.local_path(argument.split(",", 2)[2]).write_text("map\n", encoding="utf-8")
            return ""
        if suffix == "objdump":
            source = build_app.windows_to_wsl_path(self.primary_source)
            return (
                f"{source}:1\n1c000000: 03400000 nop\n"
                f"{source}:2\n1c000004: 4c000020 jirl $r0,$r1,0\n"
            )
        if suffix == "objcopy":
            self.local_path(args[-1]).write_bytes(words(*self.machine_words))
            return ""
        if suffix == "size":
            return "text data bss dec hex filename\n8 0 0 8 8 app.elf\n"
        raise AssertionError(f"unexpected tool call: {suffix} {args}")


class BackendLanguageTests(unittest.TestCase):
    @staticmethod
    def make_all_products(root: Path) -> build_app.BuildProducts:
        root.mkdir(parents=True, exist_ok=True)
        paths = {}
        for key, name in (
            ("elf", "app.elf"), ("bin", "app.bin"), ("map", "app.map"),
            ("dis", "app.dis"), ("size", "app.size.txt"),
            ("payload", "app_nand_main.bin"),
            ("payload_info", "app_nand_main.txt"),
        ):
            path = root / name
            path.write_bytes(b"artifact")
            paths[key] = path
        return build_app.BuildProducts(paths, language="cpp")

    def test_linked_elf_requires_one_global_start_at_load_address(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            elf = root / "app.elf"
            elf.write_bytes(make_elf32_with_start(words(0x03400000)))
            build_app.validate_global_start_symbol(elf)

            elf.write_bytes(make_elf32(words(0x03400000)))
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_global_start_symbol(elf)
            self.assertIn("实际找到 0 个", str(caught.exception))

            elf.write_bytes(make_elf32_with_start(
                words(0x03400000), start_value=0x1C000004,
            ))
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_global_start_symbol(elf)
            self.assertIn("可执行节地址范围", str(caught.exception))

            elf.write_bytes(make_elf32_with_start(
                words(0x03400000), start_binding=2,
            ))
            with self.assertRaises(build_app.BuildError):
                build_app.validate_global_start_symbol(elf)

            elf.write_bytes(make_elf32_with_start(
                words(0x03400000), start_section_index=0xFFF1,
            ))
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_global_start_symbol(elf)
            self.assertIn("ABS/COMMON", str(caught.exception))

            elf.write_bytes(make_elf32_with_start(
                words(0x03400000), text_flags=0x2,
            ))
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_global_start_symbol(elf)
            self.assertIn("EXECINSTR", str(caught.exception))

    def test_if_zero_can_fool_source_hint_but_not_linked_symbol_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "hidden.S"
            source.write_text(
                ".globl _start\n#if 0\n_start:\n#endif\nmain:\n  nop\n",
                encoding="utf-8",
            )
            units = build_app.classify_sources([source], "asm")
            build_app.validate_start_definition(units, True)
            elf = root / "hidden.elf"
            elf.write_bytes(make_elf32(words(0x03400000)))
            with self.assertRaises(build_app.BuildError):
                build_app.validate_global_start_symbol(elf)

    def test_run_command_safely_writes_replacement_character_to_cp936(self):
        buffer = io.BytesIO()
        stream = io.TextIOWrapper(buffer, encoding="cp936", errors="strict")
        completed = mock.Mock(returncode=0, stdout="WSL warning: \ufffd\n")
        with mock.patch.object(build_app.subprocess, "run", return_value=completed), \
             mock.patch.object(build_app.sys, "stdout", stream):
            build_app.run_command(["tool"], "test")
            stream.flush()
        self.assertIn("?", buffer.getvalue().decode("cp936"))

    def test_windows_subprocesses_are_created_without_visible_console(self):
        completed = mock.Mock(returncode=0, stdout="")
        startupinfo = mock.Mock(dwFlags=0, wShowWindow=None)
        with mock.patch.object(build_app.os, "name", "nt"), \
             mock.patch.object(build_app.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             mock.patch.object(build_app.subprocess, "STARTF_USESHOWWINDOW", 0x1, create=True), \
             mock.patch.object(build_app.subprocess, "SW_HIDE", 0, create=True), \
             mock.patch.object(build_app.subprocess, "STARTUPINFO", return_value=startupinfo, create=True), \
             mock.patch.object(build_app.subprocess, "run", return_value=completed) as runner:
            build_app.run_command(["wsl", "tool"], "hidden")
        kwargs = runner.call_args.kwargs
        self.assertEqual(kwargs["creationflags"], 0x08000000)
        self.assertIs(kwargs["startupinfo"], startupinfo)
        self.assertEqual(startupinfo.dwFlags & 0x1, 0x1)
        self.assertEqual(startupinfo.wShowWindow, 0)

    def test_non_windows_subprocess_options_remain_empty(self):
        with mock.patch.object(build_app.os, "name", "posix"):
            self.assertEqual(build_app._hidden_subprocess_options(), {})

    def test_stdio_entry_reconfigures_cp936_to_utf8_replace(self):
        out_buffer = io.BytesIO()
        err_buffer = io.BytesIO()
        stdout = io.TextIOWrapper(out_buffer, encoding="cp936", errors="strict")
        stderr = io.TextIOWrapper(err_buffer, encoding="cp936", errors="strict")
        with mock.patch.object(build_app.sys, "stdout", stdout), \
             mock.patch.object(build_app.sys, "stderr", stderr):
            build_app._configure_standard_streams()
            self.assertEqual(stdout.encoding.lower().replace("-", ""), "utf8")
            self.assertEqual(stderr.encoding.lower().replace("-", ""), "utf8")
            self.assertEqual(stdout.errors, "replace")
            stdout.write("\ufffd")
            stdout.flush()

    def test_assembly_start_must_be_single_and_global(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = root / "missing.S"
            missing.write_text("main:\n  nop\n", encoding="utf-8")
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_start_definition(
                    build_app.classify_sources([missing], "asm"), True,
                )
            self.assertIn("缺少 _start", str(caught.exception))

            local = root / "local.S"
            local.write_text("_start:\n  nop\n", encoding="utf-8")
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_start_definition(
                    build_app.classify_sources([local], "asm"), True,
                )
            self.assertIn(".globl", str(caught.exception))

            inline = root / "inline.S"
            inline.write_text(".globl main, _start\n_start: nop\n", encoding="utf-8")
            build_app.validate_start_definition(
                build_app.classify_sources([inline], "asm"), True,
            )

            first = root / "first.S"
            second = root / "second.S"
            first.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            second.write_text(".global _start\n_start:\n  nop\n", encoding="utf-8")
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_start_definition(
                    build_app.classify_sources([first, second], "asm"), True,
                )
            self.assertIn("2 个", str(caught.exception))
            self.assertEqual(len(caught.exception.diagnostics), 2)

    def test_compile_mode_rejects_user_start_in_additional_assembly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            main = root / "main.c"
            extra = root / "extra.S"
            main.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            extra.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            units = build_app.classify_sources([main, extra], "c")
            with self.assertRaises(build_app.BuildError) as caught:
                build_app.validate_start_definition(units, False)
            self.assertIn("crt0.S", str(caught.exception))

    def test_source_classification_and_cxx_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            c_source = root / "main.c"
            cpp_source = root / "helper.cpp"
            asm_source = root / "start.S"
            for path in (c_source, cpp_source, asm_source):
                path.write_text("\n", encoding="utf-8")
            units = build_app.classify_sources([c_source, cpp_source, asm_source])
            self.assertEqual([unit.language for unit in units], ["c", "cpp", "asm"])
            driver, args = build_app._compile_args(
                units[1], root / "helper.o", [root], "-O2",
            )
            self.assertEqual(driver, "g++")
            for flag in (
                "-std=c++17", "-nostdinc++", "-fno-exceptions", "-fno-rtti",
                "-fno-threadsafe-statics", "-fno-use-cxa-atexit",
            ):
                self.assertIn(flag, args)

    def test_mixed_build_compiles_each_language_and_links_with_gxx(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            main_source = root / "main.c"
            helper_source = root / "helper.cpp"
            main_source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            helper_source.write_text("int helper() { return 1; }\n", encoding="utf-8")
            fake = FakeToolchain(main_source)
            with mock.patch.object(build_app, "run_tool", side_effect=fake):
                products = build_app.build_application(
                    "toolchain", [main_source, helper_source], root / "out", "mixed",
                )
            source_drivers = {}
            for suffix, args, _label, _echo in fake.calls:
                if "-c" in args:
                    source_drivers[Path(args[args.index("-c") + 1]).name] = (suffix, args)
            self.assertEqual(source_drivers["main.c"][0], "gcc")
            self.assertEqual(source_drivers["helper.cpp"][0], "g++")
            link_calls = [call for call in fake.calls if call[0] == "g++" and "-nostdlib" in call[1]]
            self.assertEqual(len(link_calls), 1)
            self.assertTrue(products["elf"].is_file())
            self.assertTrue(products["bin"].is_file())
            self.assertNotIn("payload", products)
            self.assertNotIn("payload_info", products)
            artifacts = build_app._products_result("build", "auto", products, "ok")["artifacts"]
            self.assertNotIn("payload", artifacts)
            self.assertNotIn("payload_info", artifacts)

    def test_assembly_preview_has_visible_start_and_no_crt_or_objcopy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "program.S"
            source.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            fake = FakeToolchain(source)
            with mock.patch.object(build_app, "SDK_CACHE_ROOT", root / "cache"), \
                 mock.patch.object(build_app, "run_tool", side_effect=fake):
                products = build_app.preview_application(
                    "toolchain", [source], language="asm",
                )
            compiled_sources = [
                args[args.index("-c") + 1]
                for _suffix, args, _label, _echo in fake.calls if "-c" in args
            ]
            self.assertFalse(any(path.replace("\\", "/").endswith("/crt0.S") for path in compiled_sources))
            self.assertTrue(any(path.replace("\\", "/").endswith("/board.c") for path in compiled_sources))
            self.assertFalse(any(suffix == "objcopy" for suffix, _args, _label, _echo in fake.calls))
            self.assertEqual(dict(products), {})
            self.assertIn("0x1c000000", products.current_source_disassembly())

    def test_preview_reuses_checked_sdk_object_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "program.S"
            source.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            fake = FakeToolchain(source)
            with mock.patch.object(build_app, "SDK_CACHE_ROOT", root / "cache"), \
                 mock.patch.object(build_app, "run_tool", side_effect=fake):
                build_app.preview_application("toolchain", [source], language="asm")
                first_sdk_compiles = len([
                    1 for _suffix, args, _label, _echo in fake.calls
                    if "-c" in args and any(name in args[args.index("-c") + 1] for name in (
                        "board.c", "mini_libc.c", "cpp_runtime.c",
                    ))
                ])
                build_app.preview_application("toolchain", [source], language="asm")
                total_sdk_compiles = len([
                    1 for _suffix, args, _label, _echo in fake.calls
                    if "-c" in args and any(name in args[args.index("-c") + 1] for name in (
                        "board.c", "mini_libc.c", "cpp_runtime.c",
                    ))
                ])
            self.assertEqual(first_sdk_compiles, 3)
            self.assertEqual(total_sdk_compiles, first_sdk_compiles)

    def test_failed_build_preserves_existing_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "main.c"
            source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            output = root / "out"
            output.mkdir()
            old_elf = output / "app.elf"
            old_elf.write_bytes(b"old elf")
            with mock.patch.object(
                build_app, "run_tool", side_effect=build_app.BuildError("compiler error"),
            ):
                with self.assertRaises(build_app.BuildError):
                    build_app.build_application("toolchain", [source], output)
            self.assertEqual(old_elf.read_bytes(), b"old elf")
            self.assertFalse((output / "app.bin").exists())

    def test_preview_result_json_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "main.S"
            source.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            result_path = root / "result.json"
            fake = FakeToolchain(source)
            with mock.patch.object(build_app, "SDK_CACHE_ROOT", root / "cache"), \
                 mock.patch.object(build_app, "run_tool", side_effect=fake):
                code = build_app.main([
                    "preview", "--source", str(source), "--language", "asm",
                    "--result-json", str(result_path),
                ])
            self.assertEqual(code, 0)
            result = __import__("json").loads(result_path.read_text(encoding="utf-8"))
            self.assertEqual(result["schema_version"], 1)
            self.assertTrue(result["ok"])
            self.assertEqual(result["command"], "preview")
            self.assertEqual(Path(result["primary_source"]), source.resolve())
            self.assertEqual(result["artifacts"], {})
            self.assertEqual(result["instructions"][0]["bytes"], "00 00 40 03")
            self.assertIn("current_source", result["disassembly"])
            self.assertIn("full_image", result["disassembly"])

    def test_preview_success_and_isa_failure_never_touch_production_rom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "main.S"
            source.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"PRODUCTION ROM")
            meta.write_bytes(b"PRODUCTION META")
            before = hashlib.sha256(rom.read_bytes()).digest()
            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta), \
                 mock.patch.object(build_app, "SDK_CACHE_ROOT", root / "cache"), \
                 mock.patch.object(build_app, "run_tool", side_effect=FakeToolchain(source)):
                build_app.preview_application("toolchain", [source], language="asm")
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

            unsupported = FakeToolchain(source, machine_words=(0x01800000,))
            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta), \
                 mock.patch.object(build_app, "SDK_CACHE_ROOT", root / "cache2"), \
                 mock.patch.object(build_app, "run_tool", side_effect=unsupported):
                with self.assertRaises(build_app.BuildError):
                    build_app.preview_application("toolchain", [source], language="asm")
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

    def test_result_json_cannot_alias_production_rom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"PRODUCTION ROM")
            meta.write_bytes(b"PRODUCTION META")
            before = hashlib.sha256(rom.read_bytes()).digest()
            products = build_app.BuildProducts({}, language="asm")
            for preview in (
                mock.Mock(return_value=products),
                mock.Mock(side_effect=build_app.BuildError("preview failed")),
            ):
                with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                     mock.patch.object(build_app, "PRODUCTION_META", meta), \
                     mock.patch.object(build_app, "preview_application", preview):
                    code = build_app.main([
                        "preview", "--source", __file__, "--language", "asm",
                        "--result-json", str(rom),
                    ])
                self.assertEqual(code, 2)
                self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)
                preview.assert_not_called()

            build = mock.Mock()
            update = mock.Mock()
            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta), \
                 mock.patch.object(build_app, "build_application", build), \
                 mock.patch.object(build_app, "update_payload_rom", update):
                code = build_app.main([
                    "all", "--source", __file__, "--language", "cpp",
                    "--result-json", str(rom),
                ])
            self.assertEqual(code, 2)
            build.assert_not_called()
            update.assert_not_called()
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

    def test_result_json_cannot_overwrite_source_or_build_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "main.S"
            source.write_text(".globl _start\n_start:\n  nop\n", encoding="utf-8")
            original = source.read_bytes()
            preview = mock.Mock()
            with mock.patch.object(build_app, "preview_application", preview):
                code = build_app.main([
                    "preview", "--source", str(source), "--language", "asm",
                    "--result-json", str(source),
                ])
            self.assertEqual(code, 2)
            preview.assert_not_called()
            self.assertEqual(source.read_bytes(), original)

            output = root / "out"
            artifact = output / "app.elf"
            build = mock.Mock()
            with mock.patch.object(build_app, "build_application", build):
                code = build_app.main([
                    "build", "--source", str(source), "--language", "asm",
                    "--output-dir", str(output), "--result-json", str(artifact),
                ])
            self.assertEqual(code, 2)
            build.assert_not_called()
            self.assertFalse(artifact.exists())

            default_binary = output / "app.bin"
            pack = mock.Mock()
            with mock.patch.object(build_app, "make_nand_main_payload", pack):
                code = build_app.main([
                    "pack", "--output-dir", str(output),
                    "--result-json", str(default_binary),
                ])
            self.assertEqual(code, 2)
            pack.assert_not_called()
            self.assertFalse(default_binary.exists())

    def test_malformed_cli_never_trusts_raw_result_json_path(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.c"
            source.write_bytes(b"int main(void) { return 0; }\n")
            before = source.read_bytes()
            with mock.patch.object(build_app.sys, "stderr", io.StringIO()):
                code = build_app.main([
                    "not-an-action", "--result-json", str(source),
                ])
            self.assertEqual(code, 2)
            self.assertEqual(source.read_bytes(), before)

    def test_build_rejects_aliasing_output_artifacts_before_compilation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "main.c"
            source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
            output = root / "out"
            output.mkdir()
            elf = output / "app.elf"
            binary = output / "app.bin"
            elf.write_bytes(b"existing")
            try:
                os.link(elf, binary)
            except OSError as exc:
                self.skipTest(f"hard links unavailable: {exc}")
            compiler = mock.Mock()
            with mock.patch.object(build_app, "run_tool", compiler):
                with self.assertRaises(build_app.BuildError):
                    build_app.build_application("toolchain", [source], output)
            compiler.assert_not_called()

    def test_pack_rejects_hardlink_alias_of_production_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "app.bin"
            raw.write_bytes(b"abcd")
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"PRODUCTION ROM")
            meta.write_bytes(b"PRODUCTION META")
            payload_alias = root / "payload_alias.bin"
            info_alias = root / "info_alias.txt"
            try:
                os.link(rom, payload_alias)
                os.link(meta, info_alias)
            except OSError as exc:
                self.skipTest(f"hard links unavailable: {exc}")
            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta):
                with self.assertRaises(build_app.BuildError):
                    build_app.make_nand_main_payload(raw, payload_alias)
                with self.assertRaises(build_app.BuildError):
                    build_app.make_nand_main_payload(raw, root / "safe.bin", info_alias)
            self.assertEqual(rom.read_bytes(), b"PRODUCTION ROM")
            self.assertEqual(meta.read_bytes(), b"PRODUCTION META")

    def test_error_result_json_is_written_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            result_path = Path(directory) / "result.json"
            diagnostic = {
                "severity": "error", "stage": "compile", "address": None,
                "machine": None, "mnemonic": None, "source": "bad.cpp", "line": 3,
                "reason": "exceptions disabled",
            }
            with mock.patch.object(
                build_app, "preview_application",
                side_effect=build_app.BuildError("C++ compile failed", [diagnostic]),
            ):
                code = build_app.main([
                    "preview", "--source", __file__, "--language", "cpp",
                    "--result-json", str(result_path),
                ])
            self.assertEqual(code, 2)
            result = __import__("json").loads(result_path.read_text(encoding="utf-8"))
            self.assertFalse(result["ok"])
            self.assertEqual(Path(result["primary_source"]), Path(__file__).resolve())
            self.assertEqual(result["diagnostics"][0]["line"], 3)
            self.assertEqual(list(result_path.parent.glob("result.json.*.tmp")), [])

    def test_failed_result_without_structured_diagnostics_gets_generic_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "main.S"
            source.write_text(".globl _start\n_start:\n nop\n", encoding="utf-8")
            result_path = root / "result.json"
            with mock.patch.object(
                build_app, "preview_application",
                side_effect=build_app.BuildError("ELF layout rejected"),
            ):
                code = build_app.main([
                    "preview", "--source", str(source), "--language", "auto",
                    "--result-json", str(result_path),
                ])
            self.assertEqual(code, 2)
            result = __import__("json").loads(result_path.read_text(encoding="utf-8"))
            self.assertEqual(result["language"], "asm")
            self.assertEqual(result["diagnostics"][0]["severity"], "error")
            self.assertIn("ELF layout", result["diagnostics"][0]["reason"])

    def test_compiler_note_is_normalized_to_editor_info_severity(self):
        diagnostics = build_app._diagnostics_from_output(
            "/tmp/main.c:7:3: note: expanded from macro", "compile",
        )
        self.assertEqual(diagnostics[0]["severity"], "info")

    def test_all_precommits_success_json_and_rom_is_last_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"OLD ROM")
            meta.write_bytes(b"OLD META")
            products = self.make_all_products(root / "products")
            result_path = root / "result.json"
            events = []

            def write_json(_path, payload):
                self.assertTrue(payload["ok"])
                self.assertEqual(rom.read_bytes(), b"OLD ROM")
                events.append("json")

            def commit_rom(*_args, **_kwargs):
                self.assertEqual(events, ["json"])
                rom.write_bytes(b"NEW ROM")
                events.append("rom")

            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta), \
                 mock.patch.object(build_app, "build_application", return_value=products), \
                 mock.patch.object(build_app, "_atomic_json", side_effect=write_json) as json_writer, \
                 mock.patch.object(build_app, "update_payload_rom", side_effect=commit_rom):
                code = build_app.main([
                    "all", "--source", __file__, "--language", "cpp",
                    "--output-dir", str(root / "out"),
                    "--result-json", str(result_path),
                ])
            self.assertEqual(code, 0)
            self.assertEqual(events, ["json", "rom"])
            self.assertEqual(json_writer.call_count, 1)

    def test_all_json_failure_happens_before_rom_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"OLD ROM")
            meta.write_bytes(b"OLD META")
            products = self.make_all_products(root / "products")
            update = mock.Mock()
            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta), \
                 mock.patch.object(build_app, "build_application", return_value=products), \
                 mock.patch.object(build_app, "_atomic_json", side_effect=OSError("json disk full")), \
                 mock.patch.object(build_app, "update_payload_rom", update):
                code = build_app.main([
                    "all", "--source", __file__, "--language", "cpp",
                    "--output-dir", str(root / "out"),
                    "--result-json", str(root / "result.json"),
                ])
            self.assertEqual(code, 2)
            update.assert_not_called()
            self.assertEqual(rom.read_bytes(), b"OLD ROM")

    def test_all_commit_failure_rewrites_precommitted_json_as_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rom = root / "payload_rom.v"
            meta = root / "payload_meta.txt"
            rom.write_bytes(b"OLD ROM")
            meta.write_bytes(b"OLD META")
            products = self.make_all_products(root / "products")
            result_path = root / "result.json"
            with mock.patch.object(build_app, "PRODUCTION_ROM", rom), \
                 mock.patch.object(build_app, "PRODUCTION_META", meta), \
                 mock.patch.object(build_app, "build_application", return_value=products), \
                 mock.patch.object(
                     build_app, "update_payload_rom",
                     side_effect=build_app.BuildError("ROM commit failed"),
                 ):
                code = build_app.main([
                    "all", "--source", __file__, "--language", "cpp",
                    "--output-dir", str(root / "out"),
                    "--result-json", str(result_path),
                ])
            self.assertEqual(code, 2)
            self.assertEqual(rom.read_bytes(), b"OLD ROM")
            result = __import__("json").loads(result_path.read_text(encoding="utf-8"))
            self.assertFalse(result["ok"])
            self.assertIn("ROM commit failed", result["message"])


class AtomicRomTests(unittest.TestCase):
    def prepare(self, root: Path):
        binary = words(0x03400000, 0x4C000020)
        image, _info = build_boot_image(binary)
        image_path = root / "image.bin"
        binary_path = root / "app.bin"
        elf_path = root / "app.elf"
        image_path.write_bytes(image)
        binary_path.write_bytes(binary)
        elf_path.write_bytes(make_elf32(binary))
        output = root / "NAND_writer.srcs" / "sources_1" / "new"
        output.mkdir(parents=True)
        rom = output / "payload_rom.v"
        meta = output / "payload_meta.txt"
        rom.write_bytes(b"ORIGINAL ROM")
        meta.write_bytes(b"ORIGINAL META")
        return image_path, binary_path, elf_path, rom, meta

    def test_invalid_image_leaves_rom_hash_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, binary, elf, rom, _meta = self.prepare(root)
            damaged = bytearray(image.read_bytes())
            damaged[20] ^= 1
            image.write_bytes(damaged)
            before = hashlib.sha256(rom.read_bytes()).digest()
            with self.assertRaises(BootImageError):
                regenerate_payload_rom.regenerate_verified_payload(
                    image, elf, binary, project_dir=root,
                )
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

    def test_wrong_elf_entry_is_rechecked_before_rom_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, binary, elf, rom, _meta = self.prepare(root)
            damaged = bytearray(elf.read_bytes())
            struct.pack_into("<I", damaged, 24, 0x80000000)
            elf.write_bytes(damaged)
            before = hashlib.sha256(rom.read_bytes()).digest()
            with self.assertRaises(IsaCheckError):
                regenerate_payload_rom.regenerate_verified_payload(
                    image, elf, binary, project_dir=root,
                )
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

    def test_metadata_failure_happens_before_rom_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, binary, elf, rom, _meta = self.prepare(root)
            before = hashlib.sha256(rom.read_bytes()).digest()
            with mock.patch.object(regenerate_payload_rom.os, "replace", side_effect=OSError("meta fail")):
                with self.assertRaises(OSError):
                    regenerate_payload_rom.regenerate_verified_payload(
                        image, elf, binary, project_dir=root,
                    )
            self.assertEqual(hashlib.sha256(rom.read_bytes()).digest(), before)

    def test_rom_is_the_last_atomic_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, binary, elf, _rom, _meta = self.prepare(root)
            replacements = []
            real_replace = os.replace

            def record_replace(source, destination):
                replacements.append(Path(destination).name)
                real_replace(source, destination)

            with mock.patch.object(regenerate_payload_rom.os, "replace", side_effect=record_replace):
                regenerate_payload_rom.regenerate_verified_payload(
                    image, elf, binary, project_dir=root,
                )
            self.assertEqual(replacements, ["payload_meta.txt", "payload_rom.v"])

    def test_closed_stdout_after_commit_does_not_report_rom_failure(self):
        class ClosedStdout:
            def write(self, _text):
                raise BrokenPipeError("reader closed")

            def flush(self):
                raise BrokenPipeError("reader closed")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, binary, elf, rom, _meta = self.prepare(root)
            before = hashlib.sha256(rom.read_bytes()).digest()
            with mock.patch.object(regenerate_payload_rom.sys, "stdout", ClosedStdout()):
                regenerate_payload_rom.regenerate_verified_payload(
                    image, elf, binary, project_dir=root,
                )
            self.assertNotEqual(hashlib.sha256(rom.read_bytes()).digest(), before)
            self.assertIn(b"module payload_rom", rom.read_bytes())


if __name__ == "__main__":
    unittest.main()
