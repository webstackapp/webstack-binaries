# webstack-binaries

This repository builds and signs the binaries that the Webstack app downloads
when it needs them: PHP, web servers and services for macOS, Linux and
Windows.

## Status

The repository is in early development. The build tools and workflows are not
here yet, and there is no release.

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
