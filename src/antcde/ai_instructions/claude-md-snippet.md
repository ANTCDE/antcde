## ANT access (antcde)

- Talk to ANT only through `antcde … --json` or the antcde MCP server
  (`claude mcp add --scope user antcde -- antcde mcp serve`; use the absolute
  path to antcde if it is not on PATH).
  Never use `curl`/`fetch` with a token, and never put tokens in prompts,
  environment variables or files.
- Start with `antcde auth whoami --json`. Use ids, not names
  (`antcde license ls`, `antcde project ls --name …`).
- Writes: run with `--dry-run` first; add `--yes` only when I ask for the write.
- Pick an identity per call with `--profile env/label` (MCP: `profile`);
  `--env` only goes before the subcommand.
- Choices (store category, license, project, release notes) are mine: show me
  the options from `details.choices`, do not pick one yourself.
- Exit codes: 0 ok, 1 error, 2 config/usage (follow `hint`), 3 write refused,
  4 auth (ask me to run `antcde auth token add`).
- Recipes, limits and the full command list: `dev/ai-instructions/antcde.md`
  and `antcde help --json`.
