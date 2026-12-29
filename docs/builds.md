# How the builds are made

This document describes how this repository makes the builds, tests them and
publishes the signed catalog. `docs/catalog.md` of the app repository defines
the catalog format. [licences.md](licences.md) has the licence rules.

## 1. Layout

Two branches with different owners:

| Branch | Written by | Holds |
|---|---|---|
| `main` | People, through pull requests | Recipes, build tools, workflows, tests, JSON Schema |
| `data` | The workflows only | Lock files, published catalogs, licence inventory |

Reason: the job writes lock and catalog files many times each month.
Bot commits on `main` would conflict with human pull requests and need a
bypass of the branch rules. On `data`, each publish is one commit, so the
history of every catalog change stays in git.

```
main
├── recipes/                 one file per package (TOML), licences, VC++ runtime
├── tools/wsb/               build tools (Python)
├── tests/check.py           test of one build, on each system
├── tests/test_tools.py      unit tests of the build tools
├── schema/catalog-v1.schema.json
├── keys/                    public keys only (online, backup, upstream)
└── .github/workflows/       pipeline.yml, ci.yml

data
├── locks/<platform>/<package>-<line>.json   inputs and parts of the newest build
├── LICENCES.md                              inventory for readers
└── site/                                    what Pages serves
    ├── catalog-<platform>.json
    ├── catalog-<platform>.json.minisig2     signature
    └── licences.json
```

### 1.1 Recipe

A recipe says where a package comes from, which lines exist, which licences
its parts can have, and which files go in the build of each platform.
`method` selects one module in `tools/wsb/`:

| Method | Used for | Result |
|---|---|---|
| `brew` | macOS PHP, nginx, Apache, certutil | One flat folder: programs, extensions, and only the libraries that they use. Load commands start with `@loader_path`. Ad hoc signed. |
| `deb` | Linux PHP, Apache, certutil | The same, with `RUNPATH` `$ORIGIN`. Only glibc comes from the system. |
| `conda` | Linux nginx | The same, with a `relocate` list. |
| `winphp` | Windows PHP | The official zip, unchanged, plus one more zip: Xdebug, redis, igbinary, CA bundle. |
| `vendor` | Caddy, Windows nginx and Apache | No build. The job checks the vendor file and writes its SHA256. |

### 1.2 Contract with the app

`schema/catalog-v1.schema.json` is the contract. The `publish` step checks each
catalog file against it. A change that installed apps cannot read needs a higher
`schema` number.
The app repository has a copy of the schema. After a change here, update the
copy.

## 2. Build tools

- Python 3.13 or newer, standard library only. `actions/setup-python` pins the
  version.
- One command, `python -m wsb`, with subcommands: `detect`, `build`, `test`,
  `publish`, `sign`, `report`.
- Platform steps call the OS tools: `install_name_tool`, `codesign` (macOS);
  `patchelf`, `gcc` (Linux); `zstd` (both).
- Unit tests: `python -m unittest discover tests`, in `ci.yml`.

## 3. Workflow

`pipeline.yml` goes from detect to publish.

```
schedule (daily 03:17 UTC) ─┐
workflow_dispatch ──────────┼─> detect ─> item[matrix]: build, test ─> publish ─> pages ─> report
pull request ───────────────┘             (a pull request stops here)
```

### 3.1 Unit of work

A **job item** is one line of a package on one platform. Example:
`php-8.3-linux-x64`. `detect` gives a list of items, and the matrix is this
list.

### 3.2 detect

1. For each recipe, line and platform: read the upstream index and find
   the full set of input files with their hashes.
2. Compare with the lock file on `data`. These give a job item:
   - A new version of the program or of an extension.
   - Another version of a library that is in the build, if the last build is 30
     days old or more.
3. The revision is 1 for the first build of a version on a platform. After
   that, it is the highest revision of this version on any platform + 1.

Manual start inputs: `package`, `line`, `platform` (each optional) and
`force` (build even if nothing changed). A pull request builds a sample, or
everything with the label `build-all`.

### 3.3 item

| Platform | Runner |
|---|---|
| `darwin-arm64` | `macos-15` (arm64) |
| `linux-x64` | `ubuntu-24.04` |
| `windows-x64` | `windows-2025` |

Build:

- Download each input and check its SHA256 against the lock.
- Assemble the folder (1.1). Fail if a Mach-O file has a minimum OS above 15.0,
  or if a part has a licence that the recipe does not permit.
- Add `LICENSES/`. Pack as `tar.zst` (level 19).
- Write the source code of all parts into one `sources-<item>.tar`.
- Write `item.json`: the catalog entry, the lock and the parts.

Test, on the same runner, from a path with a space (on Windows also with a
non-ASCII character):

- PHP: version, all extensions load with no message, a script that uses the
  bundled libraries (GD, intl, OpenSSL, HTTPS, SQLite, ZIP and others), the same
  script through FPM or `php-cgi`.
- Servers: config test, a file, a rewrite rule, compression, and a stop with the
  method of the catalog.
- certutil: adds and removes a CA certificate.
- `ldd` or `otool` shows no library from outside the build, except the system.
- Linux builds run the same tests in containers with Ubuntu 22.04 (the glibc
  floor), Debian 12, Arch and Fedora.

Only an item that passes all tests uploads its files as a workflow artifact.

