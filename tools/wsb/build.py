"""Builds one item: the archives, the sources archive and `item.json`."""

import fnmatch
import importlib
import os
import re
import shutil
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .common import Failure, excluded, fetch, run, sha256_of, write_json
from .recipe import RECIPES, check_licences, licence_ids

REPOSITORY = "https://github.com/webstackapp/webstack-binaries"
PHP_NOTICE = "This product includes PHP software, freely available from\n<http://www.php.net/software/>.\n"
LEVEL = os.environ.get("WSB_ZSTD_LEVEL", "19")


def method(target):
    return importlib.import_module(f".{target.settings['method']}", __package__)


def release_url(tag, file):
    return f"{REPOSITORY}/releases/download/{tag}/{file}"


def build(target, lock, revision, dest):
    """Writes the files of the item to the folder `dest`."""
    dest = Path(dest)
    dest.mkdir(parents=True)
    tag = f"{target.package}-{lock['version']}-{revision}"
    name = f"{tag}-{target.platform}"
    sources = f"sources-{name}.tar"
    with tempfile.TemporaryDirectory(prefix="wsb-") as folder:
        work, out = Path(folder, "work"), Path(folder, "out")
        work.mkdir()
        out.mkdir()
        result = method(target).build(target, lock, work, out)
        licences = {n: c["licence"] for n, c in result.components.items()}
        check_licences(target.recipe, licences)
        artifacts = [_ready(a, dest, tag) for a in result.artifacts]
        ours = not artifacts or any(out.iterdir())
        if ours:
            for source, goal in target.settings.get("own_files", {}).items():
                (out / goal).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(RECIPES / "files" / source, out / goal)
            _write_notices(target, result.components, out / "LICENSES", release_url(tag, sources))
            artifacts.append(_pack(out, dest, tag, name, addon=bool(artifacts)))
            if result.relocate:
                artifacts[-1]["relocate"] = result.relocate
            _pack_sources(result.components, lock, work / "sources", dest / sources)
        words = target.words
        if target.settings["method"] == "brew":
            words["keg"] = importlib.import_module(".brew", __package__).keg_version(lock)
        entry = {
            "version": lock["version"],
            "revision": revision,
            "requires": result.requires,
            "artifacts": artifacts,
            "layout": _layout(target, words),
            "licences": sorted(set().union(*map(licence_ids, licences.values()))),
            "notices": "LICENSES" if ours else next(iter(result.components.values()))["notices"],
            "source": {"lock": lock_path(target)},
        }
        if target.package == "php":
            entry["extensions"] = _extensions(target, dest, artifacts)
        if ours:
            entry["source"]["sources_url"] = release_url(tag, sources)
    components = {n: {"version": c["version"], "licence": c["licence"]} for n, c in sorted(result.components.items())}
    item = {
        "key": target.key,
        "package": target.package,
        "line": target.name,
        "platform": target.platform,
        "tag": tag,
        "lock": {**lock, "used": sorted(result.used)},
        "components": components,
        "build": entry,
    }
    write_json(dest / "item.json", item)
    return item


def lock_path(target):
    return f"locks/{target.platform}/{target.package}-{target.name}.json"


def _ready(artifact, dest, tag):
    """An artifact that goes to the user as it is."""
    if "file" in artifact:
        name = Path(artifact["mirrors"][0]).name
        shutil.copyfile(artifact.pop("file"), dest / name)
        artifact["url"] = release_url(tag, name)
    return {"role": artifact.pop("role"), "url": artifact.pop("url"), "target": ".", **artifact}


def _layout(target, words):
    """The app replaces the other words in braces, such as `{data}`."""

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, str):
            for word, text in words.items():
                value = value.replace(f"{{{word}}}", text)
        return value

    layout = fill(target.settings["layout"])
    if target.package == "php":
        layout = {"fpm": None, "cgi": None, "cafile": None, **layout}
    return layout


# --- Archives ---


