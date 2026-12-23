"""Tests an item in the same way as the app installs it."""

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import recipe
from .build import method, unpack
from .common import ROOT, Failure, fetch, get_json, read_json, write_json

# The first has the oldest C library that the app supports (D-028, D-080). A
# desktop always has the CA certificates and the time zones, but a container
# not: PHP reads both from the system. The package of the app installs libatomic
# for Node.
CONTAINERS = {
    "ubuntu:22.04": "apt-get update -qq && apt-get install -qqy --no-install-recommends python3 ca-certificates tzdata libatomic1 libstdc++6",
    "debian:12": "apt-get update -qq && apt-get install -qqy --no-install-recommends python3 ca-certificates tzdata libatomic1 libstdc++6",
    "archlinux:latest": "pacman -Sy --noconfirm python ca-certificates tzdata libatomic libstdc++",
    "fedora:latest": "dnf install -qy python3 ca-certificates tzdata libatomic libstdc++",
}
# Each registry refuses some downloads when the address of a runner had too many.
REGISTRIES = ("mirror.gcr.io/library/", "docker.io/library/", "public.ecr.aws/docker/library/")
# The lines of Node and PHP for the tests of the tools.
NODE, PHP = "22", "8.3"
CATALOG = "https://webstackapp.github.io/webstack-binaries/catalog-{platform}.json"


def test(folder, containers=()):
    folder = Path(folder).resolve()
    item = read_json(folder / "item.json")
    # The app data folder can have spaces, and on Windows other characters (D-056).
    name = "ws tëst " if sys.platform == "win32" else "ws test "
    with tempfile.TemporaryDirectory(prefix=name, ignore_cleanup_errors=True) as work:
        os.chmod(work, 0o755)
        root = Path(work).resolve() / "build"
        root.mkdir()
        install(item, folder, root)
        programs = {c.get("with", "node") for c in item["build"]["layout"].get("commands", ())}
        if "node" in programs:
            _install_node(item, root.parent / "node")
        if "php" in programs:
            _install_php(item, root.parent / "php")
        check = ROOT / "tests/check.py"
        subprocess.run([sys.executable, check, folder / "item.json", root], check=True)
        if containers:
            with ThreadPoolExecutor() as pool:
                results = list(pool.map(lambda image: _in_container(image, folder, root, check), containers))
            if bad := [f"--- {i}\n{text}" for i, text in results if text]:
                raise Failure("\n".join(bad))


def _install_node(item, root):
    """The tools need one for scripts. The oldest line that all of them accept."""
    target = recipe.target("node", NODE, item["platform"])
    [record] = method(target).lock(target)["inputs"]
    file = root.parent / Path(record["url"]).name
    file.write_bytes(fetch(record["url"], record["sha256"]).read_bytes())
    unpack(file, root, target.settings["strip"])


def _install_php(item, root):
    """The newest published build."""
    root.mkdir()
    packages = get_json(CATALOG.format(platform=item["platform"]))["packages"]
    lines = next(p["lines"] for p in packages if p["id"] == "php")
    build = next(line["builds"][0] for line in lines if line["line"] == PHP)
    install({"build": build}, root.parent, root / "build")
    write_json(root / "item.json", {"package": "php", "build": build})


def _pull(image):
    errors = []
    for registry in REGISTRIES:
        result = subprocess.run(["docker", "pull", "-q", registry + image], capture_output=True, text=True)
        if result.returncode == 0:
            return registry + image, None
        errors.append(result.stderr.strip())
    return None, "\n".join(errors)


def _in_container(image, folder, root, check):
    local, error = _pull(image)
    if error:
        return image, error
    mounts = [f"{folder / 'item.json'}:/item.json:ro", f"{check.parent}:/tests:ro", f"{root}:/opt/web stack/build:ro"]
    for program in ("node", "php"):
        if (root.parent / program).is_dir():
            mounts.append(f"{root.parent / program}:/opt/web stack/{program}:ro")
    options = [o for m in mounts for o in ("-v", m)]
    prepare = f"({CONTAINERS[image]}) > /tmp/log 2>&1 || {{ cat /tmp/log; exit 1; }}"
    # `initdb` of PostgreSQL wants the name of the account.
    account = "grep -q :1000: /etc/passwd || echo user:x:1000:1000::/tmp:/bin/sh >> /etc/passwd"
    script = f"{prepare}; {account}; exec python3 /tests/check.py /item.json '/opt/web stack/build'"
    for _ in range(2):  # a download from the mirror of the distribution can fail
        result = subprocess.run(
            ["docker", "run", "--rm", *options, local, "sh", "-c", script], capture_output=True, text=True
        )
        if result.returncode == 0:
            print(f"{image}: {result.stdout.strip()}", flush=True)
            return image, None
        if "FAILED:" in result.stdout + result.stderr:
            break
    return image, result.stdout + result.stderr


def install(item, folder, root):
    """Unpacks the artifacts in their order, and writes the real path in the
    files of conda (catalog.md A.5)."""
    for artifact in item["build"]["artifacts"]:
        file = folder / Path(artifact["url"]).name
        if not file.is_file():
            data = fetch(artifact["url"], artifact["sha256"], mirrors=artifact.get("mirrors", ()))
            file = root.parent / file.name
            file.write_bytes(data.read_bytes())
        goal = root / artifact["target"]
        if artifact["format"] == "file":
            goal.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, goal)
        else:
            unpack(file, goal, artifact["strip"], artifact.get("exclude", ()))
        for entry in artifact.get("relocate", []):
            path, old, new = root / entry["path"], entry["placeholder"].encode(), str(root).encode()
            data = path.read_bytes()
            if entry["mode"] == "text":
                path.write_bytes(data.replace(old, new))
            else:
                path.write_bytes(_replace_in_strings(data, old, new))


def _replace_in_strings(data, old, new):
    """Each C string keeps its length: it gets zero bytes at the end."""
    parts = data.split(b"\0")
    for number, part in enumerate(parts):
        if old in part:
            parts[number] = part.replace(old, new).ljust(len(part), b"\0")
    return b"\0".join(parts)