### 3.4 publish

Only on `main`, in the `catalog` environment (3.6). Runs do not overlap, so
`sequence` only goes up.

1. Take the items that passed. A failed item does not stop the others.
2. For each: create or update the release `<package>-<version>-<revision>`
   and upload the archive and the sources. The files are there before the
   catalog names them.
3. Add each build to the catalog of its platform (newest first). Apply
   retention (7.1). Write the lock files and the licence inventory.
4. Read the releases of the app repository, and write the newest one to the
   field `app`. The app tells the user about it. Drafts, prereleases and tags
   that are not `v<version>` do not count. With no release, the catalog has no
   field `app`. After an app release, the next daily run updates the catalog. To
   update it immediately, start `pipeline.yml` by hand.
5. For each platform with a change, or with a catalog that is 6 days old:
   `sequence` + 1, set `generated` and `expires` (+30 days), check the file
   against the JSON Schema.
6. Sign with minisign and check the signature.
7. Commit to `data` in one commit, push. The job `pages` deploys `site/`.

If the deployment fails, the next run that publishes deploys again. With a
30-day expiry, the job can fail for more than three weeks before a catalog
expires.

### 3.5 report

Updates the issues for failed items (5). Opens an issue with the label
`urgent` if the publish or Pages job failed.

### 3.6 Security rules

- Every action is pinned to a full commit SHA. Dependabot updates the pins. Only
  actions that GitHub made are permitted.
- `main` changes only through a pull request, also for an administrator. No tag
  can be moved or deleted.
- Each job has the minimum `permissions:`. Only `publish` has
  `contents: write`, and only `pages` has `pages: write`.
- The online signing key is a secret of the `catalog` environment. Only `main`
  can deploy to it. No other job can read it.
- No workflow uses `pull_request_target`. Pull requests build and test with no
  secrets.
- The `sign` step is the only one with the key. It runs no downloaded program
  except minisign.
- "Require approval for all external contributors" is on for the organization.
  `public-text` starts a job for an issue or a comment only when the author has
  a role in the repository or a commit in it.
- Code scanning (CodeQL default setup) checks the workflows and the tools.
  `SECURITY.md` tells how to report a vulnerability in private.
- Downloads are checked against the lock before any file runs.

## 4. Signing and Pages

- Tool: the `minisign` CLI. The online key is the secret `MINISIGN_KEY` in the
  environment `catalog`. The [README](../README.md#catalog-signing-keys)
  has the public keys.
- `keys/online.pub` and `keys/backup.pub` are in `main`. `publish` checks
  each new signature against `online.pub` before the commit.
- The backup secret key is offline and never goes to GitHub.
- Pages source: "GitHub Actions" (no `gh-pages` branch). Pages serves only
  `site/`. URL: `https://catalog.webstackapp.dev/`. The app has this URL built
  in, so a change of the domain needs a redirect and one app release.
- The domain is a custom domain in the Pages settings, with a `CNAME` record to
  `webstackapp.github.io`. "Enforce HTTPS" must stay on: without it,
  `https://webstackapp.github.io/webstack-binaries/` redirects to an `http`
  address, and the app refuses that.

## 5. Failures

- A failed item opens one issue in the binaries repository, title
  `Build failed: <package>-<line>-<platform>`, label `build-failure`, with
  the failed step and a link to the run. 
- The same failure on the next run adds a comment, not a new issue. The title
  shows which issue belongs to an item.
- The next good run of the same item closes the issue with a comment.
- No failed item reaches the catalog.

## 6. Runner use

All jobs run on GitHub-hosted standard runners, free for a public repository. On
a normal day nothing changed, and only `detect` and `publish` run (about 3
minutes, Linux). A full run has 42 items: 15 macOS, 13 Linux and 14 Windows
jobs. A Linux PHP item takes about 5 minutes, because of its source code; the
others take 1 to 2 minutes. At most 15 jobs run at the same time.

## 7. Rules for the builds

### 7.1 Retention

- Release assets are never deleted. So the source code stays available as long
  as the programs, and an exact build that a project pins stays installable.
- The catalog lists a build for 12 months after a newer build of its line
  replaced it. After that, the build leaves the catalog, and its release assets
  stay.
- A build with a known security problem in a library gets a new revision. The
  old revision stays in the list, and the app shows "update available".

### 7.2 Updates of libraries

The Linux and macOS builds contain about 90 MB of libraries of other projects.
`detect` reads the security index of Ubuntu 22.04 and the Homebrew manifests
each day. When a library in a lock file has a new version, and the last build of
the line is 30 days old or more, the line gets a new revision. A new version of
the program or of an extension starts a build immediately.

### 7.3 Size

| Platform | PHP lines | Packed size of one PHP build |
|---|---|---|
| macOS | 7.0 to 8.5 (11) | 26 to 31 MB (92 to 125 MB unpacked) |
| Linux | 7.2 to 8.5 (9) | 30 to 34 MB (102 to 124 MB unpacked) |
| Windows | 7.0 to 8.5 (11) | 25 to 37 MB (61 to 104 MB unpacked) |

A full PHP set is about 1 GB. The source code of its macOS and Linux builds is
about 6 GB more. GitHub has no limit for the total size of the release assets,
but one file must be smaller than 2 GiB.
