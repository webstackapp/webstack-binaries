# Security policy

## Report a vulnerability

Do not open a public issue for a security problem.

Use [Report a vulnerability](https://github.com/webstackapp/webstack-binaries/security/advisories/new)
on the Security tab of this repository. The report is private: only the
maintainers can read it.

Give these details:

- the file or the catalog entry that has the problem, with its version and
  platform;
- what an attacker can do;
- the steps that show the problem.

Use the same form for a vulnerability in the Webstack app.

## Scope

This policy covers the build tools, the workflows, the catalog and its
signature, and the files that this repository publishes.

A vulnerability in a packaged program, such as PHP, nginx or MariaDB, belongs
to the project of that program. Report it to that project. The catalog gets
the corrected version after the project releases it.

## Supported versions

Only the newest catalog gets corrections. The app always reads the newest
catalog.
