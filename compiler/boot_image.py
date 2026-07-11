"""NAND Boot v1 image construction and validation."""

from __future__ import annotations

import struct
import zlib


BOOT_MAGIC = 0x4E424F54
BOOT_VERSION = 1
PAGE_BYTES = 2048
LOAD_ADDRESS = 0x1C000000
ENTRY_ADDRESS = LOAD_ADDRESS
MAX_PAGES = 64
MAX_PAYLOAD_BYTES = (MAX_PAGES - 1) * PAGE_BYTES
HEADER_BYTES = 32


class BootImageError(ValueError):
    pass


def build_boot_image(payload: bytes, max_pages: int = MAX_PAGES) -> tuple[bytes, dict[str, int]]:
    if not payload:
        raise BootImageError("程序二进制为空")
    if max_pages < 2 or max_pages > MAX_PAGES:
        raise BootImageError(f"最大页数必须在 2..{MAX_PAGES} 之间")
    max_payload = (max_pages - 1) * PAGE_BYTES
    if len(payload) > max_payload:
        raise BootImageError(
            f"程序为 {len(payload)} 字节，最大允许 {max_payload} 字节"
            f"（{max_pages - 1} 个数据页）"
        )

    crc = zlib.crc32(payload) & 0xFFFFFFFF
    header = struct.pack(
        "<8I", BOOT_MAGIC, BOOT_VERSION, len(payload), LOAD_ADDRESS,
        ENTRY_ADDRESS, crc, 0, 0,
    )
    pages = 1 + (len(payload) + PAGE_BYTES - 1) // PAGE_BYTES
    image = header + bytes([0xFF]) * (PAGE_BYTES - HEADER_BYTES) + payload
    image += bytes([0xFF]) * (pages * PAGE_BYTES - len(image))
    info = validate_boot_image(image, max_pages)
    return image, info


def validate_boot_image(image: bytes, max_pages: int = MAX_PAGES) -> dict[str, int]:
    if max_pages < 2 or max_pages > MAX_PAGES:
        raise BootImageError(f"最大页数必须在 2..{MAX_PAGES} 之间")
    if len(image) < 2 * PAGE_BYTES:
        raise BootImageError("Boot v1 镜像至少需要 1 个头部页和 1 个数据页")
    if len(image) > max_pages * PAGE_BYTES:
        raise BootImageError(
            f"镜像为 {len(image)} 字节，超过 {max_pages * PAGE_BYTES} 字节限制"
        )
    if len(image) % PAGE_BYTES:
        raise BootImageError(f"镜像长度 {len(image)} 不是 {PAGE_BYTES} 字节页的整数倍")

    magic, version, payload_bytes, load, entry, crc, flags, reserved = struct.unpack(
        "<8I", image[:HEADER_BYTES]
    )
    expected = (
        ("magic", magic, BOOT_MAGIC),
        ("version", version, BOOT_VERSION),
        ("load", load, LOAD_ADDRESS),
        ("entry", entry, ENTRY_ADDRESS),
        ("flags", flags, 0),
        ("reserved", reserved, 0),
    )
    for name, actual, required in expected:
        if actual != required:
            raise BootImageError(
                f"Boot v1 {name}=0x{actual:08x}，必须为 0x{required:08x}"
            )

    max_payload = (max_pages - 1) * PAGE_BYTES
    if payload_bytes == 0 or payload_bytes > max_payload:
        raise BootImageError(
            f"Boot v1 payload_bytes={payload_bytes}，有效范围为 1..{max_payload}"
        )
    expected_pages = 1 + (payload_bytes + PAGE_BYTES - 1) // PAGE_BYTES
    expected_bytes = expected_pages * PAGE_BYTES
    if len(image) != expected_bytes:
        raise BootImageError(
            f"镜像长度为 {len(image)} 字节，payload_bytes={payload_bytes} 时必须为 "
            f"{expected_bytes} 字节"
        )
    if any(byte != 0xFF for byte in image[HEADER_BYTES:PAGE_BYTES]):
        raise BootImageError("Boot v1 头部页 0x20..0x7ff 必须全部填充 0xff")

    payload = image[PAGE_BYTES:PAGE_BYTES + payload_bytes]
    if any(byte != 0xFF for byte in image[PAGE_BYTES + payload_bytes:]):
        raise BootImageError("Boot v1 payload 末尾到页边界必须全部填充 0xff")
    actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
    if actual_crc != crc:
        raise BootImageError(
            f"Boot v1 CRC32=0x{crc:08x}，实际 payload CRC32=0x{actual_crc:08x}"
        )

    return {
        "payload_bytes": payload_bytes,
        "pages": expected_pages,
        "load_address": load,
        "entry_address": entry,
        "crc32": crc,
        "flags": flags,
        "reserved": reserved,
    }
