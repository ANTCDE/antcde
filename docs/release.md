# Releasing antcde

A release is a tag `v<version>` on main. CI (`.github/workflows/release.yml`)
builds and tests everything and publishes a GitHub Release; nothing is built
or uploaded by hand.

## 1. Prepare (in a PR)

1. Set the version in `pyproject.toml` (`version = "X.Y.Z"`).
2. Add a `### vX.Y.Z` section at the top of `CHANGELOG.md`: what changed for
   users. It becomes the release notes; the workflow refuses a tag without it.
3. Merge to main once `test.yml` is green (Ubuntu, Windows, macOS).

## 2. Dry run (optional, recommended for the first release)

GitHub → Actions → **release** → *Run workflow* on main (or on a branch).
This builds the wheel and the four binaries, smoke-tests each (version,
`help --json`, an MCP session with a tool call), runs both installers on
Ubuntu, macOS and Windows, and keeps the result as the `dist-X.Y.Z` artifact.
The installers run twice: from a download folder, and over HTTP from a local
server laid out like `releases/latest/download/…` and
`releases/download/vX.Y.Z/…`, with a `gh` on PATH that fails the job when it is
called. It does not publish.

## 3. Release

```bash
git checkout main && git pull
git tag vX.Y.Z
git push origin vX.Y.Z
```

The workflow checks that the tag matches `project.version` and the changelog,
builds, tests, and creates the GitHub Release `vX.Y.Z` with:

| File | What |
|---|---|
| `antcde-X.Y.Z-macos-arm64.tar.gz` | Apple Silicon (built on macos-15) |
| `antcde-X.Y.Z-macos-x86_64.tar.gz` | Intel Mac (macos-15-intel) |
| `antcde-X.Y.Z-windows-x64.zip` | Windows 10/11 |
| `antcde-X.Y.Z-linux-x86_64.tar.gz` | Linux and WSL |
| `antcde-X.Y.Z-py3-none-any.whl` | Python install (`uv tool install` / `pipx install`) |
| `install.sh`, `install.ps1` | installers |
| `SHA256SUMS`, `latest.json` | checksums; version and asset per platform for the installers |
| `CHANGELOG.md` | full changelog |

The archives hold a onedir build (`antcde/antcde` plus `antcde/_internal/`), not a
single file: the MCP server starts antcde once per tool call, and a onefile
build unpacks itself on every start (measured 0.40 s vs 0.7-0.9 s on Linux).

## 4. Check

- The release page lists all files above; `latest.json` has four assets.
- On a machine without a GitHub login, the one-liners from the README:
  `curl -fsSL https://github.com/ANTCDE/antcde/releases/latest/download/install.sh | sh`
  (or the PowerShell one), then `antcde version` and `antcde auth whoami`.

If something is wrong: delete the release and the tag
(`gh release delete vX.Y.Z --cleanup-tag`), fix, bump the patch version, and
release again. Never move a published tag.

## 5. Manual checklist (per OS)

These cannot be tested in CI. Check on a clean machine:

- [ ] The one-liner installer ran without errors and without a GitHub account;
      a new terminal finds `antcde`.
- [ ] macOS: Gatekeeper did not block antcde; the Keychain asked once on the first
      `antcde auth token add` / `whoami` ("Always allow"). Note whether it asks
      again after an update (expected while the build is unsigned).
- [ ] Windows: SmartScreen/Defender behaviour; `antcde auth token add` stored the
      token in Credential Manager (a `keyring_write_failed` error means the
      token is too long for it: report it).
- [ ] Linux/WSL: `antcde auth keyring` says ok. If not (`keyring_unavailable`),
      follow its hint: gnome-keyring or KeePassXC with Secret Service, or
      `ANTCDE_TOKEN` per session; keyrings.alt only as a conscious, unencrypted
      choice (README, "Linux and WSL").
- [ ] `antcde env use production` and `antcde auth whoami` work.
- [ ] Claude Code: `claude mcp list` shows antcde; a question like "in which
      workspaces am I?" is answered through antcde.
- [ ] Claude Desktop: after a restart antcde's tools are listed; an app/table
      task works when the app folder is given (`cwd`).
- [ ] Optional: `antcde app build` in an app (needs Node.js and pnpm).

## Later

- Code signing (Apple Developer ID + notarization, a Windows code-signing
  certificate); then the Gatekeeper and Keychain steps above go away.
- `antcde self-update` reading `latest.json`.
- PyPI, so that `pipx install antcde` works.
