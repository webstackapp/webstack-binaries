"""Linux builds from conda-forge packages (D-102).

micromamba selects the packages. The build takes the programs and the
libraries that they need. Files that contain the build path of conda go in the
`relocate` list, and the app writes the real path at the installation."""

import json
import re
import tarfile
import zipfile

from .bundle import Bundle
from .common import CACHE, Failure, Result, fetch, run
from .recipe import licence_of

CHANNEL = "https://conda.anaconda.org/conda-forge"
SOLVER = (
    f"{CHANNEL}/linux-64/micromamba-2.10.0-1.tar.bz2",
    "ac4e93e4e20c41525042e7c789efc6a3a615a954dfed52afebe83ddafe4199ad",
)


def _solver():
    path = CACHE / "micromamba-2.10.0-1"
    if not path.is_file():
        with tarfile.open(fetch(*SOLVER)) as tar:
            data = tar.extractfile("bin/micromamba").read()
        path.write_bytes(data)
        path.chmod(0o755)
    return path


def lock(target):
    package = target.settings["package"].format(line=target.name)
    options = ["--no-rc", "--override-channels", "-c", CHANNEL, "--platform", "linux-64", "--dry-run", "--json"]
    result = run(_solver(), "create", "-r", CACHE / "mamba", "-n", "lock", *options, package)
    inputs = [
        {
            "name": p["name"],
            "version": p["version"],
            "build": p["build_string"],
            "url": p["url"],
            "sha256": p["sha256"],
            "licence": p["license"],
        }
        for p in json.loads(result)["actions"]["LINK"]
    ]
    main = re.split(r"[ =<>]", package)[0]
    version = next(i["version"] for i in inputs if i["name"] == main)
    return {"version": version, "main": [main], "inputs": sorted(inputs, key=lambda i: i["name"])}


def unpack(record, folder):
    """A `.conda` file is a zip with two `tar.zst` files: files and `info/`."""
    path = fetch(record["url"], record["sha256"])
    if record["url"].endswith(".conda"):
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(".tar.zst"):
                    archive.extract(name, folder)
                    run("zstd", "-dq", "--rm", folder / name)
                    with tarfile.open(folder / name.removesuffix(".zst")) as tar:
                        tar.extractall(folder, filter="tar")
    else:
        with tarfile.open(path) as tar:
            tar.extractall(folder, filter="tar")


def build(target, lock, work, out):
    settings = target.settings
    folders, libraries = {}, {}
    for record in lock["inputs"]:
        folder = folders[record["name"]] = (work / record["name"]).resolve()
        folder.mkdir(parents=True)
        unpack(record, folder)
        for path in (folder / "lib").glob("*.so*"):
            if path.exists():
                libraries.setdefault(path.name, (path, record["name"]))
    bundle = Bundle(out)
    for source, goal in settings["files"].items():
        bundle.add(folders[lock["main"][0]] / source, goal, lock["main"][0])
    bundle.close_elf(libraries.get)

    records = {r["name"]: r for r in lock["inputs"]}
    components = {}
    for name in bundle.components:
        components[name] = {
            "version": records[name]["version"],
            "licence": licence_of("conda", name, records[name]["licence"]),
            "notices": [p for p in sorted((folders[name] / "info/licenses").rglob("*")) if p.is_file()],
            "sources": _sources(folders[name]),
        }
    return Result(components, used=bundle.components, relocate=_relocate(bundle, folders))


def _relocate(bundle, folders):
    entries = []
    for target, origin in sorted(bundle.origins.items()):
        folder = folders[bundle.files[target]]
        name = origin.relative_to(folder).as_posix()
        for path in json.loads((folder / "info/paths.json").read_text("utf-8"))["paths"]:
            if path["_path"] == name and "prefix_placeholder" in path:
                mode = path.get("file_mode", "text")
                entries.append({"path": target, "mode": mode, "placeholder": path["prefix_placeholder"]})
    return entries


def _sources(folder):
    """The source files that the conda recipe names."""
    for name in ("meta.yaml", "rendered_recipe.yaml"):
        if (recipe := folder / "info/recipe" / name).is_file():
            break
    else:
        raise Failure(f"no recipe in {folder.name}")
    section = re.search(r"^( *)source:\n(.*?)(?=^\1[a-z]|\Z)", recipe.read_text("utf-8"), re.M | re.S)
    sources = [{"file": recipe}, *({"file": p} for p in sorted(recipe.parent.rglob("*.patch")))]
    urls = []
    for line in section[2].splitlines() if section else []:
        # `url` is one address or a list of mirrors.
        if url := re.match(r"[ -]*(?:url:|-) *[\'\"]?(https?://[^\s\'\"]+)", line):
            urls.append(url[1])
        elif sha256 := re.match(r"[ -]*sha256: *[\'\"]?([0-9a-f]{64})", line):
            sources.append({"url": urls[0], "mirrors": urls[1:], "sha256": sha256[1]})
            urls = []
    return sources
