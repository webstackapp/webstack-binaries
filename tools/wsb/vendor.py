"""Files that the app downloads from the vendor (D-047). The build only checks
the file and writes its SHA256 and its size.

`libraries` in a recipe names Debian packages with libraries that the files of
the vendor need, and that a system can lack. They go in an archive of ours."""

import base64
import hashlib
import re
import tarfile
import zipfile
from urllib.parse import unquote, urljoin

from . import deb, pe
from .bundle import Bundle
from .common import Failure, Result, excluded, fetch, get, run, sha256_of, version_key

# One file that is not an archive has the format `file`.
FORMATS = {".phar": "file", ".tar.xz": "tar.xz", ".tar.gz": "tar.gz", ".tgz": "tar.gz", ".zip": "zip"}


def lock(target):
    settings = target.settings
    index = settings["index"].format(line=target.name)
    page = get(index).decode("utf-8")
    versions = {m["version"]: m for m in re.finditer(settings["file"], page)}
    versions = {v: found for v, found in versions.items() if f"{v}.".startswith(f"{target.name}.")}
    if not versions:
        raise Failure(f"no file of the line {target.name} in {index}")
    version = max(versions, key=version_key)
    if "url" in settings:
        url = settings["url"].format(line=target.name, **versions[version].groupdict())
    else:
        links = re.findall(r'href="([^"]+)"', page)
        url = next(urljoin(index, u) for u in links if unquote(u).endswith(versions[version][0]))
    path = fetch(url, None)
    if settings.get("checksums"):
        # The file has the hash in capital letters or not, for some algorithms.
        # The npm registry has it in base64.
        text = get(settings["checksums"].format(version=version, url=url)).decode("utf-8").lower()
        with open(path, "rb") as f:
            sha512 = hashlib.file_digest(f, "sha512")
        known = sha512.hexdigest(), base64.b64encode(sha512.digest()).decode().lower(), sha256_of(path)
        if not any(k in text for k in known):
            raise Failure(f"{url} does not agree with the checksums of the vendor")
    record = {"name": target.package, "version": version, "url": url, "sha256": path.name}
    inputs = [record]
    if "libraries" in settings:
        inputs += deb.lock_packages(settings["repositories"], settings["libraries"])
    return {"version": version, "main": [target.package], "inputs": inputs}


def build(target, lock, work, out):
    settings = target.settings
    [record, *libraries] = lock["inputs"]
    mirrors = [m.format(version=record["version"], line=target.name) for m in settings.get("mirrors", [])]
    path = fetch(record["url"], record["sha256"], mirrors=mirrors)
    exclude = settings.get("exclude", [])
    artifact = {
        "role": "main",
        "url": record["url"],
        "mirrors": mirrors,
        **describe(path, record["url"], settings.get("strip", 0), exclude),
        "strip": settings.get("strip", 0),
    }
    if exclude:
        artifact["exclude"] = exclude
    if artifact["format"] == "file":
        artifact["target"] = record["url"].rsplit("/", 1)[1]
    component = {
        "version": record["version"],
        "licence": target.recipe["licence"],
        "notices": settings["notices"].format(version=record["version"]),
        "sources": [],
    }
    components, used = {target.package: component}, [target.package]
    if libraries:
        folders, bundle = deb.unpack(libraries, work), Bundle(out)
        for pattern, folder in settings["files"].items():
            for file, name in deb.matches(folders, pattern):
                bundle.add(file, f"{folder}/{file.name}", name)
        for file in bundle.files:
            run("patchelf", "--set-rpath", "$ORIGIN", out / file)
        components |= deb.components(bundle, folders, libraries)
        used += bundle.components
    requires = pe.requires(path) if target.platform == "windows-x64" and artifact["format"] == "zip" else []
    return Result(components, used=used, artifacts=[artifact], requires=requires)


def describe(path, name, strip=0, exclude=()):
    """The catalog fields of a file that has its final content."""

    def wanted(name):
        return not excluded("/".join(name.removeprefix("./").split("/")[strip:]), exclude)

    form = next((form for ending, form in FORMATS.items() if name.endswith(ending)), None)
    if not form:
        raise Failure(f"{name} has a format that the app cannot unpack")
    if form == "file":
        unpacked = path.stat().st_size
    elif form == "zip":
        with zipfile.ZipFile(path) as archive:
            unpacked = sum(i.file_size for i in archive.infolist() if wanted(i.filename))
    else:
        with tarfile.open(path) as archive:
            unpacked = sum(m.size for m in archive if wanted(m.name))
    return {"size": path.stat().st_size, "unpacked_size": unpacked, "sha256": sha256_of(path), "format": form}
