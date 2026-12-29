"""Unit tests of the build tools: `python -m unittest discover tests`."""

import base64
import hashlib
import json
import struct
import sys
import tempfile
import unittest
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from wsb import (  # noqa: E402
    brew,
    build,
    bundle,
    catalog,
    common,
    conda,
    deb,
    detect,
    pe,
    publish,
    recipe,
    test,
    vendor,
)
from wsb.common import PLATFORMS, Failure, read_json, version_key, write_json  # noqa: E402

NOW = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)


def item(version="8.4.29", revision=1, platform="linux-x64", line="8.4", package="php"):
    target = recipe.target(package, line, platform)
    record = {"name": package, "version": version, "url": "https://example.org/a", "sha256": "a" * 64}
    artifact = {
        "role": "main",
        "url": "https://example.org/a.tar.zst",
        "size": 1,
        "unpacked_size": 1,
        "sha256": "a" * 64,
        "format": "tar.zst",
        "strip": 0,
        "target": ".",
    }
    return {
        "key": target.key,
        "package": package,
        "line": line,
        "platform": platform,
        "tag": f"{package}-{version}-{revision}",
        "lock": {"version": version, "main": [package], "inputs": [record], "used": [package]},
        "components": {package: {"version": version, "licence": "MIT"}},
        "build": {
            "version": version,
            "revision": revision,
            "requires": [],
            "artifacts": [artifact],
            "layout": {"server": "bin/a"},
            "licences": ["MIT"],
            "notices": "LICENSES",
            "source": {"lock": build.lock_path(target)},
        },
    }


class Recipes(unittest.TestCase):
    def test_each_target_has_a_method_and_a_layout(self):
        for target in recipe.targets():
            with self.subTest(target.key):
                self.assertTrue(callable(build.method(target).build))
                self.assertTrue(target.settings["layout"])
                self.assertIn(target.recipe["kind"], ("runtime", "server", "service", "tool"))
                self.assertTrue(target.recipe["kind"] != "service" or "stop" in target.settings["layout"])

    def test_lines_that_a_system_does_not_have(self):
        self.assertEqual([t.platform for t in recipe.targets("php", "7.0")], ["darwin-arm64", "windows-x64"])

    def test_licence_gate(self):
        php = recipe.load("php")
        recipe.check_licences(php, {"gmp": "LGPL-3.0-or-later OR GPL-2.0-or-later", "a": "MIT AND (Zlib)"})
        for bad in ("GPL-2.0-or-later", "MIT AND GPL-3.0-only", "GPL-2.0-only OR MIT"):
            with self.subTest(bad), self.assertRaises(Failure):
                recipe.check_licences(php, {"part": bad})

    def test_no_php_licence_is_gpl_only(self):
        self.assertEqual([i for i in recipe.load("php")["licences"] if i.startswith("GPL") and " WITH " not in i], [])

    def test_words_in_the_layout(self):
        target = recipe.target("postgresql", "17", "darwin-arm64")
        stop = build._layout(target, {**target.words, "keg": "17.12_1"})["stop"]["command"]
        self.assertEqual(stop[:4], ["Cellar/postgresql@17/17.12_1/bin/pg_ctl", "stop", "-D", "{data}"])


class Versions(unittest.TestCase):
    def test_version_key(self):
        self.assertLess(version_key("8.3.9"), version_key("8.3.10"))

    def test_debian_versions(self):
        ordered = ["1.0~rc1-1", "1.0-1", "1.0-1ubuntu1", "1.0-1ubuntu10", "1.0a-1", "1.1-1", "1:0.1-1"]
        for older, newer in zip(ordered, ordered[1:], strict=False):
            self.assertEqual((deb.compare(older, newer), deb.compare(newer, older)), (-1, 1), (older, newer))


class Downloads(unittest.TestCase):
    def test_tries_the_next_address(self):
        tried = []

        def action(url):
            tried.append(url)
            if len(tried) < 3:
                raise OSError("timed out") if url == "a" else Failure("bad hash")
            return url

        with mock.patch("time.sleep"):
            self.assertEqual(common._retry(["a", "b"], action), "a")
        self.assertEqual(tried, ["a", "b", "a"])


