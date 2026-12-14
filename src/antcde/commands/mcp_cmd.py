"""`antcde mcp serve`: run antcde as an MCP server over stdio; `antcde mcp desktop-config`: register it."""

import contextlib
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import anyio
import typer

from antcde.auth import profiles
from antcde.core.context import current
from antcde.core.errors import ConfigError, UsageError
from antcde.core.meta import antcde_command
from antcde.core.output import emit


@antcde_command(mcp=False, long_running=True, examples=[
    "antcde mcp serve",
    "antcde mcp serve --profile alpha/default",
])
def mcp_serve():
    """
    Serve antcde's commands as MCP tools over stdio.

    Each tool call runs antcde in its own process with --json; --profile/--as
    sets the default profile, a tool's `profile` argument overrides it.
    Register: claude mcp add --scope user antcde -- antcde mcp serve (Claude Code),
    antcde mcp desktop-config --write (Claude Desktop)
    """
    from antcde.mcp.server import serve_stdio

    run = current()
    if run.json:
        raise UsageError("mcp serve speaks MCP on stdout; drop --json")
    if run.profile:
        profiles.parse_profile(run.profile)
    logging.getLogger("mcp").setLevel(logging.WARNING)  # no per-request INFO lines
    protocol_out = sys.stdout.buffer
    # Everything else (logs, rich output) must stay off the protocol stream.
    with contextlib.redirect_stdout(sys.stderr):
        anyio.run(serve_stdio, run.profile, protocol_out)


def desktop_config_path() -> Path:
    """claude_desktop_config.json of Claude Desktop on this OS."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Claude" / "claude_desktop_config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Claude" / "claude_desktop_config.json"


def own_command() -> str:
    """Absolute path of this antcde: the binary in a frozen build, else the console script on PATH."""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    found = shutil.which("antcde")
    if found:
        return os.path.abspath(found)
    raise ConfigError("antcde is not on PATH; pass the absolute path of the antcde binary with --command",
                      code="input_required", hint="antcde mcp desktop-config --command /absolute/path/to/antcde")


def merge_desktop_config(data: Dict[str, Any], name: str, entry: Dict[str, Any]) -> bool:
    """Put `entry` under mcpServers.<name>, leaving everything else alone; True if that changed data."""
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ConfigError("mcpServers in the Claude Desktop config is not an object", code="bad_config")
    if servers.get(name) == entry:
        return False
    servers[name] = entry
    return True


@antcde_command(mcp=False, examples=[
    "antcde mcp desktop-config",
    "antcde mcp desktop-config --write",
    "antcde mcp desktop-config --name antcde-demo --serve-profile production/demo --write",
])
def desktop_config(
    write: bool = typer.Option(False, "--write", help="Write the file. Without it this shows the result only."),
    name: str = typer.Option("antcde", "--name", help="Server name in Claude Desktop"),
    command: Optional[str] = typer.Option(None, "--command", help="Absolute path of antcde (default: this antcde)"),
    serve_profile: Optional[str] = typer.Option(None, "--serve-profile", help="Fixed profile env/label for this server (adds --profile to its args)"),
    config: Optional[Path] = typer.Option(None, "--config", help="Config file (default: Claude Desktop's on this OS)"),
):
    """
    Add antcde to Claude Desktop's MCP servers (claude_desktop_config.json).

    Merges one entry under mcpServers and keeps everything else; the old file
    is kept as .bak. Restart Claude Desktop afterwards.
    """
    path = config or desktop_config_path()
    exe = command or own_command()
    if not os.path.isabs(exe):
        raise UsageError("--command must be an absolute path (Claude Desktop does not use the shell PATH)")
    args = ["mcp", "serve"]
    if serve_profile:
        profiles.parse_profile(serve_profile)
        args += ["--profile", serve_profile]
    entry = {"command": exe, "args": args}

    data: Dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except ValueError as e:
            raise ConfigError(f"{path} is not valid JSON ({e}); not touching it", code="bad_config",
                              hint="fix or move the file, then run this again")
        if not isinstance(data, dict):
            raise ConfigError(f"{path} does not hold a JSON object; not touching it", code="bad_config")
    changed = merge_desktop_config(data, name, entry)

    backup = None
    if write and changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            backup = path.with_name(path.name + ".bak")
            shutil.copy2(path, backup)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    result = {"path": str(path), "name": name, "entry": entry, "changed": changed,
              "written": bool(write and changed), "backup": str(backup) if backup else None}

    def human():
        state = ("written" if result["written"] else "already up to date" if not changed
                 else "not written (add --write)")
        typer.echo(json.dumps({"mcpServers": {name: entry}}, indent=2))
        typer.echo(f"{path}: {state}" + (f"; previous version in {backup}" if backup else ""))
        if result["written"]:
            typer.echo("Restart Claude Desktop to load it.")

    emit(result, human=human)
