# antcde — command line for the ANT platform

## Project Overview

CLI tool (`antcde`) for ANT application development and the authenticated layer between AI and the ANT API. Handles profiles/tokens, app creation and deployment, table sync and seeding, a generic `antcde api`, and an MCP server.

- **Language:** Python 3.10+
- **CLI Framework:** Typer (click underneath)
- **Key Dependencies:** keyring (credential storage), requests, rich (terminal UI), faker (data generation, imported lazily), mcp (MCP server SDK), platformdirs (state/config paths per OS)
- **Testing:** pytest, pytest-mock

## Key Entry Points

```
src/antcde/
├── entry.py                # Console script: runs the click tree, owns exit codes and the JSON error contract
├── __main__.py             # python -m antcde (used by MCP tool calls)
├── cli.py                  # Typer command tree (+ hidden deprecated aliases)
├── catalog.py              # Click tree as data: help --json, MCP tools, antcde.md command table
├── version.py              # __version__ from package metadata
├── core/
│   ├── context.py          # RunContext per invocation (json, yes, dry_run, profile, env, interactive)
│   ├── errors.py           # AntcdeError types with fixed exit codes (0/1/2/3/4/130)
│   ├── output.py           # emit()/emit_error(): one JSON document on stdout with --json
│   ├── prompts.py          # confirm/choose/text/secret; errors naming the flag when non-interactive
│   ├── globals.py          # --json/--yes/--dry-run/--as/--profile on every command
│   ├── meta.py             # @antcde_command(writes, mcp, long_running, destructive, alias_of)
│   ├── audit.py            # audit.jsonl per HTTP attempt
│   └── redact.py           # token masking for logs and dry-run output
├── auth/
│   ├── environments.py     # ENVIRONMENTS, retired envs
│   ├── profiles.py         # env/label profiles, keyring mapping + index, ANTCDE_TOKEN
│   └── jwt.py              # token expiry/id from the JWT payload (never logged)
├── api/
│   ├── client.py           # AntClient: headers, retries, write guard, dry-run, error mapping, audit
│   ├── store.py            # store app create, version upload, categories
│   ├── tables.py           # tables, columns, records, CSV import
│   └── context.py          # users, licenses, projects
├── mcp/server.py           # stdio MCP server (low-level Server), one subprocess per tool call (the binary itself when frozen)
├── ai_instructions/        # bundled AI docs; antcde.md (rules + generated command table), claude-md-snippet.md
└── commands/
    ├── auth.py             # env/token helpers for commands + hidden token store/validate aliases
    ├── auth_cmd.py         # auth token add|ls|rm|validate, auth profile ls|use|set
    ├── context_cmd.py      # auth whoami, license ls, project ls|show
    ├── api_cmd.py          # antcde api
    ├── help_cmd.py         # antcde help [--json|--claude-md]
    ├── mcp_cmd.py          # antcde mcp serve, antcde mcp desktop-config
    ├── env.py              # env show/ls/use (+ hidden env list, token switch)
    ├── init.py             # Project initialization (dev-settings.json)
    ├── create.py           # App creation (from template, + CLAUDE.md)
    ├── connect.py          # app connect (was app sync reconnect)
    ├── deploy.py           # Build + deploy to the store (create app / upload version)
    ├── build.py            # Local pnpm build (fuzzy app search)
    ├── serve.py            # Local dev server (fuzzy app finder)
    ├── status.py           # Read-only overview: local vs store versions per env
    ├── link.py             # Link local apps to store apps, write dev-settings.json
    ├── app_finder.py       # Shared: fuzzy search, workspace, dependencies
    ├── syncapptables.py    # table sync
    ├── app_tables_get.py   # table pull
    ├── seed.py             # table seed (CSV import)
    └── seed_custom.py      # table seed-custom (upsert from dev/seeds)
```

## CLI Commands

```
antcde [--env ENV] ...                    # Global: environment for this invocation only
antcde <any> [--json] [--yes] [--dry-run] [--as LABEL | --profile ENV/LABEL]
antcde version | help [--json|--claude-md] | init
antcde env [show|ls|use ENV]
antcde auth whoami
antcde auth token add|ls|rm|validate      # never prints a token
antcde auth profile ls|use|set
antcde app create|build|serve|deploy|status|link|connect
antcde table sync|pull|seed|seed-custom
antcde license ls | project ls|show
antcde api METHOD PATH                    # any route; token stays in antcde
antcde mcp serve | desktop-config         # MCP over stdio; register with Claude Desktop
```

Hidden/deprecated (one release): `token store|validate|switch`, `env list`, `app sync tables|pull|seed|seed-custom|reconnect`. `app publish`/`app update` are removed.

Profile precedence: environment `--profile/--as env/label` > `--env` > `ANTCDE_PROFILE` > `ANTCDE_ENV` > stored > error (exit 2, never a silent production default); label `--as/--profile` > `ANTCDE_PROFILE` > dev-settings `"profile"` > stored `current-profile` > `default`. `ANTCDE_TOKEN` replaces the keyring token (needs an explicit env, always write-guarded).

Exit codes: 0 ok, 1 error, 2 config/usage, 3 write refused, 4 auth, 130 interrupted.

## Conventions

- ANT calls only through `api.client.connect()` / `AntClient`; no `requests` or ant_connect in commands.
- Results via `core.output.emit(data, human=…)`; errors as `core.errors` types; prompts only via `core.prompts` with a flag equivalent.
- No code path may print a token. Tests use `tests/helpers.py` (FakeKeyring, FakeHttp, FakeResponse, run_as) and the `api`/`isolated` fixtures in `tests/conftest.py`; nothing touches the real keyring or network.
- After changing commands: `python -m antcde.catalog --write-md` (a test fails on drift).
- Mixed line endings in the repo: keep each file's existing CRLF/LF.

## Distribution

```
packaging/antcde.spec         # PyInstaller onedir build (console, bundled ai_instructions, no keyrings.alt)
scripts/smoke.py            # smoke test of a built binary (version, help --json, MCP session + tool call)
scripts/release_manifest.py # CI: tag/version/CHANGELOG check, archives, SHA256SUMS, latest.json
install/install.sh|.ps1     # installers (public download, gh optional, checksum, PATH, Claude Code/Desktop)
.github/workflows/          # test.yml (pytest on 3 OS), release.yml (tag v* -> GitHub Release)
docs/release.md             # release how-to and manual checklist
```

- Every release needs `### vX.Y.Z` in CHANGELOG.md and tag `vX.Y.Z` == `project.version`.
- State/config paths only via `core/paths.py`; pnpm only via `app_finder.pnpm()` (Windows `pnpm.cmd`).
- Every visible command has `examples=[…]` in `@antcde_command` (a test resolves them).

## Installation

```bash
pip install -e '.[test]'    # Development (editable install)
pytest
```

## Typical Workflow

1. `antcde env use <env>` → `antcde auth token add` — pick environment, store API token
2. `antcde init` — configure dev-settings.json (or `antcde app create`)
   (existing app already in the store? `antcde app link --map … --write` before the first deploy)
3. `antcde table pull` → `antcde table sync` → `antcde table seed` — sync database
4. `antcde app deploy --dry-run` → `antcde app deploy --yes` — build + deploy (categories in dev-settings for a new store app)
