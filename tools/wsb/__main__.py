"""`python -m wsb <command>`. The workflow `pipeline` runs these commands."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import build, detect, publish, recipe, test
from .common import Failure, read_json


def main():
    parser = argparse.ArgumentParser(prog="wsb", description="Builds and publishes the binaries of the Webstack app.")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, text, *options):
        part = commands.add_parser(name, help=text, description=text)
        for option in options:
            part.add_argument(f"--{option}", type=Path if option in ("plan", "data", "out") else str)
        return part

    select = ("package", "line", "platform")
    part = command("detect", "Find the builds that must be made.", *select, "data", "plan")
    part.add_argument("--force", action="store_true", help="build also what has no change")
    part.add_argument("--sample", action="store_true", help="only some lines, for a pull request")
    command("build", "Build one item of the plan, or of the arguments.", *select, "plan", "key", "out")
    part = command("test", "Test a build.", "out")
    part.add_argument("--containers", action="store_true", help="test also on other Linux distributions")
    command("publish", "Upload the builds of a run and add them to the catalog.", "plan", "data", "run")
    command("sign", "Sign the new catalogs.", "data")
    command("report", "Open and close the issues for failed builds.", "plan", "run", "result")
    args = parser.parse_args()
    globals()[f"_{args.command}"](args)


def _detect(args):
    chosen = (
        detect.sample()
        if args.sample
        else recipe.targets(args.package or None, args.line or None, args.platform or None)
    )
    items, failed = detect.detect(args.data, args.plan, chosen, args.force)
    for item in items:
        print(f"{item['key']}: build, revision {item['revision']}")
    for item in failed:
        print(f"{item['key']}: FAILED: {item['error']}")
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"items={json.dumps(items)}\nfailed={len(failed)}\n")


def _build(args):
    if args.key:
        [item] = [i for i in read_json(args.plan / "plan.json")["items"] if i["key"] == args.key]
        target = recipe.target(item["package"], item["line"], item["platform"])
        lock, revision = read_json(args.plan / "locks" / f"{args.key}.json"), item["revision"]
    else:
        target = recipe.target(args.package, args.line, args.platform)
        lock, revision = build.method(target).lock(target), 1
    item = build.build(target, lock, revision, args.out)
    for artifact in item["build"]["artifacts"]:
        print(f"{artifact['url']}: {artifact['size'] / 1e6:.1f} MB, unpacked {artifact['unpacked_size'] / 1e6:.1f} MB")


def _test(args):
    test.test(args.out, test.CONTAINERS if args.containers else ())


def _publish(args):
    publish.publish(args.plan, args.data, args.run)


def _sign(args):
    publish.sign(args.data)


def _report(args):
    publish.report(args.plan, args.run, args.result)


if __name__ == "__main__":
    try:
        main()
    except Failure as e:
        sys.exit(f"error: {e}")
