"""
Shared utilities for discovering and selecting ANT apps across the platform.

Used by serve, deploy, and other commands that need to find apps by name.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import typer

from antcde.logging_config import get_console
from antcde.core import envvars
from antcde.core.context import current
from antcde.core.errors import AntcdeError, ChoiceRequired, ConfigError
from antcde.core.output import subprocess_stdout

console = get_console()

# Multi-app search roots, relative to a monorepo root. These are a convenience
# for working inside a checkout that holds many apps side by side; they are not
# required. Set ANTCDE_APP_DIRS (os.pathsep-separated) to search your own layout;
# a directory holding one of those folders then also counts as a checkout root.
DEFAULT_APP_DIRS = [
    "ant-os/packages/ant-apps",
    "packages/ant-apps",
    "apps",
    "packages",
]

# Where an AI (MCP: `cwd`) or a person should run an app command from.
PLACE_HINT = ("run from an app directory (MCP: pass cwd), or from a checkout with several apps; "
              "ANTCDE_APPS_ROOT points at such a checkout")


class NoPlatformRoot(ConfigError):
    """Neither the current directory nor ANTCDE_APPS_ROOT is a multi-app checkout."""

    code = "no_app_dir"


# Marker directories that identify a multi-app checkout root (plus ANTCDE_APP_DIRS when set).
ROOT_MARKERS = ["ant-os", "packages/ant-apps"]


def configured_app_dirs() -> List[str]:
    """The folders from ANTCDE_APP_DIRS (os.pathsep-separated), or [] when it is not set."""
    return [d.strip() for d in envvars.get("ANTCDE_APP_DIRS").split(os.pathsep) if d.strip()]


def app_dirs() -> List[str]:
    """Search directories, overridable via ANTCDE_APP_DIRS."""
    return configured_app_dirs() or DEFAULT_APP_DIRS


def root_markers() -> List[str]:
    return [*configured_app_dirs(), *ROOT_MARKERS]


def find_platform_root() -> Path:
    """
    Find the root of a multi-app checkout.

    Honours ANTCDE_APPS_ROOT. Otherwise walks up from cwd looking for a directory
    that contains one of the ANTCDE_APP_DIRS folders or ROOT_MARKERS. Raises NoPlatformRoot if there is none —
    which is the normal case for a standalone app, where single-app mode
    (running from the app directory) is used instead.
    """
    env_root = envvars.get("ANTCDE_APPS_ROOT")
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if candidate.is_dir():
            return candidate
        raise ConfigError(f"ANTCDE_APPS_ROOT is set to '{env_root}', which is not a directory",
                          code="bad_apps_root", hint="unset ANTCDE_APPS_ROOT or point it at a checkout with several apps")

    current = Path.cwd().resolve()
    markers = root_markers()
    for directory in [current, *current.parents]:
        if any((directory / marker).is_dir() for marker in markers):
            return directory
    raise NoPlatformRoot(f"No multi-app checkout found from {current}", hint=PLACE_HINT)


def no_root_error(command_name: str) -> NoPlatformRoot:
    """The error for an app command that needs an app directory or a checkout."""
    return NoPlatformRoot(f"antcde app {command_name}: not in an app directory or a multi-app checkout",
                          hint=PLACE_HINT, details={"cwd": str(Path.cwd())})


def no_apps_error(root: Path) -> ConfigError:
    return ConfigError(f"No apps found under {root}", code="no_apps",
                       hint="set ANTCDE_APP_DIRS to the app folders of this checkout",
                       details={"searched": app_dirs()})


def no_match_error(query: str, command_name: str) -> ConfigError:
    return ConfigError(f"No apps matching '{query}'", code="app_not_found",
                       hint=f"list the apps with: antcde app {command_name} --list")


def discover_apps(root: Path) -> List[Dict]:
    """Scan search directories for apps (directories containing package.json)."""
    apps = []
    seen = set()
    for rel_dir in app_dirs():
        base = (root / rel_dir).resolve()
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir()):
            if not entry.is_dir():
                continue
            resolved = entry.resolve()
            if resolved in seen:
                continue
            if (entry / "package.json").is_file():
                seen.add(resolved)
                apps.append({
                    "name": entry.name,
                    "path": entry,
                    "source": rel_dir.rstrip("/").split("/")[-1],
                })
    return apps


def match_apps(apps: List[Dict], query: str) -> List[Dict]:
    """Match apps by query. Exact match first, then substring, then fuzzy."""
    query_lower = query.lower()

    exact = [a for a in apps if a["name"].lower() == query_lower]
    if exact:
        return exact

    substring = [a for a in apps if query_lower in a["name"].lower()]
    if substring:
        return substring

    def fuzzy_match(name: str, q: str) -> bool:
        it = iter(name.lower())
        return all(c in it for c in q.lower())

    return [a for a in apps if fuzzy_match(a["name"], query_lower)]


def source_label(source: str) -> str:
    """Human-readable label for the app source directory (its folder name)."""
    return source


def print_app_list(apps: List[Dict]) -> None:
    """Print a numbered list of apps."""
    console.print(f"\n[bold]Available apps ({len(apps)}):[/bold]\n")
    for i, app_info in enumerate(apps, 1):
        label = source_label(app_info["source"])
        console.print(f"  [cyan]{i:3}[/cyan]  {app_info['name']}  [dim]({label})[/dim]")
    console.print()


def _require_choice(apps: List[Dict], message: str) -> None:
    """Non-interactive runs cannot pick from a list: fail with the candidates."""
    if current().interactive:
        return
    raise ChoiceRequired(
        message,
        code="ambiguous_app",
        hint="pass a more specific app name",
        details={"candidates": [{"name": a["name"], "path": str(a["path"])} for a in apps]},
    )


def select_from_matches(matches: List[Dict], query: str) -> Optional[Dict]:
    """If one match, use it. If multiple, show numbered list and ask."""
    if len(matches) == 1:
        return matches[0]
    _require_choice(matches, f"Multiple apps match '{query}'")

    console.print(f"\n[bold]Multiple apps matching '{query}':[/bold]\n")
    for i, app_info in enumerate(matches, 1):
        label = source_label(app_info["source"])
        console.print(f"  [cyan]{i}[/cyan]  {app_info['name']}  [dim]({label})[/dim]")
    console.print()

    choice = typer.prompt("Select app number")
    try:
        idx = int(choice)
        if not 1 <= idx <= len(matches):
            console.print("[red]Invalid choice.[/red]")
            return None
        return matches[idx - 1]
    except ValueError:
        console.print("[red]Please enter a number.[/red]")
        return None


def resolve_app(query: Optional[str], command_name: str = "serve") -> Optional[dict]:
    """
    Resolve an app from a query string using fuzzy search.

    If query is None, shows the full list and prompts for selection.
    Returns the selected app dict or None.
    """
    try:
        root = find_platform_root()
    except NoPlatformRoot:
        raise no_root_error(command_name)

    apps = discover_apps(root)
    if not apps:
        raise no_apps_error(root)

    if not query:
        _require_choice(apps, "No app given")
        print_app_list(apps)
        choice = typer.prompt("Select app number")
        try:
            idx = int(choice)
            if not 1 <= idx <= len(apps):
                console.print("[red]Invalid choice.[/red]")
                return None
            return apps[idx - 1]
        except ValueError:
            matches = match_apps(apps, choice)
            if not matches:
                console.print(f"[red]No apps matching '{choice}'.[/red]")
                return None
            return select_from_matches(matches, choice)

    matches = match_apps(apps, query)
    if not matches:
        raise no_match_error(query, command_name)
    return select_from_matches(matches, query)



def select_apps(query: Optional[str], command_name: str, marker: str) -> List[Dict]:
    """
    Apps to operate on, without prompting (for overview commands like status/link).

    Multi-app checkout: every discovered app, filtered by query — all matches,
    no selection prompt. Otherwise the app in the current directory, which must
    contain `marker` (e.g. "dev/dev-settings.json"). Callers apply their own
    filtering on top.
    """
    try:
        root = find_platform_root()
    except NoPlatformRoot:
        root = None

    if root is not None:
        apps = discover_apps(root)
    else:
        cwd = Path.cwd().resolve()
        if not (cwd / marker).is_file():
            raise no_root_error(command_name)
        apps = [{"name": cwd.name, "path": cwd, "source": "cwd"}]
    return match_apps(apps, query) if query else apps

# --- Workspace & dependency helpers ---

def find_workspace_root(app_path: Path) -> Path:
    """Find the pnpm workspace root by walking up to find pnpm-workspace.yaml."""
    for directory in [app_path, *app_path.parents]:
        if (directory / "pnpm-workspace.yaml").is_file():
            return directory
    return app_path


def ensure_in_workspace(app_path: Path, workspace_root: Path) -> None:
    """Check if the app is listed in pnpm-workspace.yaml, add it if missing."""
    workspace_file = workspace_root / "pnpm-workspace.yaml"
    if not workspace_file.is_file():
        return

    try:
        rel_path = app_path.relative_to(workspace_root)
    except ValueError:
        return

    rel_str = str(rel_path).replace("\\", "/")
    content = workspace_file.read_text(encoding="utf-8")

    for line in content.splitlines():
        stripped = line.strip().lstrip("- ").strip()
        if stripped == rel_str:
            return

    console.print(f"[yellow]Adding [cyan]{rel_str}[/cyan] to pnpm-workspace.yaml...[/yellow]")
    entry = f"  - {rel_str}\n"
    content = content.rstrip("\n") + "\n" + entry
    workspace_file.write_text(content, encoding="utf-8")
    console.print("[green]Added to workspace.[/green]")


def pnpm(*args: str) -> List[str]:
    """
    The pnpm command line. shutil.which also finds pnpm.cmd on Windows, which
    CreateProcess does not; when pnpm is not found the plain name stays, and
    the FileNotFoundError of the run becomes pnpm_missing().
    """
    return [shutil.which("pnpm") or "pnpm", *args]


def pnpm_missing() -> ConfigError:
    return ConfigError("pnpm not found", code="missing_tool",
                       hint="install Node.js and pnpm (https://pnpm.io/installation) and make sure pnpm is on PATH")


def pnpm_failed(what: str, returncode: int, *, code: str) -> AntcdeError:
    """A failed pnpm step; its output went to stderr, which MCP does not pass on."""
    return AntcdeError(f"{what} failed (exit code {returncode})", code=code,
                     hint="run the same command in the app directory to see the full output",
                     details={"exitCode": returncode})


def install_dependencies(app_path: Path) -> None:
    """Ensure app is in workspace, then run pnpm install from workspace root."""
    workspace_root = find_workspace_root(app_path)
    ensure_in_workspace(app_path, workspace_root)

    console.print("[yellow]Installing dependencies from workspace root...[/yellow]")
    console.print(f"  [dim]Running pnpm install in {workspace_root}[/dim]")
    try:
        subprocess.run(pnpm("install"), cwd=workspace_root, check=True, stdout=subprocess_stdout())
    except subprocess.CalledProcessError as e:
        raise pnpm_failed("pnpm install", e.returncode, code="install_failed")
    except FileNotFoundError:
        raise pnpm_missing()
    console.print("[green]Dependencies installed.[/green]\n")
