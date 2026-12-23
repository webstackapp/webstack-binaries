"""Linux builds from Debian packages (D-053, D-102).

The packages come from Ubuntu 22.04, from Ondřej Surý's PHP repository, and from
the repositories of PostgreSQL and MariaDB. The build takes the programs and
each library that they need, except glibc."""

import functools
import gzip
import json
import lzma
import re
import subprocess
import tempfile
from pathlib import Path

from .bundle import Bundle
from .common import ROOT, Failure, Result, excluded, fetch, get, run, version_key
from .recipe import licence_of

UBUNTU = "http://archive.ubuntu.com/ubuntu"
SURY = "https://ppa.launchpadcontent.net/ondrej/php/ubuntu"
PGDG = "https://apt.postgresql.org/pub/repos/apt"
MARIADB = "https://archive.mariadb.org/mariadb-{version}/repo/ubuntu"
MARIADB_RELEASES = "https://downloads.mariadb.org/rest-api/mariadb/{line}/"
UBUNTU_KEYS = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
KEYS = ROOT / "keys/upstream"
REPOSITORIES = {
    "ubuntu": [(UBUNTU, s, ("main", "universe"), UBUNTU_KEYS) for s in ("jammy", "jammy-updates", "jammy-security")],
    "sury": [(SURY, "jammy", ("main",), KEYS / "ondrej-php.gpg")],
    "pgdg": [(PGDG, "jammy-pgdg", ("main",), KEYS / "postgresql.gpg")],
}


def _repository(name):
    """`mariadb-11.8` is the repository of the newest version of this line."""
    if name.startswith("mariadb-"):
        releases = json.loads(get(MARIADB_RELEASES.format(line=name.removeprefix("mariadb-"))))["releases"]
        base = MARIADB.format(version=max(releases, key=version_key))
        return [(base, "jammy", ("main",), KEYS / "mariadb.gpg")]
    return REPOSITORIES[name]


# --- Package indexes ---


def _release(base, suite, keys):
    """The hashes of the index files, from the signed release file."""
    signed = get(f"{base}/dists/{suite}/InRelease")
    with tempfile.NamedTemporaryFile() as f:
        f.write(signed)
        f.flush()
        result = subprocess.run(["gpgv", "--keyring", keys, "--output", "-", f.name], capture_output=True)
    if result.returncode:
        raise Failure(f"{base} {suite}: bad signature\n{result.stderr.decode()}")
    section = result.stdout.decode().split("\nSHA256:\n", 1)[1]
    hashes = {}
    for line in section.splitlines():
        if not line.startswith(" "):
            break
        sha256, _, name = line.split()
        hashes[name] = sha256
    return hashes


def _stanzas(base, suite, name, hashes):
    file, reader = next(
        (f"{name}{ending}", reader) for ending, reader in ((".xz", lzma), (".gz", gzip)) if f"{name}{ending}" in hashes
    )
    text = reader.open(fetch(f"{base}/dists/{suite}/{file}", hashes[file]), "rt", encoding="utf-8").read()
    for block in text.strip().split("\n\n"):
        fields, key = {}, None
        for line in block.splitlines():
            if line[0] in " \t":
                fields[key] += "\n" + line.strip()
            else:
                key, _, value = line.partition(":")
                fields[key] = value.strip()
        yield fields


@functools.cache
def _index(repositories):
    """The newest version of each package, and all source packages."""
    packages, sources = {}, {}
    for repository in repositories:
        for base, suite, components, keys in _repository(repository):
            hashes = _release(base, suite, keys)
            for component in components:
                for p in _stanzas(base, suite, f"{component}/binary-amd64/Packages", hashes):
                    p["base"] = base
                    old = packages.get(p["Package"])
                    if not old or compare(p["Version"], old["Version"]) > 0:
                        packages[p["Package"]] = p
                for s in _stanzas(base, suite, f"{component}/source/Sources", hashes):
                    s["base"] = base
                    sources[s["Package"], s["Version"]] = s
    return packages, sources


def compare(a, b):
    """Compares two versions with the rules of Debian."""

    def parts(version):
        epoch, _, rest = version.rpartition(":")
        upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "")
        return [epoch or "0", upstream, revision]

    for x, y in zip(parts(a), parts(b), strict=True):
        if x != y and (result := _compare_part(x, y)):
            return result
    return 0


def _compare_part(a, b):
    def order(c):
        return -1 if c == "~" else ord(c) if c.isalpha() else ord(c) + 256

    while a or b:
        text_a, text_b = re.match(r"\D*", a)[0], re.match(r"\D*", b)[0]
        a, b = a[len(text_a) :], b[len(text_b) :]
        length = max(len(text_a), len(text_b))
        keys_a = [order(c) for c in text_a] + [0] * (length - len(text_a))
        keys_b = [order(c) for c in text_b] + [0] * (length - len(text_b))
        if keys_a != keys_b:
            return 1 if keys_a > keys_b else -1
        number_a, number_b = re.match(r"\d*", a)[0], re.match(r"\d*", b)[0]
        a, b = a[len(number_a) :], b[len(number_b) :]
        if int(number_a or 0) != int(number_b or 0):
            return 1 if int(number_a or 0) > int(number_b or 0) else -1
    return 0


# --- Lock ---


