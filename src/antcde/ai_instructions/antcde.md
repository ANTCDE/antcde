# antcde: how AI talks to ANT

antcde is the authenticated layer between you and the ANT API. It holds the API
tokens (in the OS keyring), guards writes, and logs every call. You only ever
see profile labels, never tokens.

**Start every task with `antcde auth whoami --json`**: it shows the user, the
licenses (workspaces) with roles, and the token expiry of the active profile.

## Rules

1. **API access only through antcde.** Run `antcde … --json`, or use the antcde MCP
   tools. Never call the API with `curl`, `fetch` or a script that carries a
   token. Never put a token in a prompt, an environment variable, a file or a
   commit. If something has no command yet, use `antcde api METHOD PATH --json`.
   An ANT MCP server may also be connected: it is fine for reading OpenAPI
   data, but Store, deploy, app tables, profiles and every write go through antcde.
2. **Writes: dry run first, `--yes` only on request.** Run a write with
   `--dry-run`, show the user the `planned` requests, and add `--yes` only
   when the user asked for that write. Without `--yes` a write exits 3 and
   nothing is sent. A profile with `writes: allow` skips this; those are meant
   for demo accounts only.
3. **Pick identities per call.** A profile is `env/label`, for example
   `alpha/default` or `production/demo-planner`. Choose one per command with
   `--profile env/label` (or `--as LABEL` in the active environment); as an
   MCP tool, pass `profile`. To work in another environment, change the
   profile per call; do not run `antcde env use` (it changes the stored default
   for the user). `--env ENV` exists, but only before the subcommand:
   `antcde --env alpha table seed`, never `antcde table seed --env alpha`.
