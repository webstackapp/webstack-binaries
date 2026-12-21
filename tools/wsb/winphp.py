"""Windows PHP: the official zip, unchanged (D-061), and a second zip with the
extensions that it does not have and the CA certificates."""

import re
import zipfile

from . import pe
from .common import Failure, Result, fetch, get, get_json, is_stable, version_key
from .vendor import describe

PHP = "https://downloads.php.net/~windows/releases"
PECL = "https://downloads.php.net/~windows/pecl/releases"
XDEBUG = "https://xdebug.org"
CA = "https://curl.se/ca/cacert.pem"
LICENCES = {
    "php": "PHP-3.01 AND Zend-2.0",
    "xdebug": "Xdebug-1.03",
    "redis": "PHP-3.01",
    "igbinary": "BSD-3-Clause",
    "ca-certificates": "MPL-2.0",
}


def lock(target):
    php = _php(target.name)
    compiler = re.search(r"-(v[cs]\d+)-x64\.zip$", php["url"], re.I)[1].lower()
    extensions = [_pecl(name, target.name, compiler) for name in target.settings["extensions"]]
    ca = {"name": "ca-certificates", "url": CA, "sha256": get(f"{CA}.sha256").decode().split()[0]}
    ca["version"] = re.search(r"as of: (.+)", get(CA).decode())[1]
    inputs = [php, _xdebug(target.name, compiler), *extensions, ca]
    return {
        "version": php["version"],
        "main": [i["name"] for i in inputs if i is not ca],
        "inputs": sorted(inputs, key=lambda i: i["name"]),
    }


def _php(line):
    name = rf"php-({re.escape(line)}\.\d+)(-\d+)?-nts-Win32-(v[cs]\d+)-x64\.zip"
    release = get_json(f"{PHP}/releases.json").get(line, {})
    for build in release.values():
        if isinstance(build, dict) and (zip := build.get("zip")) and re.fullmatch(name, zip["path"], re.I):
            return _php_record(zip["path"], re.fullmatch(name, zip["path"], re.I)[1], zip["sha256"])
    # Old lines are only in the archive, which has no SHA256.
    archive = get(f"{PHP}/archives/").decode("utf-8")
    found = {m[0]: m[1] for m in re.finditer(name, archive, re.I)}
    if not found:
        raise Failure(f"no Windows build of PHP {line}")
    newest = max(found, key=lambda n: version_key(n.split("-Win32")[0]))
    return _php_record(newest, found[newest], fetch(f"{PHP}/archives/{newest}", None).name)


def _php_record(name, version, sha256):
    # The newest version is also in the archive, and stays there.
    return {"name": "php", "version": version, "url": f"{PHP}/archives/{name}", "sha256": sha256}


def _xdebug(line, compiler):
    page = get(f"{XDEBUG}/download/historical").decode("utf-8")
    link = re.compile(
        r"""title="SHA256:&nbsp;([0-9a-f]{64})"\s+href='(/files/php_xdebug-([\d.]+)-"""
        + re.escape(line)
        + r"""-(?:nts-)?"""
        + compiler
        + r"""(?:-nts)?-x86_64\.dll)'"""
    )
    # Files without `nts` in the name are for the thread-safe PHP.
    found = {m[3]: m for m in link.finditer(page) if "nts" in m[2] and is_stable(m[3])}
    if not found:
        raise Failure(f"no Xdebug for PHP {line}")
    version = max(found, key=version_key)
    return {"name": "xdebug", "version": version, "url": XDEBUG + found[version][2], "sha256": found[version][1]}


def _pecl(name, line, compiler):
    """The newest stable version that has a file for this line of PHP."""
    versions = re.findall(r'href="(?:[^"]*/)?([\d.]+)/"', get(f"{PECL}/{name}/").decode("utf-8"))
    for version in sorted({v for v in versions if is_stable(v)}, key=version_key, reverse=True):
        file = f"php_{name}-{version}-{line}-nts-{compiler}-x64.zip"
        if file in get(f"{PECL}/{name}/{version}/").decode("utf-8"):
            url = f"{PECL}/{name}/{version}/{file}"
            return {"name": name, "version": version, "url": url, "sha256": fetch(url, None).name}
    raise Failure(f"no {name} for PHP {line}")


def build(target, lock, work, out):
    inputs = {i["name"]: i for i in lock["inputs"]}
    paths = {name: fetch(i["url"], i["sha256"]) for name, i in inputs.items()}
    (out / "ext").mkdir(parents=True)
    (out / "cacert.pem").write_bytes(paths["ca-certificates"].read_bytes())
    (out / "ext/php_xdebug.dll").write_bytes(paths["xdebug"].read_bytes())
    components = {}
    for name, record in inputs.items():
        notices = []
        if name in target.settings["extensions"]:
            with zipfile.ZipFile(paths[name]) as archive:
                (out / f"ext/php_{name}.dll").write_bytes(archive.read(f"php_{name}.dll"))
                for entry in archive.namelist():
                    if re.match(r"(LICEN[CS]E|COPYING|CREDITS)", entry, re.I):
                        notices.append(work / name / entry)
                        notices[-1].parent.mkdir(parents=True, exist_ok=True)
                        notices[-1].write_bytes(archive.read(entry))
        components[name] = {
            "version": record["version"],
            "licence": LICENCES[name],
            "notices": notices,
            "sources": _sources(name, record),
        }
    main = {
        "role": "main",
        "file": paths["php"],
        "mirrors": [inputs["php"]["url"]],
        **describe(paths["php"], inputs["php"]["url"]),
        "strip": 0,
    }
    return Result(components, used=list(inputs), artifacts=[main], requires=pe.requires(paths["php"]))


def _sources(name, record):
    version = record["version"]
    if name == "php":
        url = f"https://www.php.net/distributions/php-{version}.tar.xz"
    elif name == "xdebug":
        url = f"{XDEBUG}/files/xdebug-{version}.tgz"
    elif name == "ca-certificates":
        return [{"url": record["url"], "sha256": record["sha256"]}]
    else:
        url = f"https://pecl.php.net/get/{name}-{version}.tgz"
    return [{"url": url, "sha256": None}]