def _pack(out, dest, tag, name, addon):
    """An addon for the archive of a vendor is a zip, all other builds are a
    tar.zst. The same input gives the same archive."""
    files = sorted(p for p in out.rglob("*") if p.is_file())
    if addon:
        path = dest / f"{name}-addon.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for file in files:
                info = zipfile.ZipInfo(file.relative_to(out).as_posix())
                info.external_attr = 0o644 << 16
                archive.writestr(info, file.read_bytes(), zipfile.ZIP_DEFLATED, 9)
    else:
        path = dest / f"{name}.tar.zst"
        plain = out.parent / "build.tar"
        with tarfile.open(plain, "w", format=tarfile.PAX_FORMAT) as archive:
            for file in files:
                info = tarfile.TarInfo(file.relative_to(out).as_posix())
                info.size = file.stat().st_size
                info.mode = 0o755 if file.stat().st_mode & 0o100 else 0o644
                with open(file, "rb") as data:
                    archive.addfile(info, data)
        run("zstd", f"-{LEVEL}", "-T0", "-q", plain, "-o", path)
    return {
        "role": "addon" if addon else "main",
        "url": release_url(tag, path.name),
        "mirrors": [],
        **_describe(path, sum(f.stat().st_size for f in files)),
        "strip": 0,
        "target": ".",
    }


def _describe(path, unpacked):
    form = "zip" if path.suffix == ".zip" else "tar.zst"
    return {"size": path.stat().st_size, "unpacked_size": unpacked, "sha256": sha256_of(path), "format": form}


# --- Licences and sources ---


def _write_notices(target, components, folder, sources):
    """The licence texts of each part (D-161)."""
    folder.mkdir(parents=True)
    lines = [f"Parts of this build of {target.recipe['name']}, with their licences (SPDX):", ""]
    for name, component in sorted(components.items()):
        lines.append(f"  {name} {component['version']}: {component['licence']}")
        if isinstance(component["notices"], str):  # not in this archive
            lines.append(f"    {component['notices']}")
            continue
        texts = component["notices"] or _notices_from_sources(name, component["sources"], folder.parent.parent)
        for number, text in enumerate(texts):
            goal = (
                folder
                / _safe(name)
                / (_safe(text.name) if number == 0 or len(texts) < 2 else f"{number}-{_safe(text.name)}")
            )
            goal.parent.mkdir(exist_ok=True)
            shutil.copyfile(text, goal)
    lines += ["", "The licence texts are in the folders with these names. The source code is in", sources, ""]
    if target.package == "php":
        lines.append(PHP_NOTICE)
    (folder / "README.txt").write_text("\n".join(lines), "utf-8", newline="\n")


def _safe(name):
    return re.sub(r"[^\w.+@-]", "_", name)


def _notices_from_sources(name, sources, work):
    """The licence files nearest to the top of the source archives."""
    wanted = re.compile(
        r"(?:\./)?((?:[^/]+/){0,2})((?:LICEN[CS]E|COPYING|COPYRIGHT|NOTICE|README|php_xdebug\.h)[^/]*)", re.I
    )
    found, levels = {}, {}
    for source in sources:
        if "url" not in source:
            continue
        path = _download(source)
        if tarfile.is_tarfile(path):
            with tarfile.open(path) as archive:
                for member in archive:
                    if member.isfile() and (match := wanted.fullmatch(member.name)):
                        level = match[1].count("/")
                        if level <= levels.get(match[2], level):
                            levels[match[2]] = level
                            found[match[2]] = archive.extractfile(member).read()
        else:
            found[Path(source["url"]).name] = path.read_bytes()
    # A README has the licence of the small libraries that have no other file.
    texts = {n: t for n, t in found.items() if not n.upper().startswith("README")} or found
    if not texts:
        raise Failure(f"no licence text for {name}")
    folder = work / "notices" / _safe(name)
    folder.mkdir(parents=True)
    for file, text in texts.items():
        (folder / _safe(file)).write_bytes(text)
    return sorted(folder.iterdir())


