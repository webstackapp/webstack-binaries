# webstack-binaries

This repository builds and signs the binaries that the Webstack app downloads
when it needs them: PHP, web servers and services for macOS, Linux and
Windows.

## The catalog

The app reads one file for each platform, with its signature next to it:

- `https://webstackapp.github.io/webstack-binaries/catalog-darwin-arm64.json`
- `https://webstackapp.github.io/webstack-binaries/catalog-linux-x64.json`
- `https://webstackapp.github.io/webstack-binaries/catalog-windows-x64.json`

[schema/catalog-v1.schema.json](schema/catalog-v1.schema.json) describes the
format. The branch `data` has the published catalogs, the lock file of each
build, and `LICENCES.md` with all parts of the builds. Only the workflows
write to this branch.

## Builds

No program is compiled here. The builds use the files of these sources:

| Package | macOS | Linux | Windows |
|---|---|---|---|
| PHP | Homebrew bottles (`shivammathur/php`) | `ppa:ondrej/php`, Ubuntu 22.04 | php.net, xdebug.org, PECL |
| nginx | Homebrew | conda-forge | nginx.org |
| Apache | Homebrew | Ubuntu 22.04 | Apache Lounge |
| Caddy | Caddy release | Caddy release | Caddy release |
| certutil (NSS) | Homebrew | Ubuntu 22.04 | |
| Node.js | nodejs.org | nodejs.org | nodejs.org |
| pnpm | npm registry, pnpm release | npm registry, pnpm release | npm registry, pnpm release |
| Yarn | npm registry | npm registry | npm registry |
| Bun | Bun release | Bun release | Bun release |
| Composer | getcomposer.org | getcomposer.org | getcomposer.org |
| MySQL | cdn.mysql.com | cdn.mysql.com, and libraries of Ubuntu 22.04 | cdn.mysql.com |
| MariaDB | Homebrew | MariaDB packages for Ubuntu 22.04 | archive.mariadb.org |
| PostgreSQL | Homebrew | apt.postgresql.org, Ubuntu 22.04 | EnterpriseDB |
| Valkey | Homebrew | conda-forge | |
| Redis | | | redis-windows |
| Mailpit | Mailpit release | Mailpit release | Mailpit release |

For macOS and Linux, a build has the programs and all libraries that they need,
with relative paths, so it works in each folder. The exception on Linux is the C
library. The Windows files, MySQL, Mailpit, Caddy, Node.js, Composer and the package
managers stay as they are, but the app does not unpack files that only developers need
(`exclude` in the catalog). On Linux, Node.js also needs `libatomic` from the system. Each release has the
source code of the parts in a `sources-*.tar` file.

[docs/builds.md](docs/builds.md) describes the pipeline in detail, and
[docs/licences.md](docs/licences.md) has the licence rules.

- `recipes/` says where each package comes from, and which licences its parts
  can have.
- `tools/wsb/` has the build tools. They need only Python 3.13 or newer, and the
  tools of the system: `patchelf`, `gcc` and `zstd` on Linux, the Xcode command
  line tools and `zstd` on macOS.
- `tests/check.py` tests a build in the same way as the app uses it.
- The workflow `pipeline` runs each day. It finds new versions, builds and tests
  them, and publishes the good ones. It opens an issue for each failed build.

To build and test one package on a computer:

```sh
export PYTHONPATH=tools
python3 -m wsb build --package nginx --line 1 --platform linux-x64 --out item
python3 -m wsb test --out item
```

A pull request that changes the recipes or the tools builds a sample of the
packages. Add the label `build-all` to build all of them.

## Catalog signing keys

The app gets a list of builds, the catalog. Each catalog file has a minisign
signature (SLH-DSA, `.minisig2`). The app has the public keys built in:

| Key | Key ID | Public key |
|---|---|---|
| Online ([keys/online.pub](keys/online.pub)) | `781C11F5FF367EC5` | `U0zFfjb/9REceMCUqKn+Nv7IRG4Ja0FW4iD/hnNFNxBaSwLs6tYCchen` |
| Backup ([keys/backup.pub](keys/backup.pub)) | `A2121FDAF2CDBED6` | `U0zWvs3y2h8SogDg8FQTKNSf43/yx+Ca2eCQFF6BIWrdkQZxzjPrdI4C` |

The publish jobs sign with the online key. The backup key is offline. It is
used only to replace a lost or leaked online key.

The workflow `check-signing-key` checks that the online secret key agrees with
`keys/online.pub`. Start it by hand after a change of the key.

## Licence

The files of this repository have the [MIT licence](LICENSE): the build tools,
the recipes, the tests, the scripts and the workflows.

The licence does not cover the packaged programs, such as PHP, nginx or MariaDB.
Each program and library keeps its own licence. [NOTICE](NOTICE) says where to
find the licence texts and the source code, and
[LICENCES.md](https://github.com/webstackapp/webstack-binaries/blob/data/LICENCES.md)
lists all parts.
