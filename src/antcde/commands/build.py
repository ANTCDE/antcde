"""
Build an ANT application locally with pnpm build.

Mirrors the fuzzy app-search UX of `serve` and `deploy` so the user can build
from anywhere (e.g. the platform root) without cd'ing into the app. Streams
build output live — no capture — so progress is visible as it happens.

Unlike `deploy`, this command does no preflight on dev-settings.json /
app-config.json: a plain build doesn't need those, that validation belongs to
the deploy flow.
"""

from pathlib import Path
from typing import Optional
import subprocess

import typer

from antcde.logging_config import get_logger, get_console
from antcde.core.errors import ConfigError
from antcde.core.meta import antcde_command
from antcde.core.output import subprocess_stdout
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

logger = get_logger(__name__)
console = get_console()


@antcde_command(long_running=True, examples=[
    "antcde app build",
    "antcde app build planner --install",
    "antcde app build --list",
])
def build(
    query: str = typer.Argument(None, help="App name or partial match (fuzzy search). Omit to use current directory."),
    install: bool = typer.Option(False, "--install", "-i", help="Run pnpm install before building"),
    list_all: bool = typer.Option(False, "--list", "-l", help="List all available apps"),
):
    """Build an ANT app with pnpm build. Searches across all app directories."""

    # List mode
    if list_all:
        try:
            root = find_platform_root()
        except NoPlatformRoot:
            raise no_root_error("build")
        apps = discover_apps(root)
        if not apps:
            raise no_apps_error(root)
        print_app_list(apps)
        raise typer.Exit()

    # Resolve the app directory
    if query:
        selected = resolve_app(query, command_name="build")
        if selected is None:
            raise ConfigError(f"No app selected for '{query}'", code="app_not_found", hint="antcde app build --list")
        app_path: Path = selected["path"]
        app_name = selected["name"]
        label = source_label(selected["source"])
        console.print(f"\n[bold green]Building [cyan]{app_name}[/cyan][/bold green]  [dim]({label})[/dim]")
    else:
        # Fall back to current directory, same UX as deploy.
        app_path = Path.cwd().resolve()
        if not (app_path / "package.json").is_file():
            raise ConfigError("No package.json found in the current directory", code="no_app_dir",
                              hint="run from an app directory (MCP: pass cwd), or pass an app name: "
                                   "antcde app build <app-name>", details={"cwd": str(app_path)})
        app_name = app_path.name
        console.print(f"\n[bold green]Building [cyan]{app_name}[/cyan][/bold green]  [dim](current directory)[/dim]")

    console.print(f"  [dim]Path: {app_path}[/dim]\n")

    # Install dependencies if requested or if node_modules is missing.
    needs_install = install or not (app_path / "node_modules").is_dir()
    if needs_install:
        install_dependencies(app_path)

    _run_build(app_path)


def _run_build(app_path: Path) -> None:
    """Run pnpm build, streaming output so the user sees progress live."""
    try:
        subprocess.run(pnpm("build"), cwd=app_path, check=True, stdout=subprocess_stdout())
    except KeyboardInterrupt:
        console.print("\n[dim]Build interrupted.[/dim]")
        raise typer.Exit(code=130)
    except subprocess.CalledProcessError as e:
        raise pnpm_failed("pnpm build", e.returncode, code="build_failed")
    except FileNotFoundError:
        raise pnpm_missing()
