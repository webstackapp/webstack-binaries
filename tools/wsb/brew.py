"""macOS builds from Homebrew bottles (D-052, D-115).

A bottle comes from ghcr.io with no account. Its programs refer to libraries
under the Homebrew prefix. The build gets only the bottles of the libraries
that the programs really use, and puts everything in one flat folder."""

import json
import posixpath
import re
import tarfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .bundle import Bundle
from .common import Failure, Result, excluded, fetch, get_json, get_with_link, version_key
from .recipe import licence_of

API = "https://formulae.brew.sh/api/formula.json"
REGISTRY = "https://ghcr.io/v2"
AUTH = {"Authorization": "Bearer QQ=="}  # anonymous access
INDEX = {**AUTH, "Accept": "application/vnd.oci.image.index.v1+json"}
TAG = "arm64_sequoia"  # the oldest bottles: macOS 15 (P-033)
FLOOR = (15, 0)
SYSTEM = ("/usr/lib/", "/System/")


# --- Lock ---


def lock(target):
    settings = target.settings
    formulas = [settings["formula"], *settings.get("addons", {}).values()]
    inputs = {}
    queue = [f.format(line=target.name) for f in formulas]
    names = list(queue)
    while queue:
        name = queue.pop()
        if short(name) in inputs:
            continue
        record, needs = _tap_bottle(name) if "/" in name else _core_bottle(name)
        inputs[record["name"]] = record
        queue += needs
    main = inputs[short(names[0])]
    return {
        "version": re.sub(r"_\d+$", "", main["version"]),
        "main": [short(n) for n in names],
        "inputs": [inputs[n] for n in sorted(inputs)],
    }


def keg_version(lock):
    """The version of the main bottle, with its revision: `17.12_1`."""
    return next(i["version"] for i in lock["inputs"] if i["name"] == lock["main"][0])


def short(name):
    return name.rsplit("/", 1)[-1]


def _core():
    formulas = {}
    for formula in get_json(API):
        for name in (formula["name"], *formula.get("aliases", []), *formula.get("oldnames", [])):
            formulas.setdefault(name, formula)
    return formulas


_core_formulas = None


def _core_bottle(name):
    global _core_formulas
    _core_formulas = _core_formulas or _core()
    formula = _core_formulas.get(name)
    if not formula:
        raise Failure(f"Homebrew has no formula {name}")
    files = formula["bottle"].get("stable", {}).get("files", {})
    bottle = files.get(TAG) or files.get("all")
    if not bottle:
        raise Failure(f"{name} has no bottle for {TAG}")
    revision = f"_{formula['revision']}" if formula["revision"] else ""
    record = {
        "name": formula["name"],
        "version": formula["versions"]["stable"] + revision,
        "url": bottle["url"],
        "sha256": bottle["sha256"],
        "licence": formula["license"],
    }
    return record, formula["dependencies"]


def _tap_bottle(name):
    """A formula of another tap: the newest version in the registry."""
    repository = f"{REGISTRY}/{name.replace('@', '/')}"
    tags, url = [], f"{repository}/tags/list?n=1000"
    while url:
        body, link = get_with_link(url, AUTH)
        tags += json.loads(body)["tags"]
        following = re.search(r"<([^>]+)>;\s*rel=\"?next", link)
        url = f"https://ghcr.io{following[1]}" if following else None
    versions = {t: m for t in tags if (m := re.fullmatch(r"([\d.]+)(?:_(\d+))?(?:-(\d+))?", t))}
    if not versions:
        raise Failure(f"{name} has no release")
    newest = max(
        versions, key=lambda t: [version_key(versions[t][1]), int(versions[t][2] or 0), int(versions[t][3] or 0)]
    )
    for manifest in get_json(f"{repository}/manifests/{newest}", INDEX)["manifests"]:
        notes = manifest["annotations"]
        if re.search(rf"\.{TAG}(\.\d+)?$", notes["org.opencontainers.image.ref.name"]):
            break
    else:
        raise Failure(f"{name} {newest} has no bottle for {TAG}")
    digest = notes["sh.brew.bottle.digest"]
    record = {
        "name": short(name),
        "version": re.sub(r"-\d+$", "", newest),
        "url": f"{repository}/blobs/sha256:{digest}",
        "sha256": digest,
        "licence": notes.get("sh.brew.license"),
    }
    needs = [d["full_name"] for d in json.loads(notes["sh.brew.tab"]).get("runtime_dependencies") or []]
    return record, needs


# --- Build ---


class Kegs:
    """The unpacked bottles. A bottle is downloaded when it is first used."""

    def __init__(self, inputs, folder):
        self.inputs = {i["name"]: i for i in inputs}
        self.root = Path(folder).resolve()

    def keg(self, name):
        if name not in self.inputs:
            raise Failure(f"the lock file has no bottle {name}")
        record = self.inputs[name]
        folder = self.root / name
        if not folder.is_dir():
            with tarfile.open(fetch(record["url"], record["sha256"], AUTH)) as tar:
                tar.extractall(self.root, members=_wanted(tar), filter="tar")
        kegs = [p for p in folder.iterdir() if p.is_dir()]
        if len(kegs) != 1:
            raise Failure(f"the bottle {name} has {len(kegs)} versions")
        return kegs[0]

    def owner(self, path):
        """The name and folder of the keg that has this file."""
        parts = Path(path).relative_to(self.root).parts
        return parts[0], self.root / parts[0] / parts[1]

    def find(self, source, needed):
        """The file and formula of a library, or None if it is in the system."""
        if needed.startswith(SYSTEM):
            return None
        name, keg = self.owner(source)
        if needed.startswith(("@rpath/", "@executable_path/")):
            file = PurePosixPath(needed).name
            if not (path := keg / "lib" / file).exists():
                raise Failure(f"{source} needs {needed}, which is not in its own bottle")
            return path, name
        if needed.startswith("@loader_path/"):
            # `opt/<formula>` and `Cellar/<formula>/<version>` have the same parent.
            inside = ["Cellar", *Path(source).relative_to(self.root).parent.parts]
            for part in PurePosixPath(needed).parts[1:]:
                if part == "..":
                    inside.pop()
                else:
                    inside.append(part)
        else:
            path = re.sub(r"^(@@HOMEBREW_PREFIX@@|/opt/homebrew)/", "", needed)
            path = path.replace("@@HOMEBREW_CELLAR@@/", "Cellar/")
            inside = path.split("/")
        if inside[0] == "opt":
            formula, rest = inside[1], inside[2:]
        elif inside[0] == "Cellar":
            formula, rest = inside[1], inside[3:]
        else:
            raise Failure(f"{source} needs {needed}, which is not in Homebrew")
        return self.keg(formula).joinpath(*rest), formula


