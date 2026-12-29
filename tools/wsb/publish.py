"""Puts the builds of a run in GitHub releases and in the catalog, signs the
catalog, and reports failed builds as issues."""

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import catalog
from .build import REPOSITORY
from .common import PLATFORMS, ROOT, Failure, read_json, run, sha256_of, version_key

NAME = REPOSITORY.removeprefix("https://github.com/")
APP = "webstackapp/webstack"


def gh(*args):
    """Runs the GitHub command line tool. Tries again after an error."""
    for attempt in range(4):
        try:
            return run("gh", *args)
        except Failure as e:
            error = e
            time.sleep(5 * 2**attempt)
    raise error


def finished(run_id):
    """The items that passed all their tests: only these have an artifact."""
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{NAME}/actions/runs/{run_id}/artifacts?per_page=100"))
    return {a["name"].removeprefix("item-") for p in pages for a in p["artifacts"] if a["name"].startswith("item-")}


def app_release():
    """The newest release of the app, or None before the first one. Drafts,
    prereleases and other tags do not count."""
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{APP}/releases?per_page=100"))
    tags = [r["tag_name"] for p in pages for r in p if not r["draft"] and not r["prerelease"]]
    versions = [t.removeprefix("v") for t in tags if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", t)]
    if not versions:
        return None
    version = max(versions, key=version_key)
    return {"version": version, "page": f"https://github.com/{APP}/releases/tag/v{version}"}


def publish(plan, data, run_id):
    """Uploads the files first: the catalog must not name a file that is not
    there."""
    done, items = finished(run_id), []
    for entry in read_json(plan / "plan.json")["items"]:
        if entry["key"] not in done:
            print(f"{entry['key']}: failed", flush=True)
            continue
        with tempfile.TemporaryDirectory(prefix="wsb-") as folder:
            gh("run", "download", run_id, "--repo", NAME, "--name", f"item-{entry['key']}", "--dir", folder)
            items.append(_release(entry, read_json(plan / "locks" / f"{entry['key']}.json"), Path(folder)))
        print(f"{entry['key']}: {items[-1]['tag']}", flush=True)
    app = app_release()
    print(f"newest app release: {app['version'] if app else 'none'}", flush=True)
    updated = catalog.update(data, items, app=app)
    catalog.write_licences(data)
    print(f"new catalogs: {', '.join(updated) or 'none'}")


def _release(entry, lock, folder):
    item = read_json(folder / "item.json")
    if any(item[k] != entry[k] for k in ("key", "package", "line", "platform")):
        raise Failure(f"the artifact of {entry['key']} has a different item")
    if any(item["lock"][k] != v for k, v in lock.items()) or item["build"]["revision"] != entry["revision"]:
        raise Failure(f"{entry['key']} does not agree with its lock file")
    files = sorted(p for p in folder.iterdir() if p.name != "item.json")
    named = {a["url"]: a["sha256"] for a in item["build"]["artifacts"] if a["url"].startswith(REPOSITORY)}
    for url, sha256 in named.items():
        if sha256_of(folder / Path(url).name) != sha256:
            raise Failure(f"{url} has a different SHA256")
    if files:
        tag = item["tag"]
        if subprocess.run(["gh", "release", "view", tag, "--repo", NAME], capture_output=True).returncode:
            notes = f"Files for the Webstack app. [Licences]({REPOSITORY}/blob/data/LICENCES.md)"
            gh("release", "create", tag, "--repo", NAME, "--title", tag, "--notes", notes, "--latest=false")
        # No catalog names these files yet, so it is safe to replace files of a
        # run that did not finish.
        gh("release", "upload", tag, "--repo", NAME, "--clobber", *files)
    return item


def sign(data):
    """Signs each catalog that has no valid signature. The secret key is in the
    environment variable MINISIGN_KEY."""
    key = os.environ.pop("MINISIGN_KEY", "")
    public = ROOT / "keys/online.pub"
    for platform in PLATFORMS:
        file = catalog.path(data, platform)
        verify = ["minisign", "-V", "-q", "-p", public, "-m", file]
        if not file.is_file() or subprocess.run(verify, capture_output=True).returncode == 0:
            continue
        if not key:
            raise Failure("MINISIGN_KEY is not set")
        signature = file.with_name(f"{file.name}.minisig2")
        signature.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix="wsb-") as folder:  # only this user can read it
            secret = Path(folder, "key")
            secret.write_text(key.strip() + "\n")
            comment = f"catalog {platform} {read_json(file)['sequence']}"
            result = subprocess.run(
                ["minisign", "-S", "-s", secret, "-m", file, "-x", signature, "-t", comment],
                capture_output=True,
                stdin=subprocess.DEVNULL,
            )
        # Do not print the output: it is not known what it has about the key.
        if result.returncode:
            raise Failure(f"minisign cannot sign {file.name}")
        run(*verify)
        print(f"{file.name}: signed, sequence {read_json(file)['sequence']}")


# --- Issues ---


def report(plan, run_id, publish_result):
    """Opens an issue for each failed item, and closes the issue of each item
    that is good again."""
    url = f"{REPOSITORY}/actions/runs/{run_id}"
    issues = json.loads(gh("api", f"repos/{NAME}/issues?state=open&labels=build-failure&per_page=100"))
    issues = {i["title"]: i["number"] for i in issues}
    failed, good = {}, []
    if (plan / "plan.json").is_file():
        content = read_json(plan / "plan.json")
        failed = {
            f["key"]: f"The search for new versions failed:\n\n```\n{f['error'][:2000]}\n```" for f in content["failed"]
        }
        done, jobs = finished(run_id), _failed_jobs(run_id)
        for item in content["items"]:
            if item["key"] in done:
                good.append(item["key"])
            else:
                failed[item["key"]] = jobs.get(item["key"], "The job did not finish.")
    for key, text in failed.items():
        _open(issues, f"Build failed: {key}", f"{text}\n\nRun: {url}", "build-failure")
    for key in good:
        if number := issues.get(f"Build failed: {key}"):
            gh("api", f"repos/{NAME}/issues/{number}/comments", "-f", f"body=The build is good again: {url}")
            gh("api", "-X", "PATCH", f"repos/{NAME}/issues/{number}", "-f", "state=closed")
    if publish_result == "failure":
        urgent = json.loads(gh("api", f"repos/{NAME}/issues?state=open&labels=urgent&per_page=100"))
        text = f"The catalog was not published. It expires {catalog.VALID_DAYS} days after its last signature.\n\nRun: {url}"
        _open({i["title"]: i["number"] for i in urgent}, "The publish job failed", text, "urgent")


def _failed_jobs(run_id):
    jobs = json.loads(gh("api", "--paginate", "--slurp", f"repos/{NAME}/actions/runs/{run_id}/jobs?per_page=100"))
    found = {}
    for job in (j for p in jobs for j in p["jobs"] if j["conclusion"] == "failure"):
        step = next((s["name"] for s in job["steps"] if s["conclusion"] == "failure"), "unknown")
        found[job["name"]] = f"Failed step: [{step}]({job['html_url']})"
    return found


def _open(issues, title, text, label):
    if number := issues.get(title):
        gh("api", f"repos/{NAME}/issues/{number}/comments", "-f", f"body={text}")
    else:
        gh("api", f"repos/{NAME}/issues", "-f", f"title={title}", "-f", f"body={text}", "-f", f"labels[]={label}")
