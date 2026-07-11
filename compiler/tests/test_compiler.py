from pathlib import Path
import hashlib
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
from boot_image import BootImageError, build_boot_image, validate_boot_image
from check_isa import (
    IsaCheckError, check_disassembly, check_elf_bytes, decode, verify_elf_binary,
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


if __name__ == "__main__":
    unittest.main()
