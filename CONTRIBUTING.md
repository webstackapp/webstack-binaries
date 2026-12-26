# Contributing

Use a neutral, impersonal tone in all public text: files, commit messages,
issues, pull requests and comments. Do not include personal information, such
as private email addresses, computer names, user names or home folder paths.

`scripts/check-public-text.mjs` finds this information. GitHub Actions runs it
for pull requests, and for the issues and comments of maintainers and
contributors. To run it also before each push, turn on the Git hook once in
each clone (Node.js is necessary):

```sh
git config core.hooksPath .githooks
```

Use a GitHub `noreply` address as the Git email address. The script reads
private terms, such as computer names, from the environment variable
`PRIVATE_TERMS` or from the file `~/.config/private-terms`. Separate the terms
with commas or new lines.

Contributions are published under the [MIT licence](LICENSE) of this repository.

To report a security problem, see [SECURITY.md](SECURITY.md).
