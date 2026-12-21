"""Finds the version of the Visual C++ runtime that Windows programs need."""

import struct
import zipfile


def linker(data):
    """The version of the linker that made the file, and if the file uses the
    shared C++ runtime."""
    if data[:2] != b"MZ":
        return (0, 0), False
    header = struct.unpack_from("<I", data, 0x3C)[0]
    if data[header : header + 4] != b"PE\0\0":
        return (0, 0), False
    major, minor = data[header + 26], data[header + 27]
    return (major, minor), b"vcruntime140" in data.lower()


def requires(*archives):
    """The `requires` list of a build (D-108). A program needs a runtime that is
    not older than the linker that made it."""
    versions = set()
    for path in archives:
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.lower().endswith((".exe", ".dll", ".so")):
                    version, shared = linker(archive.read(name))
                    if shared and version[0] == 14:
                        versions.add(version)
    if not versions:
        return []
    major, minor = max(versions)
    return [{"id": "vcredist-x64", "min_version": f"{major}.{minor}"}]
