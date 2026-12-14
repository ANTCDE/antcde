# antcde

**antcde — command line for the ANT platform.** It builds, deploys and
syncs ANT apps, and it is the authenticated layer between AI (Claude and
others) and the ANT API: tokens stay in antcde, writes are guarded, every
call is logged.

## Distribution

antcde is open source under the [MIT license](LICENSE). Each release (a `v*`
tag) is published as a [GitHub Release](https://github.com/ANTCDE/antcde/releases)
with a standalone binary per OS, installers and the Python wheel; see
[Install](#install). It is not on PyPI (yet), so `pip install antcde` does not
work; install the wheel or from git instead.

## Requirements

- **Python 3.10 or higher**, only for the Python install (the binary needs none)
- **Node.js and [pnpm](https://pnpm.io/)**, only for `app build|serve|deploy`
  — `antcde` shells out to `pnpm build` / `pnpm dev`
- **git** — used by `antcde app create` to clone the app template
- A working OS keyring (macOS Keychain, Windows Credential Manager, or
  `libsecret`/`gnome-keyring` on Linux). API tokens are stored there, never in
  a file in your project. With the `keyrings.alt` PlaintextKeyring backend
  (common on WSL) tokens end up unencrypted on disk; `antcde auth token ls`
  warns about that.

## Install

One binary per OS, no Python and no GitHub account needed.

**macOS, Linux and WSL**

```bash
curl -fsSL https://github.com/ANTCDE/antcde/releases/latest/download/install.sh | sh
```

The installer downloads the latest release, checks the archive against
SHA256SUMS, installs antcde into `~/.local/share/antcde/<version>` with the
command `~/.local/bin/antcde`, adds that folder to your PATH, offers to connect
Claude Code and Claude Desktop, and asks which environment to use. On macOS the
build is not signed yet: the installer removes the download quarantine so
Gatekeeper does not block it, and the first token access asks for Keychain
permission ("Always allow"; after an update macOS asks again).

**Windows (PowerShell)**

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://github.com/ANTCDE/antcde/releases/latest/download/install.ps1 | iex"
```

antcde lands in `%LOCALAPPDATA%\antcde\<version>`; `%LOCALAPPDATA%\antcde\current`
points at the latest and is on your user PATH. If SmartScreen or Defender
warns about the unsigned `antcde.exe`: "More info" → "Run anyway".

**Offline or behind a proxy**: download `latest.json`, `SHA256SUMS`, the
installer and the archive for your OS from the
[releases page](https://github.com/ANTCDE/antcde/releases) into one folder and
run the installer from there (`sh install.sh`, or
`powershell -ExecutionPolicy Bypass -File .\install.ps1`); it then installs
from that folder. The installers download with curl/wget
(`Invoke-WebRequest` on Windows); the GitHub CLI is only tried as a fallback
when it is installed.

**Then**

```bash
antcde auth token add     # paste your ANT API token; it goes into the OS keyring
antcde auth whoami
```

Options: `--version 0.3.0`, `--claude`/`--no-claude`, `--env production`,
`--no-prompt` (PowerShell: `-Version`, `-Claude`/`-NoClaude`, `-Env`,
`-NoPrompt`); with the one-liner use `sh -s -- --no-prompt …`. To update, run the installer again. Connect Claude later with
`claude mcp add --scope user antcde -- <path from the installer> mcp serve`
(Claude Code) and `antcde mcp desktop-config --write` (Claude Desktop, then
restart it).

**Linux and WSL: a keyring for tokens.** antcde keeps tokens in a Secret
Service keyring. A fresh WSL or server install usually has none, and then every
command that needs a token stops with `keyring_unavailable` (exit 4). The
installer checks this and explains it; check yourself with
`antcde auth keyring`. Fix it with one of:

- **gnome-keyring**: `sudo apt install gnome-keyring`, then per terminal
  `dbus-run-session -- bash` and `gnome-keyring-daemon --unlock` (type a
  password for the keyring, then Ctrl-D). On a Linux desktop it usually runs
  already.
- **KeePassXC** with *Settings → Secret Service Integration* enabled and the
  database unlocked.
- **Per session, without a keyring**: `export ANTCDE_TOKEN=…` together with
  `--env`/`ANTCDE_ENV` (writes always need `--yes`).

`keyrings.alt` stores tokens **unencrypted** in a file. It is not in the
binary; with a pip/pipx install you can add it as a conscious choice
(`pipx inject antcde keyrings.alt`), and `antcde auth keyring` will then warn.

## Installation (Python, for developers)

Recommended — install as an isolated tool with [pipx](https://pipx.pypa.io/):

```bash
pipx install git+https://github.com/ANTCDE/antcde.git
```

With plain pip:

```bash
pip install git+https://github.com/ANTCDE/antcde.git
```

From a local checkout (for working on `antcde` itself):

```bash
git clone https://github.com/ANTCDE/antcde.git
cd antcde
pip install -e .          # editable install
pip install -e '.[test]'  # plus test dependencies
```

Verify:

```bash
antcde version
```

## Quickstart

```bash
antcde env use production              # pick the environment you work against
antcde auth token add                  # paste your ANT API token (input is hidden)
antcde auth whoami                     # who am I, which licenses
cd path/to/your-app
antcde app deploy --dry-run            # build and check everything, send nothing
antcde app deploy --yes                # build + create the store app or upload a new version
```

## Concepts

### Profiles: environment + label

A profile is `env/label`, e.g. `production/default` or `production/demo-planner`.
Each profile has its own token in the keyring, so you can keep a personal token
and demo accounts side by side and use them in parallel.

Keyring service `antcde`:

| Keyring entry | Holds |
| --- | --- |
| `token:<env>/<label>` | the token of one profile, e.g. `token:alpha/default` |
| `current-profile` | the active profile, `env/label` (`antcde env use`, `antcde auth profile use`) |
| `profiles` | the list of profiles with metadata only (write policy, user name), never tokens |

Resolution per invocation, nothing global:

- **environment**: `--profile env/label` (or `--as env/label`) > `--env` > `ANTCDE_PROFILE` > `ANTCDE_ENV` > stored (`antcde env use`) > error. There is no silent fallback to production.
- **label**: `--as`/`--profile` > `ANTCDE_PROFILE` > `"profile"` in `dev/dev-settings.json` (a label, never a token) > stored > `default`.
- **CI**: `ANTCDE_TOKEN` replaces the keyring token for the resolved profile; it needs an explicit environment (`--env`/`ANTCDE_ENV`) and its writes always need `--yes`.

### Global options

Every command accepts these, before or after the subcommand:

| Option | Effect |
| --- | --- |
| `--json` | Exactly one JSON document on stdout (data, or the error object); human output and logs go to stderr |
| `--yes`, `-y` | Confirm writes and prompts (`--force` is a hidden alias) |
| `--dry-run` | Do the reads, show the planned writes (with `Bearer ***`) without sending them |
| `--as LABEL` | Profile label in the active environment (or `env/label`) |
| `--profile ENV/LABEL` | Profile to use |

Root-only: `--env ENV` (this invocation only), `--verbose/-v`, `--quiet/-q`, `--log-file PATH`.

### Writes are guarded

Every POST/PUT/PATCH/DELETE to ANT (except the read-only POSTs such as
`tables/query`) needs `--yes`, an interactive confirmation, or a profile with
`writes: allow` (`antcde auth profile set production/demo --writes allow --yes`,
meant for demo accounts). Otherwise the command exits 3 and nothing is sent.

### Exit codes and errors

| Exit | Meaning |
| --- | --- |
| 0 | ok |
| 1 | error (API, network, unexpected) |
| 2 | config or usage (bad flags, missing dev-settings, no environment, a choice is needed but there is no TTY) |
| 3 | write refused |
| 4 | auth (no token, token rejected, keyring unreadable) |
| 130 | interrupted |

With `--json` a failure prints one flat object:

```json
{"error": "…", "code": "write_refused", "exitCode": 3, "status": 422,
 "requestId": "<uuid>", "apiCode": "AUTH403LICENSE", "hint": "…", "details": {…}}
```

Without `--json` the same information goes to stderr, including `requestId:`
for API errors (it is the `X-Request-Id` antcde sent, for support).

Prompts only appear on a TTY without `--json`. Otherwise a missing choice is
exit 2 with `code: choice_required`, the options in `details.choices` and the
flag to pass in `hint`.

### Audit log

Every HTTP attempt is appended to `audit.jsonl` in antcde's state directory
(`$XDG_STATE_HOME/antcde` when set; otherwise Linux `~/.local/state/antcde`,
macOS `~/Library/Application Support/antcde`, Windows `%LOCALAPPDATA%\antcde`;
rotated at 10 MB): time, command,
profile, method, path, query, status, requestId, duration, write flag and
outcome (`ok`, `error`, `refused`, `dry-run`). Never bodies, never headers.

## Commands

`antcde help` lists everything; `antcde help --json` is the full catalog
(parameters, write/MCP flags, exit codes, error contract).

| Group | Commands |
| --- | --- |
| `auth` | `whoami`, `token add\|ls\|rm\|validate`, `profile ls\|use\|set` |
| `env` | `show` (also bare `antcde env`), `ls`, `use` |
| `app` | `create`, `build`, `serve`, `deploy`, `status`, `link`, `connect` |
| `table` | `sync`, `pull`, `seed`, `seed-custom` |
| `license` / `project` | `license ls`, `project ls\|show` |
| `api` | `antcde api METHOD PATH` — any route, with the token kept inside antcde |
| `mcp` | `mcp serve` — antcde as an MCP server for AI clients |
| other | `init`, `help`, `version` |

Deprecated, hidden for one release: `token store|validate|switch` (use
`auth token add|validate`, `env use`), `env list` (use `env ls`),
`app sync tables|pull|seed|seed-custom|reconnect` (use `table …`, `app connect`).
`app publish` and `app update` are gone: use `app deploy`.

### auth

```bash
antcde auth token add                          # default profile of the active env (hidden input)
antcde auth token add --env production --as demo-planner --writes allow
echo "$TOKEN" | antcde auth token add --env alpha --stdin
antcde auth token ls                           # profile, user, expiry, policy — never the token
antcde auth token validate alpha/default
antcde auth token rm production/demo-planner --yes
antcde auth profile use production/demo-planner --yes
antcde auth whoami --json                      # user, licenses (admin, roles), token expiry
```

There is no command that prints a token.

### env

```bash
antcde env                 # active environment and profile, where they come from, API URL
antcde env ls              # all environments; * marks the active one, ✓/✗ = default token stored
antcde env use alpha       # make alpha active (persists) and validate its token

# One-off, without changing the stored environment
antcde --env accept app status
ANTCDE_ENV=accept antcde app deploy --yes
```

Only `production` (`https://api.antcde.io`) is built in. Another ANT API, such
as a test or staging environment you have access to, is added once per user;
it is kept in `environments.json` in the antcde config directory:

```bash
antcde env add alpha --url https://api.alpha.example.com   # then: antcde auth token add --env alpha
antcde env rm alpha                                         # only after its tokens are removed
```

An added environment cannot be redefined with another URL, and `env rm`
refuses while tokens for it are stored, so a token never reaches a different
host than the one it was added for.

Environments: `production`, `alpha`, `accept`. The former `demo` environment has
been retired; a stored `demo` stops with a message, its token is left untouched.

### init

Create `./dev/dev-settings.json` for the app in the current directory. Prompts for
license, project, title and project-required on a TTY; non-interactive:

```bash
antcde init --license <id> --project <id> --title "My App" --project-required
```

### app create

Clone the ANT Vue template into `ca_<title>`, write `dev/dev-settings.json`,
copy the AI instructions to `dev/ai-instructions/` and add a `CLAUDE.md` that
tells AI to use antcde (unless the template already has one).

```bash
antcde app create                                   # interactive
antcde app create "My App" --license <id> --project <id>
```

### app deploy

Build and deploy to the store: the first deploy for an environment creates the
store app (and writes its app-id to `dev-settings.json`), every deploy uploads a
new version. The version is **not** put in a release channel; release it in the
store (an `app release` command follows).

```bash
antcde app deploy --dry-run                     # build + validate, show planned requests
antcde app deploy --yes --release-notes "Fixes the filter"
antcde app deploy form-builder --yes --iv       # fuzzy app name, bump version first
antcde app deploy --yes --bump-on-conflict      # version exists? bump, rebuild, retry
```

`dev/dev-settings.json` needs, besides license and app-id per environment:

| Key | Use |
| --- | --- |
| `title`, `icon`, `color` | store app metadata; an icon is required |
| `categories` | 1–2 store category uuids, needed for a new store app (or `--category`, repeatable); on a TTY antcde lets you pick and writes them back |
| `supported-scopes` | optional, `["project"]` and/or `["license"]`; default from `project-required` |
| `tagline`, `availability` | optional |

Release notes come from `--release-notes`, `--release-notes-file`, or a
`### v<version>` entry in the build's root `CHANGELOG.md`; without them deploy
stops before uploading. The build is uploaded as multipart with an
`X-Idempotency-Key` per build, so retrying the same build is safe.

**Where the build artifact comes from.** There is no fixed ZIP filename: each app
names its own archive in its `zip` script in `package.json`. `antcde` resolves it in
this order:

1. `app-config.json` → `store.build` (e.g. `"./dist/collab-gis-viewer.zip"`)
2. `dev/dev-settings.json` → `build`
3. the single `*.zip` in `dist/`

Options: `--iv`, `--major`, `--install/-i`, `--list/-l`, `--category`,
`--release-notes`, `--release-notes-file`, `--bump-on-conflict`.

### app status

Read-only overview of what is deployed where. One row per app × environment
(from `dev/dev-settings.json`), showing:

- **License**: name of the publisher license from `dev-settings.json` for that
  environment (looked up once per environment; a short id if the name can't be fetched)
- **Local**: version in `app-config.json` (what a deploy uploads; falls back to `package.json`)
- **Store**: latest version uploaded to the app store
- **Channels**: active version per release channel (`*` marks the default channel)
- **Inst**: install count (from impact-analysis; needs admin on the publisher license)
- **Note**: drift signals — `local ahead`, `store ahead`, `unreleased` (newest
  upload is not active on any channel), `pkg/app-config mismatch` — or why a
  row was skipped (`not configured`, `no license`, `not deployed`, ...)

```bash
antcde app status                                   # all apps in the checkout, current environment
antcde app status form --env all                    # one app (fuzzy), all configured environments
antcde app status --env alpha --json --no-installs
```

Failures are reported per cell (`no token`, `token expired`, `no access`,
`not on store (stale app-id?)`, `unreachable`); the rest of the overview is still
shown, and environment-wide problems are listed once below the table. Without a
multi-app checkout it reports on the app in the current directory.

### app link

Link local apps to the App Store apps our licenses own, and create or complete
`dev/dev-settings.json`. Run it before the first deploy of an app that already
exists in the store: without an app-id, `antcde app deploy` creates a *second*
store app instead of uploading to the existing one.

```bash
antcde app link --map antcde-link.json            # dry run (default): show what would change
antcde app link --map antcde-link.json --write    # apply
antcde app link --env alpha --map antcde-link.json
```

Only folders with an `app-config.json` are considered. Matching, first rule wins:

| Match | Meaning | Without a decision |
| --- | --- | --- |
| `decided` | listed in the decision file | follows the file |
| `verified` | existing app-id is owned by one of our licenses | keep |
| `stale` | existing app-id is not owned by any of our licenses | skip, never touched |
| `exact` | one store app whose title equals the folder/package/app-config/dev-settings name (normalised) | link |
| `ambiguous` | several exact matches, or one store app claimed by several folders | needs decision |
| `fuzzy` | similar title only | needs decision; the app is not touched at all |
| `none` | no candidate | empty app-id, default license |

Write rules:
- Existing non-empty values are never replaced. The single exception is the
  license, and only when the decision file lists it under `override`; each such
  change is listed under "Overrides".
- Empty fields are filled: license (owner of the linked store app, else the
  default), app-id, and project — the default project only when the license is
  the default license. Missing `title`/`icon`/`color`/`project-required` are taken
  from `app-config.json` `store`, then the store app, then the `antcde init` defaults.
  New files also get `"categories": []`.
- Each file keeps its line endings, indentation and final newline. A second run
  after `--write` changes nothing.

Decision file (JSON, one block per environment):

```json
{
  "production": {
    "defaults": {"license": "<license-id>", "project": "<project-id>"},
    "apps": {
      "ca_some-app":  {"app_id": "<store-app-id>", "license": "<license-id>", "override": ["license"]},
      "ca_other-app": {"app_id": null, "comment": "not published, never link"},
      "ca_third-app": {"needs_decision": "which license?"}
    }
  }
}
```

- `app_id`: a store app id forces the link (it must be owned by one of our
  licenses); `null` means never link. Omit it to use normal matching.
- `license`: license to use; omitted means the owner of the linked store app.
- `override`: `["license"]` allows replacing an existing, different license.
- `needs_decision`: leave the app untouched and show this text.

### app connect

Point the app in the current directory at another license and project in the
active environment (was `app sync reconnect`).

```bash
antcde app connect                                   # interactive
antcde app connect --license <id> --project <id> --yes
```

### app serve / app build

Start a local Vite dev server, or run `pnpm build`. With an app name they use
fuzzy search across a multi-app checkout (see [Multi-app search](#multi-app-search)).

```bash
antcde app serve --list
antcde app serve bim                      # fuzzy; pick from a list when several match
antcde app serve bim-model-viewer --port 5180
antcde app serve form-builder --install   # pnpm install first
antcde app build form-builder
```

If `node_modules` is missing, `pnpm install` runs from the workspace root, and the
app is added to `pnpm-workspace.yaml` when it is not listed yet.

### table

Work on the app's tables in the configured project (or license, for apps that
are not project-bound), from `app-config.json`:

```bash
antcde table pull --table orders --yes           # definitions from ANT into app-config.json
antcde table sync --dry-run                      # what would change in ANT
antcde table sync --yes                          # create tables/columns, delete extra columns
antcde table seed --count 50 --yes               # fake data via CSV import
antcde table seed-custom --yes                   # rows from dev/seeds/<TABLE>.seed.json (upsert)
```

- `table sync` creates missing tables and columns and **deletes columns that are
  not in the config** (a non-destructive `schema apply` follows).
- `table pull` takes `--table NAME` (repeatable); `--yes` pulls all tables.
- `table seed` generates values the importer accepts (booleans `true/false`,
  dates `YYYY-MM-DD`, dropdown values from the column's options) and imports
  one CSV per table; 100+ rows run as a background job that antcde waits for
  (`--no-wait` returns the job id).

### license / project

```bash
antcde license ls
antcde project ls --license <id> --name bridge
antcde project ls --dev-context --archived
antcde project show <project-id>
```

### api

An authenticated request to any route, like `gh api`. The path is relative to
`/api/2.0/` (or starts with `/api/`); full URLs and other hosts are refused.

```bash
antcde api GET licenses
antcde api GET store/apps --query store_mode=owned --license <id> --include
antcde api POST tables/query --body @query.json --dev-context
antcde api DELETE columns/<id> --dry-run
antcde api GET files/<id>/download --output file.pdf
antcde api POST licenses/<id>/reseller/starter-kits/<kit>/seed/assets \
  --form folder=maps --file 'files[]=@site.pdf' --file 'files[]=@zones.geojson' --dry-run
```

Options: `--license`, `--project`, `--dev-context`, `--query k=v` (repeatable),
`--body '<json>'|@file|-`, `--include` (status, requestId, selected headers),
`--output FILE` (required for binary responses).

Uploads: `--form name=value` and `--file field=@path` (both repeatable; a
field may repeat, e.g. `files[]`) send multipart/form-data instead of JSON;
they cannot be combined with `--body`. Files are streamed from disk, so a
500 MB upload does not end up in memory. `--dry-run` shows the field names,
file names, sizes and types, never the contents. ANT (PHP) reads multipart
only on POST; for an update route use POST with `--form _method=PUT`.

## Using antcde from AI

- **Rules for AI** are in [`ai_instructions/antcde.md`](src/antcde/ai_instructions/antcde.md):
  API access only via `antcde … --json`, never `curl` with a token, `--dry-run`
  before writes, `--yes` only on request, profiles via `--as`.
- **App repos**: `antcde app create` adds a `CLAUDE.md`; for an existing repo run
  `antcde help --claude-md >> CLAUDE.md`.
- **MCP**: register antcde with Claude Code:

  ```bash
  claude mcp add --scope user antcde -- antcde mcp serve
  claude mcp add --scope user antcde-demo -- antcde mcp serve --profile production/demo-planner
  ```

  and with Claude Desktop (absolute path, merged into
  `claude_desktop_config.json`; restart Claude Desktop afterwards):

  ```bash
  antcde mcp desktop-config --write
  antcde mcp desktop-config --name antcde-demo --serve-profile production/demo-planner --write
  ```

  Claude Desktop starts the server in its own working directory, so app and
  table tools need `cwd` (the AI instructions say so).

  Every command marked for MCP becomes a tool (`app_deploy`, `auth_whoami`,
  `api`, …) with its parameters plus `profile`, `dry_run`, `yes` (write tools)
  and `cwd`. Each call runs `antcde --json …` in its own process, so the token
  never leaves antcde. Not exposed: `auth token add|rm`, `auth profile use|set`,
  `env use`, `app serve`, `mcp serve`, `mcp desktop-config`.

## Multi-app search

`app serve`, `app build`, `app deploy`, `app status` and `app link` accept an app
name and resolve it by fuzzy search. This is a convenience for checkouts that
hold many apps side by side; it is **not** required to use `antcde`.

If you work on a single standalone app, just run the commands from inside the app
directory with no name argument — that path needs no checkout root at all.

For multi-app search, `antcde` walks up from the current directory looking for a
root containing `ant-os/` or `packages/ant-apps/` (or one of the `ANTCDE_APP_DIRS`
folders), then scans `ant-os/packages/ant-apps`, `packages/ant-apps`, `apps` and
`packages` for app folders. Environment variables tailor this to your layout:

| Variable | Purpose |
| --- | --- |
| `ANTCDE_APPS_ROOT` | Absolute path to the root to search from |
| `ANTCDE_APP_DIRS`  | Search directories relative to that root (`os.pathsep`-separated); replaces the defaults, and a directory holding one of them counts as a root |
| `ANTCDE_APP_PREFIXES` | Comma-separated name prefixes your apps use (e.g. `acme-,acme_`); `app link` ignores them when matching folder and store names (`app-` always) |

```bash
export ANTCDE_APPS_ROOT=~/dev/my-apps
export ANTCDE_APP_DIRS=apps:experiments
export ANTCDE_APP_PREFIXES=acme-
antcde app serve --list
```

## Development

```bash
pip install -e '.[test]'
pytest
python -m antcde.catalog --write-md   # after changing commands: refresh antcde.md
```

Build the distribution artifacts:

```bash
pip install build
python -m build          # writes dist/*.whl and dist/*.tar.gz
pip install dist/*.whl '.[build]' && pyinstaller packaging/antcde.spec --noconfirm   # binary in dist/antcde/
python scripts/smoke.py dist/antcde/antcde
```

Releases are built by CI from a tag: see [docs/release.md](docs/release.md).
Every release needs a `### v<version>` section in [CHANGELOG.md](CHANGELOG.md).

### Adding a command

1. Write the callback in `src/antcde/commands/`, decorated with
   `@antcde_command(writes=…, mcp=…, long_running=…, examples=[…])` (from
   `antcde.core.meta`); every command needs at least one example.
2. Talk to ANT only through `antcde.api.client.connect()` (profile,
   retries, write guard, dry-run, audit), raise `antcde.core.errors`
   types, return data with `antcde.core.output.emit(data, human=…)`, and
   ask questions only through `antcde.core.prompts` (each prompt needs a
   flag equivalent).
3. Register it in `src/antcde/cli.py`, then run
   `python -m antcde.catalog --write-md`. The contract tests check every
   command for the JSON contract, exit codes and the write guard.