class Vendor(unittest.TestCase):
    def lock(self, checksums):
        page = b'{"version":"4.19.0"}, {"version":"5.0.0"}'
        path = self.folder / "file"
        path.write_bytes(b"a")
        with (
            mock.patch.object(vendor, "get", lambda url: checksums if url.endswith("/4.19.0") else page),
            mock.patch.object(vendor, "fetch", lambda url, sha256, mirrors=(): path),
        ):
            return vendor.lock(recipe.target("yarn", "4", "linux-x64"))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_takes_the_newest_version_of_the_line(self):
        digest = base64.b64encode(hashlib.sha512(b"a").digest())
        lock = self.lock(b'"integrity":"sha512-' + digest + b'"')
        self.assertEqual(lock["version"], "4.19.0")
        self.assertTrue(lock["inputs"][0]["url"].endswith("/cli-dist-4.19.0.tgz"))

    def test_refuses_a_file_with_a_different_checksum(self):
        with self.assertRaises(Failure):
            self.lock(b'"integrity":"sha512-AAAA"')

    def test_a_file_that_is_not_an_archive_keeps_its_name(self):
        path = self.folder / "file"
        path.write_bytes(b"<?php")
        lock = {
            "inputs": [{"name": "composer", "version": "2.9.1", "url": "https://a.org/composer.phar", "sha256": ""}]
        }
        with mock.patch.object(vendor, "fetch", lambda url, sha256, mirrors=(): path):
            [artifact] = vendor.build(recipe.target("composer", "2", "linux-x64"), lock, None, None).artifacts
        self.assertEqual([artifact[k] for k in ("format", "target", "size", "strip")], ["file", "composer.phar", 5, 0])


class Detect(unittest.TestCase):
    def lock(self, php="1", library="1", unused="1"):
        inputs = [{"name": n, "version": v, "sha256": v} for n, v in (("php", php), ("zlib", library), ("doc", unused))]
        return {"main": ["php"], "inputs": inputs, "used": ["php", "zlib"]}

    def test_what_starts_a_build(self):
        today = date(2026, 12, 21)
        recent, old = today - timedelta(29), today - timedelta(30)
        for new, built, wanted in (
            (self.lock(), old, False),
            (self.lock(php="2"), recent, True),
            (self.lock(library="2"), recent, False),
            (self.lock(library="2"), old, True),
            (self.lock(unused="2"), old, False),
        ):
            self.assertEqual(detect.changed(self.lock(), new, built, today), wanted, (new, built))

    def test_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            catalog.update(data, [item(revision=1), item(revision=2, platform="darwin-arm64")], NOW)
            catalogs = {p: catalog.load(data, p) for p in PLATFORMS}
            for platform, version, wanted in (
                ("linux-x64", "8.4.29", 3),
                ("windows-x64", "8.4.29", 1),
                ("linux-x64", "8.4.30", 1),
            ):
                found = detect.revision(catalogs, recipe.target("php", "8.4", platform), version)
                self.assertEqual(found, wanted, (platform, version))


