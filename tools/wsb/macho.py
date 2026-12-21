"""Reads the load commands of 64-bit little-endian Mach-O files."""

import struct
from dataclasses import dataclass, field

MAGIC = b"\xcf\xfa\xed\xfe"
_ID_DYLIB = 0x0D
_DYLIBS = {0x0C, 0x18, 0x1F, 0x20, 0x23}  # load, weak, re-export, lazy, upward
_RPATH = 0x1C
_BUILD_VERSION = 0x32
_VERSION_MIN_MACOS = 0x24


@dataclass
class MachO:
    id: str | None = None
    needed: list[str] = field(default_factory=list)
    rpaths: list[str] = field(default_factory=list)
    min_os: tuple[int, int] | None = None


def is_macho(path):
    with open(path, "rb") as f:
        return f.read(4) == MAGIC


def read(path):
    result = MachO()
    with open(path, "rb") as f:
        header = f.read(32)
        if header[:4] != MAGIC:
            raise ValueError(f"not a 64-bit Mach-O file: {path}")
        count, size = struct.unpack_from("<II", header, 16)
        commands = f.read(size)
    offset = 0
    for _ in range(count):
        command, length = struct.unpack_from("<II", commands, offset)
        command &= 0x7FFFFFFF  # without the flag LC_REQ_DYLD
        if command in _DYLIBS or command in (_ID_DYLIB, _RPATH):
            start = offset + struct.unpack_from("<I", commands, offset + 8)[0]
            text = commands[start : offset + length].split(b"\0", 1)[0].decode()
            if command == _ID_DYLIB:
                result.id = text
            elif command == _RPATH:
                result.rpaths.append(text)
            else:
                result.needed.append(text)
        elif command in (_BUILD_VERSION, _VERSION_MIN_MACOS):
            at = 12 if command == _BUILD_VERSION else 8
            version = struct.unpack_from("<I", commands, offset + at)[0]
            result.min_os = (version >> 16, version >> 8 & 0xFF)
        offset += length
    return result