def _wanted(tar):
    """Leaves out documents, headers, dictionaries (aspell has 430 MB) and links
    that leave the bottle."""
    skip = re.compile(r"^[^/]+/[^/]+/(include|share/(doc|man|info|aclocal|php)|lib/(aspell|cmake|pkgconfig|python))")

    def inside(member):
        if not member.issym():
            return True
        goal = posixpath.normpath(posixpath.join(posixpath.dirname(member.name), member.linkname))
        return not goal.startswith(("/", ".."))

    return [m for m in tar if not skip.match(m.name) and inside(m)]


def build(target, lock, work, out):
    settings = target.settings
    kegs = Kegs(lock["inputs"], work / "Cellar")
    bundle = Bundle(out)
    exclude, words = settings.get("exclude", []), {**target.words, "keg": keg_version(lock)}
    for name in lock["main"]:
        keg = kegs.keg(name)
        for pattern, folder in settings["files"].items():
            for path in sorted(keg.glob(pattern)):
                if not excluded(path.name, exclude):
                    bundle.add(path, f"{folder.format(**words)}/{path.name}", name)
        for source, folder in settings.get("trees", {}).items():
            bundle.add_tree(keg / source, folder.format(**words), name, exclude)
    bundle.close_macho(kegs.find)
    bundle.relocate_macho(FLOOR)
    for name, files in settings.get("data", {}).items():
        for source, goal in files.items():
            bundle.add(kegs.keg(name) / source, goal, name)
    components = {}
    for name in bundle.components:
        record = kegs.inputs[name]
        components[name] = {
            "version": record["version"],
            "licence": licence_of("brew", name, record["licence"]),
            "notices": _notices(kegs.keg(name)),
            "sources": _sources(kegs.keg(name)),
        }
    return Result(components, used=bundle.components)


def _notices(keg):
    names = re.compile(r"(LICEN[CS]E|COPYING|COPYRIGHT|NOTICE|AUTHORS)", re.I)
    return [p for p in sorted(keg.iterdir()) if p.is_file() and names.match(p.name)]


def _sources(keg):
    """The formula and each file that it downloads: source and patches."""
    [formula] = (keg / ".brew").glob("*.rb")
    text = formula.read_text("utf-8")
    # Only the source and its patches. A `resource` is test data, a dictionary
    # or a file for the build.
    text = text.split("\n  def ", 1)[0]
    text = re.sub(r"^( +)(bottle|head|livecheck|resource .*|test) do\n.*?^\1end\n", "", text, flags=re.M | re.S)
    text = re.sub(r"^\s*(head|homepage) .*\n", "", text, flags=re.M)
    text = _unroll(text)
    sources = [{"file": formula}]
    entry = re.compile(r'^\s*url "([^"]+)"(.*?)(?=^\s*(?:url "|end$|license|depends_on)|\Z)', re.M | re.S)
    for url, rest in entry.findall(text):
        if found := re.search(r'^\s*sha256 "([0-9a-f]{64})"', rest, re.M):
            mirrors = re.findall(r'^\s*mirror "([^"]+)"', rest, re.M)
            sources.append({"url": url, "mirrors": mirrors, "sha256": found[1]})
        elif commit := re.search(r'revision: +"([0-9a-f]{40})"', rest):
            sources.append({"url": _git_archive(url.removesuffix(".git"), commit[1]), "sha256": None})
        else:
            raise Failure(f"no hash for {url} in {formula.name}")
    if len(sources) == 1:
        raise Failure(f"no source in {formula.name}")
    return sources


def _unroll(text):
    """Writes each patch of a formula that has a list of numbers and hashes, such
    as readline and bash."""
    lists = {name: words.split() for name, words in re.findall(r"^  (\w+) = %w\[\n(.*?)^  \]\n", text, re.M | re.S)}
    loop = re.compile(r"^  (\w+)\.each_slice\(2\) do \|(\w+), (\w+)\|\n(.*?)^  end\n", re.M | re.S)

    def patches(match):
        name, number, checksum, body = match.groups()
        words = lists.get(name, [])
        return "".join(
            body.replace(f"#{{{number}}}", n).replace(f"sha256 {checksum}\n", f'sha256 "{c}"\n')
            for n, c in zip(words[::2], words[1::2], strict=True)
        )

    return loop.sub(patches, text)


def _git_archive(repository, commit):
    """Gives the address of the source archive of a commit. The host name of the
    repository selects the format."""
    host = urlsplit(repository).hostname or ""
    if host.endswith(".googlesource.com"):
        return f"{repository}/+archive/{commit}.tar.gz"
    if host == "github.com":
        return f"{repository}/archive/{commit}.tar.gz"
    return f"{repository}/-/archive/{commit}/source.tar.gz"  # GitLab
