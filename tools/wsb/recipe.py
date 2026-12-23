"""Recipes (`recipes/<package>.toml`) and the licences of bundled parts."""

import fnmatch
import re
import tomllib
from dataclasses import dataclass

from .common import PLATFORMS, ROOT, Failure

RECIPES = ROOT / "recipes"


@dataclass(frozen=True)
class Target:
    """One line of a package on one platform."""

    recipe: dict
    line: dict
    platform: str

    @property
    def package(self):
        return self.recipe["id"]

    @property
    def name(self):
        return self.line["line"]

    @property
    def key(self):
        return f"{self.package}-{self.name}-{self.platform}"

    @property
    def words(self):
        """The words in braces that a recipe can use in names and paths."""
        return {"line": self.name, **self.line.get("words", {})}

    @property
    def settings(self):
        """The settings of the platform. A line can replace some of them."""
        return {**self.recipe["platform"][self.platform], **self.line.get(self.platform, {})}


def load(package):
    with open(RECIPES / f"{package}.toml", "rb") as f:
        recipe = tomllib.load(f)
    if recipe["id"] != package:
        raise Failure(f"recipes/{package}.toml has the id {recipe['id']}")
    return recipe


def packages():
    return sorted(p.stem for p in RECIPES.glob("*.toml") if p.stem != "licences")


def targets(package=None, line=None, platform=None):
    """All targets, or only those that agree with the arguments."""
    found = []
    for name in packages():
        if package and name != package:
            continue
        recipe = load(name)
        for entry in recipe["line"]:
            if line and entry["line"] != line:
                continue
            for system in PLATFORMS:
                if platform and system != platform:
                    continue
                if system in recipe["platform"] and system not in entry.get("unavailable", {}):
                    found.append(Target(recipe, entry, system))
    return found


def target(package, line, platform):
    found = targets(package, line, platform)
    if not found:
        raise Failure(f"no recipe for {package} {line} on {platform}")
    return found[0]


def licence_of(source, name, given=None):
    """The SPDX expression of a bundled part. `recipes/licences.toml` is first,
    because the label of an upstream package also counts its tools and
    documents. `source` is `deb`, `brew` or `conda`."""
    with open(RECIPES / "licences.toml", "rb") as f:
        known = tomllib.load(f)
    found = [spdx for pattern, spdx in known.get(source, {}).items() if fnmatch.fnmatch(name, pattern)]
    if len(found) > 1:
        raise Failure(f"recipes/licences.toml has more than one entry for {source} package {name}")
    licence = found[0] if found else given
    if not licence:
        raise Failure(f"the licence of {source} package {name} is not known. Add it to recipes/licences.toml")
    return licence


def licence_ids(expression):
    """The SPDX ids of an expression. From `A OR B`, the first id counts."""
    ids = set()
    for part in re.split(r"\s+AND\s+", expression.replace("(", " ").replace(")", " ")):
        first = re.split(r"\s+OR\s+", part.strip())[0]
        ids.add(first.strip())
    return ids


def check_licences(recipe, components):
    """The licence gate (D-163). `components` maps a name to its expression."""
    allowed = set(recipe["licences"])
    bad = [
        f"{name}: {spdx}"
        for name, expression in sorted(components.items())
        for spdx in sorted(licence_ids(expression) - allowed)
    ]
    if bad:
        raise Failure(f"licences that recipes/{recipe['id']}.toml does not allow: " + "; ".join(bad))