class Catalog(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)

    def line(self, platform="linux-x64", package="php", line="8.4"):
        [entry] = [p for p in catalog.load(self.data, platform)["packages"] if p["id"] == package]
        return next(part for part in entry["lines"] if part["line"] == line)

    def test_adds_a_build(self):
        self.assertEqual(catalog.update(self.data, [item()], NOW), ["linux-x64"])
        new = catalog.load(self.data, "linux-x64")
        self.assertEqual(
            (new["sequence"], new["generated"], new["expires"]), (1, "2026-12-21T03:00:00Z", "2027-01-20T03:00:00Z")
        )
        self.assertEqual(self.line()["builds"][0]["date"], "2026-12-21")
        self.assertEqual(self.line(line="7.0")["status"], "unavailable")
        lock = read_json(self.data / "locks/linux-x64/php-8.4.json")
        self.assertEqual((lock["used"], lock["components"]["php"]["licence"]), (["php"], "MIT"))
        catalog.write_licences(self.data)
        self.assertIn("| php | 8.4.29 | MIT |", (self.data / "LICENCES.md").read_text())

    def test_signs_again_only_when_it_is_time(self):
        catalog.update(self.data, [item()], NOW)
        self.assertEqual(catalog.update(self.data, [], NOW + timedelta(5)), [])
        self.assertEqual(catalog.update(self.data, [], NOW + timedelta(6)), ["linux-x64"])
        self.assertEqual(catalog.load(self.data, "linux-x64")["sequence"], 2)

    def test_names_the_newest_app_release(self):
        def release(tag, **fields):
            return {"tag_name": tag, "draft": False, "prerelease": False, **fields}

        pages = [
            [release("v0.9.0"), release("v0.10.0"), release("v1.0.0-beta.1"), release("nightly-2")],
            [release("v2.0.0", draft=True), release("v3.0.0", prerelease=True)],
        ]
        page = "https://github.com/webstackapp/webstack/releases/tag/v0.10.0"
        for answer, app in ((pages, {"version": "0.10.0", "page": page}), ([[]], None)):
            with self.subTest(app), mock.patch.object(publish, "gh", return_value=json.dumps(answer)):
                self.assertEqual(publish.app_release(), app)

    def test_an_app_release_makes_a_new_catalog(self):
        app = {"version": "0.3.0", "page": "https://example.org/v0.3.0"}
        catalog.update(self.data, [item()], NOW)
        self.assertNotIn("app", catalog.load(self.data, "linux-x64"))
        self.assertEqual(catalog.update(self.data, [], NOW, app), ["linux-x64"])
        self.assertEqual(catalog.load(self.data, "linux-x64")["app"], app)
        self.assertEqual(catalog.update(self.data, [], NOW, app), [])
        self.assertEqual(catalog.update(self.data, [], NOW), ["linux-x64"])
        self.assertNotIn("app", catalog.load(self.data, "linux-x64"))

    def test_status_follows_the_dates(self):
        for days, status in ((0, "active"), (20, "security"), (2 * 365 + 20, "eol")):
            catalog.update(self.data, [item()], NOW + timedelta(days))
            self.assertEqual(self.line()["status"], status)

    def test_keeps_an_old_build_for_a_year(self):
        catalog.update(self.data, [item("8.4.1")], NOW - timedelta(800))
        catalog.update(self.data, [item("8.4.2")], NOW - timedelta(100))
        catalog.update(self.data, [item("8.4.3")], NOW)
        self.assertEqual([b["version"] for b in self.line()["builds"]], ["8.4.3", "8.4.2", "8.4.1"])
        catalog.update(self.data, [], NOW + timedelta(300))
        self.assertEqual([b["version"] for b in self.line()["builds"]], ["8.4.3", "8.4.2"])

    def test_keeps_only_the_newest_build_of_a_vendor_that_deletes_files(self):
        for version in ("2.4.1", "2.4.2"):
            catalog.update(self.data, [item(version, 1, "windows-x64", "2.4", "apache")], NOW)
        self.assertEqual([b["version"] for b in self.line("windows-x64", "apache", "2.4")["builds"]], ["2.4.2"])
        self.assertEqual(catalog.load(self.data, "windows-x64")["sysdeps"][0]["id"], "vcredist-x64")

    def test_schema_refuses_a_bad_build(self):
        for field, value in (
            ("version", "8.4-beta"),
            ("revision", 0),
            ("artifacts", []),
            ("layout", {"php": "../php"}),
        ):
            bad = item()
            bad["build"][field] = value
            with self.subTest(field), self.assertRaises(Failure):
                catalog.update(self.data, [bad], NOW)


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_conda_path_in_a_binary_file_keeps_the_length(self):
        old = b"/build/placehold_placehold_placehold"
        data = b"\x01\0" + old + b"/etc/a.conf\0" + old + b":" + old + b"\0end"
        new = test._replace_in_strings(data, old, b"/data/web stack")
        self.assertEqual(len(new), len(data))
        strings = [s for s in new.split(b"\0") if s]
        self.assertEqual(strings, [b"\x01", b"/data/web stack/etc/a.conf", b"/data/web stack:/data/web stack", b"end"])

    def test_brew_patches_in_a_loop(self):
        one, two, main = "1" * 64, "2" * 64, "0" * 64
        (self.folder / ".brew").mkdir()
        (self.folder / ".brew/a.rb").write_text(
            f'class A < Formula\n  url "https://a.org/a.tar.gz"\n  sha256 "{main}"\n\n'
            f"  # pairs = %w[\n  #   001 <checksum>\n  # ]\n  pairs = %w[\n    001 {one}\n    002 {two}\n  ]\n\n"
            "  pairs.each_slice(2) do |p, checksum|\n    patch :p0 do\n"
            '      url "https://a.org/a-#{p}"\n      mirror "https://b.org/a-#{p}"\n      sha256 checksum\n'
            "    end\n  end\nend\n"
        )
        self.assertEqual(
            brew._sources(self.folder)[1:],
            [
                {"url": "https://a.org/a.tar.gz", "mirrors": [], "sha256": main},
                {"url": "https://a.org/a-001", "mirrors": ["https://b.org/a-001"], "sha256": one},
                {"url": "https://a.org/a-002", "mirrors": ["https://b.org/a-002"], "sha256": two},
            ],
        )

    def test_brew_git_archive_by_host(self):
        commit = "0" * 40
        self.assertEqual(
            brew._git_archive("https://chromium.googlesource.com/a/b", commit),
            f"https://chromium.googlesource.com/a/b/+archive/{commit}.tar.gz",
        )
        self.assertEqual(
            brew._git_archive("https://github.com/a/b", commit),
            f"https://github.com/a/b/archive/{commit}.tar.gz",
        )
        # The host name selects the format, not text in the path.
        self.assertEqual(
            brew._git_archive("https://gitlab.example.org/github.com/b", commit),
            f"https://gitlab.example.org/github.com/b/-/archive/{commit}/source.tar.gz",
        )

    def test_conda_sources(self):
        recipe_folder = self.folder / "info/recipe"
        (recipe_folder / "patches").mkdir(parents=True)
        (recipe_folder / "patches/fix.patch").write_text("")
        sha256 = "0" * 64
        (recipe_folder / "meta.yaml").write_text(
            f"package:\n  name: a\nsource:\n  - url:\n      - http://a.org/a.tar.gz\n      - https://b.org/a.tar.gz\n"
            f"    sha256: {sha256}\n    patches:\n      - patches/fix.patch\n  - url: https://a.org/b.tar.gz\n"
            f"    sha256: '{sha256}'\nbuild:\n  number: 1\n"
        )
        files, urls = conda._sources(self.folder)[:2], conda._sources(self.folder)[2:]
        self.assertEqual([f["file"].name for f in files], ["meta.yaml", "fix.patch"])
        self.assertEqual([u["url"] for u in urls], ["http://a.org/a.tar.gz", "https://a.org/b.tar.gz"])
        self.assertEqual(urls[0]["mirrors"], ["https://b.org/a.tar.gz"])

    def test_the_linker_version(self):
        header = bytearray(0x100)
        header[:2] = b"MZ"
        struct.pack_into("<I", header, 0x3C, 0x80)
        header[0x80:0x84] = b"PE\0\0"
        header[0x80 + 26 : 0x80 + 28] = bytes([14, 44])
        self.assertEqual(pe.linker(bytes(header) + b"VCRUNTIME140.dll"), ((14, 44), True))
        self.assertEqual(pe.linker(b"text"), ((0, 0), False))

    def test_an_archive_has_the_same_content_each_time(self):
        out = self.folder / "work/out"
        (out / "bin").mkdir(parents=True)
        (out / "bin/a").write_text("a")
        (out / "bin/a").chmod(0o755)
        hashes = []
        for number in range(2):
            dest = self.folder / str(number)
            dest.mkdir()
            hashes.append(build._pack(out, dest, "a-1-1", "a-1-1-linux-x64", addon=True)["sha256"])
            (out / "bin/a").touch()
        self.assertEqual(*hashes)

    def test_files_that_are_not_unpacked(self):
        patterns = ["*.pdb", "docs", "pgAdmin 4", "bin/*-debug.dll"]
        left_out = ("a.pdb", "bin/x/a.pdb", "docs", "docs/a/b", "pgAdmin 4/a", "bin/a-debug.dll")
        for path in left_out:
            self.assertTrue(common.excluded(path, patterns), path)
        for path in ("a.pdbx", "docs2/a", "bin/docs", "bin/a.dll", "pgAdmin 40"):
            self.assertFalse(common.excluded(path, patterns), path)

        file = self.folder / "a.zip"
        with zipfile.ZipFile(file, "w") as archive:
            for path in (*left_out[:2], *left_out[3:], "bin/a.exe"):
                archive.writestr(f"a-1.0/{path}", "text")
        self.assertEqual(vendor.describe(file, "a.zip", 1, patterns)["unpacked_size"], 4)
        build.unpack(file, self.folder / "out", 1, patterns)
        self.assertEqual([p.name for p in (self.folder / "out").rglob("*") if p.is_file()], ["a.exe"])

    def test_the_path_to_the_libraries(self):
        for target, wanted in (("lib/a.so", ""), ("bin/a", "../lib/"), ("lib/pg/17/bin/a", "../../../")):
            self.assertEqual(bundle._to_lib(target), wanted)

    def test_json_files_end_with_a_new_line(self):
        write_json(self.folder / "a/b.json", {"é": 1})
        self.assertEqual((self.folder / "a/b.json").read_bytes(), '{\n  "é": 1\n}\n'.encode())


if __name__ == "__main__":
    unittest.main()
