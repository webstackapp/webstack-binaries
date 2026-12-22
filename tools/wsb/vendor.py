"""Files that the app downloads from the vendor (D-047). The build only checks
the file and writes its SHA256 and its size."""

import base64
import hashlib
import re
import tarfile
import zipfile
from urllib.parse import unquote, urljoin

from . import pe
from .common import Failure, Result, fetch, get, sha256_of, version_key

# One file that is not an archive has the format `file`.
FORMATS = {".phar": "file", ".tar.xz": "tar.xz", ".tar.gz": "tar.gz", ".tgz": "tar.gz", ".zip": "zip"}


def lock(target):
    settings = target.settings
    index = settings["index"].format(line=target.name)
    page = get(index).decode("utf-8")
    versions = {m["version"]: m[0] for m in re.finditer(settings["file"], page)}
    versions = {v: file for v, file in versions.items() if f"{v}.".startswith(f"{target.name}.")}
    if not versions:
        raise Failure(f"no file of the line {target.name} in {index}")
    version = max(versions, key=version_key)
    if "url" in settings:
        url = settings["url"].format(version=version)
    else:
        links = re.findall(r'href="([^"]+)"', page)
        url = next(urljoin(index, u) for u in links if unquote(u).endswith(versions[version]))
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
    if artifact["format"] == "file":
        artifact["target"] = record["url"].rsplit("/", 1)[1]
    component = {
        "version": record["version"],
        "licence": target.recipe["licence"],
        "notices": settings["notices"].format(version=record["version"]),
        "sources": [],
    }
    requires = pe.requires(path) if target.platform == "windows-x64" and artifact["format"] == "zip" else []
    return Result({target.package: component}, used=[target.package], artifacts=[artifact], requires=requires)


def describe(path, name):
    """The catalog fields of a file that has its final content."""
    form = next((form for ending, form in FORMATS.items() if name.endswith(ending)), None)
    if not form:
        raise Failure(f"{name} has a format that the app cannot unpack")
    if form == "file":
        unpacked = path.stat().st_size
    elif form == "zip":
        with zipfile.ZipFile(path) as archive:
            unpacked = sum(i.file_size for i in archive.infolist())
    else:
        with tarfile.open(path) as archive:
            unpacked = sum(m.size for m in archive)
    return {"size": path.stat().st_size, "unpacked_size": unpacked, "sha256": sha256_of(path), "format": form}
