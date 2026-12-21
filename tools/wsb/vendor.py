"""Files that the app downloads from the vendor (D-047). The build only checks
the file and writes its SHA256 and its size."""

import hashlib
import re
import tarfile
import zipfile
from urllib.parse import unquote, urljoin

from . import pe
from .common import Failure, Result, fetch, get, sha256_of, version_key


def lock(target):
    settings = target.settings
    page = get(settings["index"]).decode("utf-8")
    versions = {m["version"]: m[0] for m in re.finditer(settings["file"], page)}
    if not versions:
        raise Failure(f"no file in {settings['index']}")
    version = max(versions, key=version_key)
    if "url" in settings:
        url = settings["url"].format(version=version)
    else:
        links = re.findall(r'href="([^"]+)"', page)
        url = next(urljoin(settings["index"], u) for u in links if unquote(u).endswith(versions[version]))
    path = fetch(url, None)
    if "checksums" in settings:
        # The file has the hash in capital letters or not, for some algorithms.
        text = get(settings["checksums"].format(version=version, url=url)).decode("utf-8").lower()
        with open(path, "rb") as f:
            sha512 = hashlib.file_digest(f, "sha512").hexdigest()
        if sha512 not in text and sha256_of(path) not in text:
            raise Failure(f"{url} does not agree with the checksums of the vendor")
    record = {"name": target.package, "version": version, "url": url, "sha256": path.name}
    return {"version": version, "main": [target.package], "inputs": [record]}


def build(target, lock, work, out):
    settings = target.settings
    [record] = lock["inputs"]
    path = fetch(record["url"], record["sha256"])
    artifact = {
        "role": "main",
        "url": record["url"],
        **describe(path, record["url"]),
        "strip": settings.get("strip", 0),
    }
    component = {
        "version": record["version"],
        "licence": target.recipe["licence"],
        "notices": settings["notices"].format(version=record["version"]),
        "sources": [],
    }
    requires = pe.requires(path) if target.platform == "windows-x64" else []
    return Result({target.package: component}, used=[target.package], artifacts=[artifact], requires=requires)


def describe(path, name):
    """The catalog fields of an archive that has its final content."""
    for form in ("tar.xz", "tar.gz", "zip"):
        if name.endswith(f".{form}"):
            break
    else:
        raise Failure(f"{name} has a format that the app cannot unpack")
    if form == "zip":
        with zipfile.ZipFile(path) as archive:
            unpacked = sum(i.file_size for i in archive.infolist())
    else:
        with tarfile.open(path) as archive:
            unpacked = sum(m.size for m in archive)
    return {"size": path.stat().st_size, "unpacked_size": unpacked, "sha256": sha256_of(path), "format": form}
