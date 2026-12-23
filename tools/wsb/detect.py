"""Finds the builds that must be made: new versions and updated libraries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from . import recipe
from .build import lock_path, method
from .catalog import builds, load
from .common import PLATFORMS, Failure, read_json, write_json

# An update of only the bundled libraries waits until the last build has this
# age. Homebrew changes some library almost every day, and each new revision is
# a download of 40 MB for the user.
LIBRARY_DAYS = 30
RUNNERS = {"darwin-arm64": "macos-15", "linux-x64": "ubuntu-24.04", "windows-x64": "windows-2025"}


def detect(data, plan, targets, force=False):
    """Writes `plan.json` and the new lock files to the folder `plan`."""
    catalogs = {p: load(data, p) for p in PLATFORMS}

    def look(target):
        try:
            new = method(target).lock(target)
        except Failure as e:
            return target, None, str(e)
        old = data / lock_path(target)
        last = next(iter(builds(catalogs[target.platform], target.package, target.name)), None)
        needed = force or not last or changed(read_json(old), new, date.fromisoformat(last["date"]), date.today())
        return target, new if needed else None, None

    items, failed = [], []
    with ThreadPoolExecutor(8) as pool:
        for target, lock, error in pool.map(look, targets):
            if error:
                failed.append({"key": target.key, "error": error})
            elif lock:
                items.append(
                    {
                        "key": target.key,
                        "package": target.package,
                        "line": target.name,
                        "platform": target.platform,
                        "runner": RUNNERS[target.platform],
                        "revision": revision(catalogs, target, lock["version"]),
                    }
                )
                write_json(plan / "locks" / f"{target.key}.json", lock)
    # GitHub has few macOS runners. The jobs run in this order, a limited number
    # at a time, so jobs that wait for macOS must not hold up the others.
    items.sort(key=lambda item: item["platform"].startswith("darwin"))
    write_json(plan / "plan.json", {"items": items, "failed": failed})
    return items, failed


def changed(old, new, built, today):
    """`main` has the names of the program and its extensions. `used` has all
    inputs with files in the build: a lock file also has inputs of which the
    build uses nothing."""

    def inputs(lock, names):
        return {i["name"]: (i["version"], i["sha256"]) for i in lock["inputs"] if i["name"] in names}

    main = set(old["main"]) | set(new["main"])
    if inputs(old, main) != inputs(new, main):
        return True
    return today - built >= timedelta(LIBRARY_DAYS) and inputs(old, old["used"]) != inputs(new, old["used"])


def revision(catalogs, target, version):
    """1 for the first build of a version on a platform. After that, one more
    than the highest revision on any platform (D-172)."""

    def found(platform):
        return [
            b["revision"] for b in builds(catalogs[platform], target.package, target.name) if b["version"] == version
        ]

    if not found(target.platform):
        return 1
    return max(r for p in PLATFORMS for r in found(p)) + 1


def sample():
    """The targets for a pull request: the newest and the oldest line of each
    package on each platform."""
    chosen = []
    for platform in PLATFORMS:
        for package in recipe.packages():
            lines = recipe.targets(package, platform=platform)
            chosen += lines if len(lines) < 2 else [lines[0], lines[-1]]
    return chosen