def lock(target):
    settings = target.settings
    repositories = [n.format(**target.words) for n in settings["repositories"]]
    wanted = [n.format(**target.words) for n in settings["packages"]]
    # Newer lines have some extensions in other packages.
    optional = [n.format(**target.words) for n in settings.get("optional", [])]
    inputs = lock_packages(repositories, wanted, optional, settings.get("without", []))
    names = [i["name"] for i in inputs]
    main = wanted + [n for n in optional if n in names]
    first = next(i for i in inputs if i["name"] == main[0])
    version = re.match(r"(?:\d+:)?([\d.]+)", first["version"])[1]
    return {"version": version, "main": main, "inputs": inputs}


def lock_packages(repositories, wanted, optional=(), without=()):
    """The packages and all that they need. `without` names dependencies that
    the build does not use."""
    packages, sources = _index(tuple(repositories))
    provided = {}
    for package in packages.values():
        for name in _names(package.get("Provides", "")):
            provided.setdefault(name[0], []).append(package["Package"])
    if missing := [n for n in wanted if n not in packages]:
        raise Failure(f"packages not found: {', '.join(missing)}")
    queue = [*wanted, *(n for n in optional if n in packages)]
    selected = set(queue)
    while queue:
        package = packages[queue.pop()]
        for choice in _names(f"{package.get('Pre-Depends', '')},{package.get('Depends', '')}"):
            if any(n in without or n in selected or selected & set(provided.get(n, [])) for n in choice):
                continue
            found = [n for n in choice if n in packages] or [p for n in choice for p in provided.get(n, [])]
            if not found:
                raise Failure(f"{package['Package']} needs {' | '.join(choice)}, which is not found")
            selected.add(found[0])
            queue.append(found[0])

    inputs = []
    for name in sorted(selected):
        package = packages[name]
        # `Source` can have the version: "gcc-12 (12.3.0-1ubuntu1)".
        source = re.fullmatch(r"(\S+)(?: \((.+)\))?", package.get("Source", name))
        source_name, source_version = source[1], source[2] or package["Version"]
        found = sources.get((source_name, source_version))
        inputs.append(
            {
                "name": name,
                "version": package["Version"],
                "url": f"{package['base']}/{package['Filename']}",
                "sha256": package["SHA256"],
                "source": source_name,
                "source_files": _source_files(found) if found else None,
            }
        )
    return inputs


def _names(field):
    """`a | b (>= 1), c:any` gives [[a, b], [c]]."""
    groups = [g for g in field.split(",") if g.strip()]
    return [[re.split(r"[\s:(]", a.strip())[0] for a in g.split("|")] for g in groups]


def _source_files(source):
    files = []
    for line in source["Checksums-Sha256"].strip().splitlines():
        sha256, _, name = line.split()
        files.append({"url": f"{source['base']}/{source['Directory']}/{name}", "sha256": sha256})
    return files


# --- Build ---


def unpack(records, work):
    folders = {}
    for record in records:
        folder = folders[record["name"]] = (work / record["name"]).resolve()
        folder.mkdir(parents=True)
        run("dpkg-deb", "-x", fetch(record["url"], record["sha256"]), folder)
    return folders


def matches(folders, pattern):
    found = [(p, name) for name, folder in folders.items() for p in sorted(folder.glob(pattern))]
    if not found:
        raise Failure(f"no file {pattern}")
    return found


def build(target, lock, work, out):
    settings = target.settings
    folders = unpack(lock["inputs"], work)
    bundle, exclude = Bundle(out), settings.get("exclude", [])
    for pattern, goal in settings["files"].items():
        goal = goal.format(**target.words)
        for path, name in matches(folders, pattern.format(**target.words)):
            if not excluded(path.name, exclude):
                bundle.add(path, goal + path.name if goal.endswith("/") else goal, name)
    for pattern, goal in settings.get("trees", {}).items():
        for path, name in matches(folders, pattern.format(**target.words)):
            bundle.add_tree(path, goal.format(**target.words), name, exclude)

    libraries = {}
    for name, folder in folders.items():
        for place in ("lib/x86_64-linux-gnu", "usr/lib/x86_64-linux-gnu"):
            for path in (folder / place).glob("*.so*"):
                if path.exists():  # not a link to another package
                    libraries.setdefault(path.name, (path, name))
    bundle.close_elf(libraries.get, settings.get("empty", {}))
    bundle.relocate_elf()
    return Result(components(bundle, folders, lock["inputs"]), used=bundle.components)


def components(bundle, folders, inputs):
    """The source packages of the files in the build."""
    components = {}
    records = {r["name"]: r for r in inputs}
    for name in bundle.components:
        record = records[name]
        if record["source_files"] is None:
            raise Failure(f"no source package for {name} {record['version']}")
        component = components.setdefault(
            record["source"],
            {
                "version": record["version"],
                "licence": licence_of("deb", record["source"]),
                "notices": [],
                "sources": [],
            },
        )
        component["sources"] = record["source_files"]
        if not component["notices"]:
            component["notices"] = [_copyright(name, folders)]
    return components


def _copyright(name, folders):
    """The copyright file. The document folder can be a link to that of
    another package."""
    seen = set()
    while name not in seen:
        seen.add(name)
        documents = folders[name] / "usr/share/doc" / name
        if documents.is_symlink():
            name = Path(documents.readlink()).name
        elif (documents / "copyright").is_symlink():
            name = Path((documents / "copyright").readlink()).parent.name
        elif (documents / "copyright").is_file():
            return documents / "copyright"
        if name not in folders:
            break
    raise Failure(f"no copyright file for {name}")
