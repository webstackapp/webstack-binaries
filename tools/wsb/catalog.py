"""The catalog files (docs/catalog.md of the app repository)."""

import re
from datetime import UTC, datetime, timedelta

from . import recipe
from .build import lock_path
from .common import PLATFORMS, ROOT, Failure, read_json, write_json

SCHEMA = ROOT / "schema/catalog-v1.schema.json"
VALID_DAYS = 30
# A catalog gets a new signature before this age, also with no new build.
REFRESH_DAYS = 6
# An old build stays in the catalog for this time after a newer one (B.5).
KEEP_DAYS = 365


def path(data, platform):
    return data / "site" / f"catalog-{platform}.json"


def load(data, platform):
    file = path(data, platform)
    return read_json(file) if file.is_file() else {"sequence": 0, "packages": []}


def builds(catalog, package, line):
    for entry in catalog["packages"]:
        if entry["id"] == package:
            for part in entry["lines"]:
                if part["line"] == line:
                    return part.get("builds", [])
    return []


def update(data, items, now=None, app=None):
    """Adds the new builds, and the newest release of the app. Returns the
    platforms with a new catalog file."""
    now = now or datetime.now(UTC)
    for item in items:
        lock = {**item["lock"], "components": item["components"]}
        write_json(data / lock_path(_target(item)), lock)
    updated = []
    for platform in PLATFORMS:
        old = load(data, platform)
        new = [i for i in items if i["platform"] == platform]
        content = {"packages": _packages(platform, old, new, now.date())}
        if platform == "windows-x64":
            content["sysdeps"] = read_json(recipe.RECIPES / "sysdeps.json")
        if not content["packages"]:
            continue
        same = old.get("app") == app and all(old.get(k) == v for k, v in content.items())
        if same and now - datetime.fromisoformat(old["generated"]) < timedelta(REFRESH_DAYS):
            continue
        kept = {k: old[k] for k in ("revoked_keys", "min_app") if k in old}
        if app:
            kept["app"] = app
        catalog = {
            "schema": 1,
            "platform": platform,
            "sequence": old["sequence"] + 1,
            "generated": _time(now),
            "expires": _time(now + timedelta(VALID_DAYS)),
            **kept,
            **content,
        }
        check(catalog, read_json(SCHEMA))
        write_json(path(data, platform), catalog)
        updated.append(platform)
    return updated


def _target(item):
    return recipe.target(item["package"], item["line"], item["platform"])


def _time(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _packages(platform, old, items, today):
    packages = []
    for name in recipe.packages():
        source = recipe.load(name)
        if platform not in source["platform"]:
            continue
        settings = source["platform"][platform]
        lines = []
        for line in source["line"]:
            entry = {"line": line["line"]}
            if "eol" in line:
                entry["eol"] = line["eol"].isoformat()
            if reason := line.get("unavailable", {}).get(platform):
                lines.append({**entry, "status": "unavailable", "reason": reason})
                continue
            new = [
                {**i["build"], "date": today.isoformat()}
                for i in items
                if (i["package"], i["line"]) == (name, line["line"])
            ]
            found = new + builds(old, name, line["line"])
            found = found[:1] if settings.get("newest_only") else _keep(found, today)
            if found:
                lines.append({**entry, "status": _status(line, today), "builds": found})
        if lines:
            hosting = "vendor" if settings["method"] == "vendor" else "rehosted"
            fields = {k: source[k] for k in ("id", "kind", "name", "licence")}
            packages.append({**fields, "hosting": hosting, "lines": lines})
    return packages


def _status(line, today):
    if "eol" in line and today > line["eol"]:
        return "eol"
    if "security" in line and today > line["security"]:
        return "security"
    return "active"


def _keep(found, today):
    """The newest build, and each build that a newer one replaced recently."""
    limit = (today - timedelta(KEEP_DAYS)).isoformat()
    return [b for i, b in enumerate(found) if i == 0 or found[i - 1]["date"] >= limit]


def write_licences(data):
    """The parts of the newest builds with their licences."""
    inventory = []
    for platform in PLATFORMS:
        for package in load(data, platform)["packages"]:
            for line in package["lines"]:
                if line.get("builds"):
                    build = line["builds"][0]
                    inventory.append(
                        {
                            "package": package["id"],
                            "platform": platform,
                            "version": f"{build['version']}-{build['revision']}",
                            "hosting": package["hosting"],
                            "sources": build["source"].get("sources_url"),
                            "components": read_json(data / build["source"]["lock"])["components"],
                        }
                    )
    write_json(data / "site/licences.json", inventory)
    text = [
        "# Licences",
        "",
        "The newest build of each package and the parts in it. The licences are SPDX",
        "expressions. For `vendor`, the app downloads the file of the vendor.",
    ]
    for entry in inventory:
        text += [
            "",
            f"## {entry['package']} {entry['version']}, {entry['platform']}",
            "",
            f"Hosting: {entry['hosting']}.",
        ]
        if entry["sources"]:
            text[-1] += f" [Source code]({entry['sources']})."
        text += ["", "| Part | Version | Licence |", "|---|---|---|"]
        text += [f"| {n} | {c['version']} | {c['licence']} |" for n, c in entry["components"].items()]
    (data / "LICENCES.md").write_text("\n".join(text) + "\n", "utf-8")


# --- JSON Schema ---

TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}


def check(value, schema, root=None, place="catalog"):
    """Checks a value with the parts of JSON Schema that our schema uses."""
    root = root or schema
    if "$ref" in schema:
        schema = root["$defs"][schema["$ref"].removeprefix("#/$defs/")]
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise Failure(f"the check does not know the schema keywords {sorted(unknown)}")
    if kinds := schema.get("type"):
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if not any(isinstance(value, TYPES[k]) and (k == "boolean") == isinstance(value, bool) for k in kinds):
            raise Failure(f"{place} is not of type {' or '.join(kinds)}")
    if "enum" in schema and value not in schema["enum"]:
        raise Failure(f"{place} is {value!r}, not one of {schema['enum']}")
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        raise Failure(f"{place} is {value!r}, which does not agree with {schema['pattern']}")
    if "minimum" in schema and value < schema["minimum"]:
        raise Failure(f"{place} is less than {schema['minimum']}")
    if isinstance(value, dict):
        if missing := set(schema.get("required", [])) - set(value):
            raise Failure(f"{place} has no {', '.join(sorted(missing))}")
        properties = schema.get("properties", {})
        for name, part in value.items():
            if name in properties:
                check(part, properties[name], root, f"{place}.{name}")
            elif schema.get("additionalProperties") is False:
                raise Failure(f"{place} has the unknown field {name}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise Failure(f"{place} is empty")
        for number, part in enumerate(value):
            check(part, schema.get("items", {}), root, f"{place}[{number}]")


KEYWORDS = {
    "$schema", "$id", "$defs", "$ref", "title", "description", "type", "enum", "pattern", "minimum", "required",
    "properties", "additionalProperties", "items", "minItems",
}  # fmt: skip