4. **Never wait for prompts, never choose for the user.** With `--json` antcde
   never asks anything. When a choice is missing it exits 2 with
   `code: choice_required`; show the user the options in `details.choices`
   and pass their pick with the flag in `details.flag`. Only choose yourself
   when the user told you which one (a store category, a license, a project
   and release notes are the user's decisions).
5. **Read the exit code.**

   | Exit | Meaning | What to do |
   |---|---|---|
   | 0 | ok | use the JSON on stdout |
   | 1 | API, network or unexpected error | report `error`, `status` and `requestId` |
   | 2 | config or usage | follow `hint`; fix flags, `cwd` or dev/dev-settings.json |
   | 3 | write refused | ask the user; rerun with `--yes` only if they want the write |
   | 4 | auth | tell the user to run `antcde auth token add` (you cannot) |

6. **Errors are one flat JSON object** on stdout:
   `{"error", "code", "exitCode", "status", "requestId", "apiCode", "hint", "details"}`
   (optional fields only when known). Human output and logs go to stderr,
   which MCP does not pass on: everything you need is in the JSON.
7. **App and table commands run in an app directory.** From the MCP server
   (always in Claude Desktop) pass `cwd` with the absolute path of the app
   directory, or of a checkout with several apps.

## Concepts

| Term | Meaning |
|---|---|
| license | A workspace (customer or team) in ANT. Users say "werkruimte" or "workspace"; write "workspace (license)". Ids are uuids: `antcde license ls`. |
| project | A project inside a license; tables and records usually live here. `antcde project ls --name <part>` finds the id. |
| store app (app id) | An app in the App Store, published by one license. `app-id` in dev-settings.json; created by the first `antcde app deploy`. |
| installation (`resource_app_id`) | A store app installed on a license or project. Installing is not deploying. |
| version vs release channel | `antcde app deploy` uploads a *version*; users only get it once it is released to a *channel* (Stable, …). `antcde app status` shows both. |
| environment | `production`, `alpha`, … (`antcde env ls`); each has its own API and tokens. |
| profile | `env/label`: one token in the keyring for one environment, e.g. `alpha/default`. |
| `X-License-ID`, `X-Project-ID` | Context headers many routes need. `antcde api --license ID --project ID` sends them; `--dev-context` takes them from dev-settings.json. A license you are not a member of gives 403 (`license_not_member`). |
| names vs ids | antcde never turns names into ids. Look the id up first (`license ls`, `project ls --name`). |

`dev/dev-settings.json` in an app directory (written by `antcde init`,
`antcde app create`, `antcde app link`, `antcde app connect` and the first deploy):

```jsonc
{
  "environments": {
    "alpha": {"license": "<license-id>", "project": "<project-id>", "store": {"app-id": "<store-app-id>"}}
  },
  "project-required": true,          // the app runs in a project (false: on a license)
  "supported-scopes": ["project"],   // optional; default from project-required
  "categories": ["<category-uuid>"], // 1-2, only needed for the first deploy (new store app)
  "title": "…", "icon": "…", "color": "…",
  "profile": "default"               // optional label; never a token
}
```

## Recipes

1. **Find your way.** `antcde auth whoami --json` → `antcde license ls --json` →
   `antcde project ls --license <license-id> --json`. In an app directory:
   `antcde app status --json`.
2. **Another environment or identity.** Add `--profile alpha/default` to each
   call (MCP: `profile: "alpha/default"`). `antcde auth token ls --json` lists
   the profiles that exist; a missing one is for the user to add.
3. **Deploy an app.**
   1. `antcde app status --json` and `antcde app deploy --dry-run --json` (in the
      app directory, or pass the app name; MCP: `cwd`).
   2. A new store app needs 1-2 categories: on `choice_required`, show the
      categories to the user and pass their pick with `--category <uuid>`.
   3. Release notes: ask the user, or propose a text and get it approved;
      pass `--release-notes "…"` (or a `### v<version>` entry in CHANGELOG.md).
   4. Only then `antcde app deploy --yes --json`.
   5. Tell the user the version is uploaded but not released to a channel yet.
4. **Seed a table with test data.** `antcde table seed --table <name> --license
   <license-id> --project <project-id> --count 20 --dry-run --json`, show the
   plan, then the same with `--yes`. In an app directory without `--table`,
   every table in app-config.json is seeded.
5. **Find a project id.** `antcde project ls --name "<part of the name>" --json`
   (searches all licenses). Several matches: let the user pick.
6. **Any API route.** `antcde api GET licenses/<license-id>/tables --license <license-id> --json`.
   Query records with a read-only POST (no `--yes` needed):

   ```bash
   antcde api POST tables/query --license <license-id> --json --body '{"tables": [{
     "name": "TASKS", "project": "<project-id>", "as": "tasks",
     "columns": [{"name": "status", "conditions": [{"operator": "=", "value": "open"}]}, "title"]
   }], "limit": 100}'
   ```

   `columns: ["*"]` returns every column; operators: `=`, `!=`, `>`, `>=`,
   `<`, `<=`, `LIKE`, `IN`. Other POST/PUT/PATCH/DELETE routes are writes:
   `--dry-run` first.
7. **Upload files** (starter-kit assets, DMS, images): `--form name=value` for
   text fields and `--file field=@path` for files, both repeatable; a field
   name may repeat (`files[]`). This sends multipart/form-data instead of JSON
   and cannot be combined with `--body`. Paths are relative to the working
   directory (MCP: pass `cwd`, `form` and `files` as arrays).

   ```bash
   antcde api POST licenses/<license-id>/reseller/starter-kits/<kit-id>/seed/assets \
     --form folder=maps --file 'files[]=@maps/site.pdf' --file 'files[]=@maps/zones.geojson' \
     --dry-run --json
   ```

   The dry run lists field names, file names, sizes and types (never the
   contents); show it, then rerun with `--yes`. Files are streamed, so large
   uploads are fine. ANT reads multipart only on POST: for an update route
   use POST with `--form _method=PUT`.
8. **Connect antcde to Claude.**
   - Claude Code: `claude mcp add --scope user antcde -- <absolute path to antcde> mcp serve`
   - Claude Desktop: the user runs `antcde mcp desktop-config --write` (merges
     into `claude_desktop_config.json`, keeps a .bak), or adds this by hand
     (macOS `~/Library/Application Support/Claude/`, Windows
     `%APPDATA%\Claude\`; merge, do not overwrite), then restarts Claude Desktop:

     ```json
     {"mcpServers": {"antcde": {"command": "<absolute path to antcde>", "args": ["mcp", "serve"]}}}
     ```

     Desktop does not inherit the shell PATH, so the path must be absolute.
     For a fixed identity add `"--profile", "alpha/default"` to `args`.
   - A second identity: a second server, e.g. `antcde-demo` with
     `args: ["mcp", "serve", "--profile", "production/demo"]`.

## Limits: what antcde cannot do (do not improvise)

- Show, export or copy a token. There is no such command; refuse.
- Release, promote, roll back, list versions of or install store apps
  (`app release/promote/rollback/versions/install`): not in antcde yet. Do not
  guess Store routes with `antcde api`; tell the user it has to be done in ANT.
- Record events or realtime subscriptions.
- Translate names into ids (see recipe 5).
- Careful: `antcde table sync` makes ANT match app-config.json and **deletes
  columns** that are not in it (dry run first). `antcde table seed` without
  `--table` seeds **every** table in app-config.json.

## Error codes and what to do

| code | What to do |
|---|---|
| `no_environment` | no environment chosen: pass `--profile env/label`; the user can run `antcde env use ENV` |
| `env_position` | put `--env` before the subcommand, or use `--profile env/label` |
| `auth_missing`, `auth_invalid` | the user runs the `antcde auth token add …` from `hint`; you cannot |
| `keyring_unavailable` | the OS keyring cannot hold tokens (Linux/WSL: no Secret Service). Show the user `hint`; `antcde auth keyring` checks again. Do not suggest keyrings.alt yourself |
| `keyring_write_failed` | storing the token failed (Windows: too long for Credential Manager); show `hint` |
| `license_not_member` | wrong license id or no access: `antcde auth whoami`, `antcde license ls` |
| `token_scope` | the token lacks scope `api`; the user needs a full-access token |
| `not_found` | usually a name where an id belongs: follow `hint` |
| `choice_required` | show `details.choices` to the user, pass the pick with `details.flag` |
| `write_refused` | show the `--dry-run` plan, ask, rerun with `--yes` if the user agrees |
| `no_app_dir`, `app_not_found` | run in the app directory (MCP: `cwd`) or pass the app name |
| `preflight` | fix the app files listed in `details.errors` |
| `version_exists` | ask: bump with `--iv`, or `--bump-on-conflict` |
| `project_archived` | the project is archived; ask the user for another project |
| `missing_tool`, `build_failed` | pnpm or the build failed; the user runs `antcde app build` in a terminal |
| `partial_failure` | some items failed: report `details` |
| `binary_response` | add `--output <file>` to `antcde api` |
| `file_not_found` | a path in `--file` (or a file antcde needs) does not exist; check it against `cwd` |
| `file_changed` | a file got smaller during the upload; upload it again once it is complete |
| `rate_limited`, `unavailable` | wait a minute and retry once |

## Context first

- `antcde auth whoami --json`: who am I, in which licenses, admin or not
- `antcde license ls --json`, `antcde project ls --dev-context --json`
- `antcde app status --json`: what is deployed where
- `antcde help --json`: every command with its parameters and examples

## Commands

<!-- antcde:commands:start (generated by `python -m antcde.catalog --write-md`) -->

| Command | What it does | Writes | Example |
|---|---|---|---|
| `antcde api METHOD PATH [options]` | Call any ANT API route with the active profile's token. | yes | `antcde api GET licenses --json` |
| `antcde app build [QUERY] [options]` | Build an ANT app with pnpm build. Searches across all app directories. |  | `antcde app build` |
| `antcde app connect [options]` | Connect the app to a license and project in the active environment. |  | `antcde app connect --license <license-id> --project <project-id>` |
| `antcde app create [TITLE] [options]` | Create a new app with boilerplate from template. |  | `antcde app create "Site diary" --license <license-id> --project <project-id>` |
| `antcde app deploy [QUERY] [options]` | Build and deploy an app to the store: creates the store app on the first deploy, then uploads a new version (not yet released to a channel). | yes | `antcde app deploy --profile alpha/default --dry-run --json` |
| `antcde app link [QUERY] [options]` | Link local apps to their App Store apps and create or complete dev-settings.json. |  | `antcde app link --env all` |
| `antcde app serve [QUERY] [options]` | Serve an ANT app locally. Searches across all app directories. |  | `antcde app serve` |
| `antcde app status [QUERY] [options]` | Show local vs. store versions, release channels and installs per app × environment. |  | `antcde app status --json` |
| `antcde auth keyring` | Check that the OS keyring can hold antcde's tokens, without reading any. |  | `antcde auth keyring --json` |
| `antcde auth profile ls` | List profiles; the active one is marked. |  | `antcde auth profile ls --json` |
| `antcde auth profile set PROFILE [options]` | Configure a profile, e.g. allow writes without --yes for a demo account. | yes | `antcde auth profile set alpha/demo --writes allow` |
| `antcde auth profile use PROFILE` | Make a profile the active one (stored in the keyring). | yes | `antcde auth profile use production/demo-planner` |
| `antcde auth token add [options]` | Store an API token for a profile (env/label) in the keyring. |  | `antcde auth token add --env alpha` |
| `antcde auth token ls` | List profiles with their user, expiry and write policy. Never shows a token. |  | `antcde auth token ls --json` |
| `antcde auth token rm PROFILE` | Remove a profile's token from the keyring. | yes | `antcde auth token rm alpha/old-demo --yes` |
| `antcde auth token validate [PROFILE] [options]` | Check a profile's token against the API (`GET users`). |  | `antcde auth token validate --json` |
| `antcde auth whoami` | Show the active profile's user, licenses (admin, roles) and token expiry. |  | `antcde auth whoami --json` |
| `antcde env add NAME [options]` | Add an extra ANT environment (production is built in). |  | `antcde env add alpha --url https://api.alpha.example.com` |
| `antcde env ls` | List all environments with the active one marked and token status per environment. |  | `antcde env ls --json` |
| `antcde env rm NAME` | Remove an environment added with 'antcde env add'. |  | `antcde env rm alpha` |
| `antcde env show` | Show the active environment and profile, where they come from, and the API URL. |  | `antcde env show --json` |
| `antcde env use ENV` | Make an environment active (stored in the keyring) and validate its token. |  | `antcde env use alpha` |
| `antcde help [options]` | List every command. With --json: the full catalog (parameters, write and MCP flags, exit codes, error contract, profile precedence). |  | `antcde help --json` |
| `antcde init [options]` | Initialize dev-settings.json with boilerplate configuration. |  | `antcde init --license <license-id> --project <project-id> --title "Site diary"` |
| `antcde license ls` | List the licenses of the active profile, with admin flag and roles. |  | `antcde license ls --json` |
| `antcde mcp desktop-config [options]` | Add antcde to Claude Desktop's MCP servers (claude_desktop_config.json). |  | `antcde mcp desktop-config` |
| `antcde mcp serve` | Serve antcde's commands as MCP tools over stdio. |  | `antcde mcp serve` |
| `antcde project ls [options]` | List projects, per license. |  | `antcde project ls --name "App tests" --json` |
| `antcde project show PROJECT_ID` | Show one project. |  | `antcde project show <project-id> --json` |
| `antcde table pull [options]` | Get tables from ANT DB and update app-config.json with selected tables and columns. |  | `antcde table pull --json` |
| `antcde table seed [options]` | Seed tables with fake data: every table in app-config.json, or only the tables named with --table. | yes | `antcde table seed --count 20 --dry-run --json` |
| `antcde table seed-custom [options]` | Haal eerst projecttabellen op en seed alleen ondersteunde tabellen die echt bestaan. | yes | `antcde table seed-custom --dry-run --json` |
| `antcde table sync [options]` | Sync app tables and columns to match the given app-config.json file. | yes | `antcde table sync --dry-run --json` |
| `antcde version` | Show version and exit. |  | `antcde version --json` |

Options per command: `antcde help --json` (or `antcde <command> --help`).

<!-- antcde:commands:end -->