def _download(source):
    mirrors = list(source.get("mirrors", ()))
    if source["url"].startswith("https://ftpmirror.gnu.org/"):
        # It redirects to some mirror, and not each of them works.
        path = source["url"].removeprefix("https://ftpmirror.gnu.org/").removeprefix("gnu/")
        mirrors.insert(0, f"https://ftp.gnu.org/gnu/{path}")
    if not source["sha256"]:  # the cache knows a file by its hash
        source["sha256"] = fetch(source["url"], None).name
    return fetch(source["url"], source["sha256"], mirrors=mirrors)


def _pack_sources(components, lock, work, path):
    """All sources of the rehosted parts (D-062): `<part>/<file>`."""
    work.mkdir()
    write_json(work / "lock.json", lock)
    remote = [s for c in components.values() for s in c["sources"] if "url" in s]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(_download, remote))  # to the cache
    with tarfile.open(path, "w") as archive:
        archive.add(work / "lock.json", "lock.json")
        for name, component in sorted(components.items()):
            used = set()
            for source in component["sources"]:
                file = source.get("file") or _download(source)
                # Two patches can have the same name.
                goal = _safe(file.name if "file" in source else Path(source["url"].split("?")[0]).name)
                while goal in used:
                    goal = f"_{goal}"
                used.add(goal)
                archive.add(file, f"{_safe(name)}/{goal}")


# --- PHP extensions ---


def _extensions(target, dest, artifacts):
    """The extensions in the order in which PHP loads them (catalog.md A.6)."""
    rules, layout = target.recipe["extensions"], target.settings["layout"]
    with tempfile.TemporaryDirectory(prefix="wsb-") as folder:
        root = Path(folder)
        for artifact in artifacts:
            unpack(dest / Path(artifact["url"]).name, root)
        builtin = run(root / layout["php"], "-n", "-m").splitlines()
        shared = {
            rules["names"].get(name := p.stem.removeprefix("php_"), name): p.relative_to(root).as_posix()
            for p in sorted((root / layout["ext_dir"]).iterdir())
            if p.suffix in (".so", ".dll") and (p.suffix == ".so" or p.name.startswith("php_"))
        }

    names = {"zend opcache": "opcache"}
    listed = []
    for name in builtin:
        name = names.get(name.lower(), name.lower())
        if name and not name.startswith("[") and name not in listed:
            listed.append(name)
    entries = [{"name": n, "type": "builtin"} for n in sorted(listed)]

    def order(name):
        for place, group in ((0, rules["first"]), (2, rules["last"])):
            if name in group:
                return place, group.index(name), name
        return 1, 0, name

    for name in sorted(shared, key=order):
        if name in listed or any(fnmatch.fnmatch(name, p) for p in rules["hidden"]):
            continue
        kind = "zend" if name in rules["zend"] else "php"
        entries.append({"name": name, "type": kind, "file": shared[name], "default": name not in rules["off"]})
    return entries


def unpack(path, root, strip=0, exclude=()):
    """Unpacks an archive of a build."""
    if path.name.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                parts = info.filename.split("/")[strip:]
                if not info.is_dir() and parts and not excluded("/".join(parts), exclude):
                    goal = root.joinpath(*parts)
                    goal.parent.mkdir(parents=True, exist_ok=True)
                    goal.write_bytes(archive.read(info))
                    if info.external_attr >> 16 & 0o100:
                        goal.chmod(0o755)
        return
    with tempfile.TemporaryDirectory(prefix="wsb-") as folder:
        if path.name.endswith(".zst"):
            plain = Path(folder, "plain.tar")
            run("zstd", "-dq", path, "-o", plain)
            path = plain
        with tarfile.open(path) as archive:
            for member in archive:
                parts = member.name.removeprefix("./").split("/")[strip:]
                if parts and not excluded("/".join(parts), exclude):
                    archive.extract(member.replace(name="/".join(parts)), root, filter="data")
