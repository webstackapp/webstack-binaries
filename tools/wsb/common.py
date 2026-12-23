"""Downloads, hashes, versions and JSON files."""

import functools
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE = Path(os.environ.get("WSB_CACHE") or Path(tempfile.gettempdir()) / "wsb-cache")
PLATFORMS = ("darwin-arm64", "linux-x64", "windows-x64")
USER_AGENT = "webstack-binaries (+https://github.com/webstackapp/webstack-binaries)"


class Failure(Exception):
    """An error with a message for the person who reads the log."""


def excluded(path, patterns):
    """If one of the patterns names the file or a folder above it. `*` stands
    for all characters, also `/` (catalog.md A.5)."""
    return any(re.fullmatch(".*".join(map(re.escape, p.split("*"))) + "(/.*)?", path, re.DOTALL) for p in patterns)


@dataclass
class Result:
    """What a build method made, next to the files in its output folder.

    `components` maps each bundled part to its version, licence, notices (files)
    and sources (a `file`, or a `url` with its `sha256`). `used` has the names
    of the inputs with files in the build. `artifacts` are files that go to the
    user as they are."""

    components: dict
    used: list
    relocate: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)
    requires: list = field(default_factory=list)


def _open(url, headers):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for name, value in (headers or {}).items():
        # A registry redirects to a storage host that refuses these headers.
        request.add_unredirected_header(name, value)
    return urllib.request.urlopen(request, timeout=60)


def _retry(urls, action):
    """Calls `action` with each address. After an error that can go away, tries
    the next address, and then all of them again."""
    urls, errors = list(urls), {}
    for attempt in range(4):
        for url in list(urls):
            try:
                return action(url)
            except urllib.error.HTTPError as e:
                errors[url] = f"{url}: HTTP {e.code}"
                if e.code < 500 and e.code != 429:
                    urls.remove(url)
            except OSError as e:
                errors[url] = f"{url}: {e}"
            except Failure as e:
                errors[url] = str(e)
                urls.remove(url)
        if not urls:
            break
        time.sleep(2 ** (attempt + 1))
    raise Failure("; ".join(errors.values()))


@functools.cache
def _get(url, headers):
    # The Ubuntu archive has no HTTPS. Its indexes have a signature.
    if not url.startswith(("https://", "http://archive.ubuntu.com/")):
        raise Failure(f"not an HTTPS address: {url}")

    def read(url):
        with _open(url, dict(headers)) as response:
            return response.read(), response.headers.get("Link", "")

    return _retry([url], read)


def get(url, headers=None):
    """The content of a small file. The same address is read only once."""
    return _get(url, tuple((headers or {}).items()))[0]


def get_with_link(url, headers=None):
    """The content and the `Link` header."""
    return _get(url, tuple((headers or {}).items()))


def get_json(url, headers=None):
    return json.loads(get(url, headers))


def fetch(url, sha256, headers=None, mirrors=()):
    """Downloads a file to the cache and checks its SHA256. `None` as the hash
    accepts the file as it is, but only from an HTTPS address."""
    CACHE.mkdir(parents=True, exist_ok=True)
    if sha256 and (path := CACHE / sha256).is_file():
        return path

    def read(source):
        if not sha256 and not source.startswith("https://"):
            raise Failure(f"no hash and no HTTPS: {source}")
        digest = hashlib.sha256()
        fd, tmp = tempfile.mkstemp(dir=CACHE)
        try:
            with os.fdopen(fd, "wb") as out, _open(source, headers) as response:
                while chunk := response.read(1 << 20):
                    digest.update(chunk)
                    out.write(chunk)
            found = digest.hexdigest()
            if sha256 and found != sha256:
                raise Failure(f"{source}: SHA256 is {found}, not {sha256}")
            os.replace(tmp, CACHE / found)
            return CACHE / found
        finally:
            Path(tmp).unlink(missing_ok=True)

    return _retry([url, *mirrors], read)


def sha256_of(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(*args, **options):
    """Runs a program and returns its output."""
    args = [str(a) for a in args]
    result = subprocess.run(args, capture_output=True, text=True, **options)
    if result.returncode:
        raise Failure(f"{' '.join(args)[:300]}: exit code {result.returncode}\n{result.stdout}{result.stderr}")
    return result.stdout


def read_json(path):
    return json.loads(Path(path).read_text("utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", "utf-8", newline="\n")


def version_key(version):
    """Sorts versions by their numbers: 8.3.9 is before 8.3.10."""
    return [int(n) for n in re.findall(r"\d+", version)]


def is_stable(version):
    return re.fullmatch(r"\d+(\.\d+)*", version) is not None
