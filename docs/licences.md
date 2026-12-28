# Licences of the packaged programs

This document has the rules for the programs that the catalog offers. The list
of all parts and their licences is made for each build:
[LICENCES.md](https://github.com/webstackapp/webstack-binaries/blob/data/LICENCES.md).
In the app, "About" shows the licences of the installed programs.

## Two types of builds

- **Vendor.** The catalog has the address of the file at its vendor, and its
  SHA-256. The project does not distribute this file. Examples: Node.js, MySQL,
  Mailpit, Caddy, Composer, Bun, Redis for Windows.
- **Rehosted.** The project distributes the file, because the vendor has no
  build that works from any folder, or because the upstream package source
  removes old versions. Examples: PHP, and on macOS and Linux also nginx,
  Apache, PostgreSQL, MariaDB and Valkey.

## Rules for rehosted builds

1. A build has the licence texts of all its parts in the folder `LICENSES`.
   Windows files of PHP stay unchanged, and their notices are in the release.
2. The release has the source code of all parts in one `sources-*.tar`. Release
   files are never deleted, so the source code stays available as long as the
   program.
3. GPL software comes from its vendor if possible. If a build needs a GPL part,
   for example MariaDB, or `readline` in PostgreSQL, rule 2 applies to it, and
   the build scripts are public.
4. A PHP build has no library that is only under the GPL, because the PHP
   licence is not compatible with it. Libraries with the LGPL or with a choice
   of licences are permitted. They are separate files that the user can replace.
5. Each recipe has a list of permitted licences. A new licence stops the build
   until a maintainer looks at it.

The Microsoft VC++ runtime for Windows is not in the catalog as a file. The app
downloads the installer of Microsoft, and shows a link to the licence terms
before it starts it. The app never copies the files of the runtime into its
folders.

This is not legal advice.
