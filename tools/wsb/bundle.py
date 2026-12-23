"""Collects programs and the libraries that they need in one folder.

The result has the programs in `bin/` and `sbin/`, extensions or modules in
their own folder, and all libraries in `lib/`. Each file finds its libraries
by a path relative to itself, so the folder works at each location."""

import os
import posixpath
import re
import shutil
import tempfile
from pathlib import Path

from . import macho
from .common import Failure, excluded, run

# The only libraries that Linux builds take from the system (D-053).
GLIBC = re.compile(
    r"(lib(c|m|mvec|pthread|dl|rt|resolv|util|anl|BrokenLocale|nsl|thread_db)\.so\.\d+|ld-linux-x86-64\.so\.2)$"
)


class Bundle:
    def __init__(self, out):
        self.out = Path(out)
        self.files = {}  # path in the folder -> component
        self.origins = {}  # path in the folder -> source file
        self.empty = []  # libraries that this module made

    def add(self, source, target, component):
        """Copies one file. Two different files must not get the same name."""
        source = Path(source).resolve(strict=True)
        path = self.out / target
        if target in self.files:
            if self.origins[target] != source and self.origins[target].read_bytes() != source.read_bytes():
                raise Failure(f"two different files for {target}: {self.origins[target]} and {source}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, path)
        path.chmod(0o755 if os.access(source, os.X_OK) else 0o644)
        self.files[target] = component
        self.origins[target] = source

    def add_tree(self, source, target, component, exclude=()):
        """Copies all files of a folder, but not those that `exclude` names."""
        source = Path(source)
        for path in sorted(source.rglob("*")):
            name = path.relative_to(source).as_posix()
            if path.is_file() and not excluded(name, exclude):
                self.add(path, f"{target}/{name}", component)

    @property
    def components(self):
        return sorted(set(self.files.values()))

    def _close(self, needed):
        """Adds libraries until all files have what they need. `needed(target)`
        gives a tuple for each library: file name, source file, component."""
        queue = list(self.files)
        while queue:
            for name, source, component in needed(queue.pop()):
                target = f"lib/{name}"
                if target not in self.files:
                    queue.append(target)
                self.add(source, target, component)

    def close_elf(self, find, empty=None):
        """`find(name)` gives the source file and component of a library. The
        libraries in `empty` are replaced: see `_empty_library`."""

        empty = empty or {}

        def needed(target):
            for name in self._elf_needed(target):
                if name in empty:
                    continue
                found = find(name)
                if not found:
                    raise Failure(f"{target} needs {name}, which is in no input")
                yield name, *found

        self._close(needed)
        for name, result in empty.items():
            self._empty_library(name, result, [t for t in self.files if name in self._elf_needed(t)])

    def _empty_library(self, name, result, users):
        """Makes a library in which each function returns `result`. It replaces a
        library that a bundled library links to, but that the programs never
        use, when its licence does not permit it in the build."""
        if not users:
            raise Failure(f"nothing needs {name}. Remove it from `empty` in the recipe")
        # The names that the other libraries have, to know what is from this one.
        others = set()
        for target in self.files:
            if is_elf(self.out / target):
                others |= {s.split("@")[0] for s in _symbols(self.out / target, "--defined-only")}
        versions = {}
        for target in users:
            wanted = _version_needs(self.out / target)
            for symbol in _symbols(self.out / target, "--undefined-only"):
                function, _, version = symbol.partition("@")
                if version and wanted.get(version) == name:
                    versions.setdefault(version, set()).add(function)
                elif not version and function not in others and not function.startswith("_"):
                    versions.setdefault("", set()).add(function)
        target = f"lib/{name}"
        with tempfile.TemporaryDirectory() as work:
            functions = sorted(set().union(*versions.values()))
            Path(work, "empty.c").write_text("".join(f"long {f}(void) {{ return {result}; }}\n" for f in functions))
            named = {v: sorted(f) for v, f in versions.items() if v}
            Path(work, "map").write_text("".join(f"{v} {{ {'; '.join(f)}; }};\n" for v, f in named.items()))
            script = [f"-Wl,--version-script={work}/map"] if named else []
            options = ["-shared", "-fPIC", "-O2", "-s", "-nostdlib", "-fno-builtin", f"-Wl,-soname,{name}", *script]
            run("gcc", *options, "-o", self.out / target, f"{work}/empty.c")
        (self.out / target).chmod(0o644)
        self.empty.append(target)

    def _elf_needed(self, target):
        if not is_elf(self.out / target):
            return []
        names = run("patchelf", "--print-needed", self.out / target).split()
        return [n for n in names if not GLIBC.match(n)]

    def relocate_elf(self):
        for target in self.files:
            path = self.out / target
            if is_elf(path):
                run("patchelf", "--set-rpath", f"$ORIGIN/{_to_lib(target)}".removesuffix("/"), path)

    def close_macho(self, find):
        """`find(target, name)` gives the source file and component, or None
        for a library of the system."""
        self._links = {}

        def needed(target):
            path = self.out / target
            if not macho.is_macho(path):
                return
            links = self._links[target] = {}
            for name in macho.read(path).needed:
                if found := find(self.origins[target], name):
                    # The file name in the load command can be a link.
                    links[name] = Path(name).name
                    yield Path(name).name, *found

        self._close(needed)

    def relocate_macho(self, floor):
        for target, links in self._links.items():
            path = self.out / target
            info = macho.read(path)
            if info.min_os and info.min_os > floor:
                raise Failure(f"{target} needs macOS {info.min_os[0]}.{info.min_os[1]}")
            prefix = f"@loader_path/{_to_lib(target)}"
            args = []
            for name, file in links.items():
                args += ["-change", name, prefix + file]
            for rpath in dict.fromkeys(info.rpaths):
                args += ["-delete_rpath", rpath]
            if info.id:
                args += ["-id", f"@loader_path/{Path(target).name}"]
            if args:
                run("install_name_tool", *args, path)
            run("codesign", "--force", "--sign", "-", path)


def _to_lib(target):
    """The path from the folder of a file to `lib/`: `../lib/`, or nothing."""
    path = posixpath.relpath("lib", posixpath.dirname(target))
    return "" if path == "." else f"{path}/"


def is_elf(path):
    with open(path, "rb") as f:
        return f.read(4) == b"\x7fELF"


def _symbols(path, kind):
    """The dynamic symbols, with the version: `TIFFOpen@LIBTIFF_4.0`."""
    lines = run("nm", "-D", "--with-symbol-versions", kind, path).splitlines()
    return [line.split()[-1].replace("@@", "@") for line in lines if line.split()[-2] not in "wv"]


def _version_needs(path):
    """Which library each symbol version comes from."""
    needs, library = {}, None
    for line in run("readelf", "-W", "-V", path).splitlines():
        if found := re.search(r"Version: \d+\s+File: (\S+)", line):
            library = found[1]
        elif library and (found := re.search(r"Name: (\S+)\s+Flags:", line)):
            needs[found[1]] = library
    return needs
