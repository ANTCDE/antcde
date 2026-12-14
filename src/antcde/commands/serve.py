"""
Serve an ANT application locally using Vite dev server.

Scans known app directories, matches by name (fuzzy), and runs pnpm dev.
"""

import subprocess
from typing import Optional

import typer

from antcde.logging_config import get_logger, get_console
from antcde.core.meta import antcde_command
from antcde.commands.app_finder import (
    resolve_app,
    discover_apps,
    find_platform_root,
    print_app_list,
    no_apps_error,
    no_root_error,
    source_label,
    install_dependencies,
    NoPlatformRoot,
    pnpm_failed,
    pnpm,
    pnpm_missing,
)
from antcde.core.errors import ConfigError

logger = get_logger(__name__)
console = get_console()


@antcde_command(mcp=False, long_running=True, examples=[
    "antcde app serve",
    "antcde app serve planner --port 5174",
])
def serve(
    query: str = typer.Argument(None, help="App name or partial match (fuzzy search)"),
    port: Optional[int] = typer.Option(None, "--port", "-p", help="Override the dev server port"),
    install: bool = typer.Option(False, "--install", "-i", help="Run pnpm install before starting (useful after adding dependencies)"),
    list_all: bool = typer.Option(False, "--list", "-l", help="List all available apps"),
):
    """Serve an ANT app locally. Searches across all app directories."""

    # List mode
    if list_all:
        try:
            root = find_platform_root()
        except NoPlatformRoot:
            raise no_root_error("serve")
        apps = discover_apps(root)
        if not apps:
            raise no_apps_error(root)
        print_app_list(apps)
        raise typer.Exit()

    selected = resolve_app(query, command_name="serve")
    if selected is None:
        raise ConfigError("No app selected", code="app_not_found", hint="antcde app serve --list")

    _run_dev_server(selected, port, install)


def _run_dev_server(app_info: dict, port: Optional[int], install: bool = False) -> None:
    """Start the Vite dev server for the selected app."""
    app_path = app_info["path"]
    label = source_label(app_info["source"])

    console.print(f"\n[bold green]Starting dev server for [cyan]{app_info['name']}[/cyan][/bold green]")
    console.print(f"  [dim]Source: {label}[/dim]")
    console.print(f"  [dim]Path:   {app_path}[/dim]")
    if port:
        console.print(f"  [dim]Port:   {port}[/dim]")
    console.print()

    needs_install = install or not (app_path / "node_modules").is_dir()
    if needs_install:
        install_dependencies(app_path)

    cmd = pnpm("dev")
    if port:
        cmd.extend(["--", "--port", str(port)])

    try:
        subprocess.run(cmd, cwd=app_path, check=True)
    except KeyboardInterrupt:
        console.print("\n[dim]Dev server stopped.[/dim]")
    except subprocess.CalledProcessError as e:
        raise pnpm_failed("pnpm dev", e.returncode, code="serve_failed")
    except FileNotFoundError:
        raise pnpm_missing()
