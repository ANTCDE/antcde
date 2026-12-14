# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Report it privately
through GitHub: **Security → Report a vulnerability** on
[ANTCDE/antcde](https://github.com/ANTCDE/antcde/security/advisories/new).
We acknowledge a report within five working days and keep you informed until
it is fixed.

Useful to include: the antcde version (`antcde version`), your OS, the command
you ran, and what happened. Never include an API token; antcde itself never
prints one (`--dry-run` shows `Bearer ***`).

## Supported versions

Only the latest release receives security fixes. Update by running the
installer again.

## Scope

antcde keeps ANT API tokens in the OS keyring and refuses unconfirmed writes.
A way to make antcde print, log or send a token anywhere other than the
configured ANT API host, or to write without `--yes` or a `writes: allow`
profile, is a vulnerability. Problems in the ANT platform itself are outside
this repository's scope.
