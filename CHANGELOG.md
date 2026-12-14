# Changelog

Every release has a `### v<version>` section; the release workflow refuses a
tag without one and uses the section as the GitHub Release notes.

### v0.3.0

antcde 0.3.0, the first public release: a standalone binary for macOS,
Windows and Linux/WSL with installers, besides the Python wheel. Licensed
under MIT.

- Install without a GitHub account: the installers download from the public
  release (`releases/latest/download/…`); `gh` is used only when present.
- Profiles per environment and label (`env/label`) with tokens in the OS
  keyring (service `antcde`); `antcde auth token add|ls|rm|validate`,
  `antcde auth profile ls|use|set`, `antcde auth whoami`, `antcde auth keyring`,
  `ANTCDE_TOKEN` for CI. No silent production default.
- Only `production` is built in; other ANT APIs are added per user with
  `antcde env add NAME --url URL` (and removed with `antcde env rm`).
- One JSON contract: `--json`, `--yes`, `--dry-run`, `--as`/`--profile` on
  every command; exit codes 0/1/2/3/4/130; every error has a code and a hint.
- Writes need `--yes` (or a profile with `writes: allow`); every HTTP call is
  logged in `audit.jsonl`.
- `antcde app create|build|serve|deploy|status|link|connect`.
- `antcde table sync|pull|seed|seed-custom`.
- `antcde api METHOD PATH`, with file uploads: `--form name=value` and
  `--file field=@path` send multipart/form-data, streamed from disk.
- `antcde license ls`, `antcde project ls|show`.
- `antcde mcp serve`: every command as an MCP tool; `antcde mcp desktop-config`
  registers it with Claude Desktop; `antcde help --json`.
- AI instructions (`antcde.md`): concepts, recipes, limits, error codes, and
  examples on every command.
- App discovery in a multi-app checkout follows `ANTCDE_APP_DIRS`; your own
  app name prefixes for `antcde app link` go in `ANTCDE_APP_PREFIXES`.
- Breaking for pre-0.2 installs: the old command name, its environment
  variables and the one-time keyring and state-directory migrations are gone.
  Installs on 0.2.x keep their tokens.
