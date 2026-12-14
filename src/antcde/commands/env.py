"""
Show and switch the active ANT environment.

The active environment and label are resolved in auth.profiles (profile >
--env > ANTCDE_PROFILE > ANTCDE_ENV > stored); these commands only present and
change the stored value. Tokens stay under `antcde auth token`.
"""

from typing import Optional

import typer
from rich import box
from rich.table import Table

from antcde.auth import profiles
from antcde.auth.environments import ENVIRONMENTS
from antcde.core.context import current
from antcde.core.errors import AntcdeError
from antcde.core.meta import antcde_command
from antcde.core.output import emit, json_mode
from antcde.logging_config import get_logger, get_console

logger = get_logger(__name__)
console = get_console()

SOURCE_LABELS = {
    "--profile": "from --profile/--as",
    "--env": "from --env",
    "ANTCDE_PROFILE": "from ANTCDE_PROFILE",
    "ANTCDE_ENV": "from ANTCDE_ENV",
    "dev-settings": "from dev-settings.json",
    "stored": "stored",
    "default": "default",
    "argument": "argument",
}


def _token_mark(present: Optional[bool]) -> str:
    if present is None:
        return "[yellow]?[/yellow]"
    return "[green]✓[/green]" if present else "[red]✗[/red]"


def env_default(ctx: typer.Context):
    """Show and switch the active ANT environment."""
    if ctx.invoked_subcommand is None:
        env_show()


@antcde_command(examples=[
    "antcde env show --json",
])
def env_show():
    """Show the active environment and profile, where they come from, and the API URL."""
    profile = profiles.resolve(current())
    token = True if profile.from_env_token else profiles.has_token(profile.env, profile.label)
    result = {
        "env": profile.env,
        "envSource": profile.env_source,
        "profile": profile.name,
        "label": profile.label,
        "labelSource": profile.label_source,
        "apiUrl": profile.base_url,
        "token": token,
        "writes": profile.writes,
    }

    def human():
        console.print(
            f"[bold]{profile.env}[/bold]  [dim]({SOURCE_LABELS.get(profile.env_source, profile.env_source)})[/dim]  "
            f"{profile.base_url}  token {_token_mark(token)}"
        )
        if profile.label != profiles.DEFAULT_LABEL:
            console.print(f"  profile [cyan]{profile.name}[/cyan]  "
                          f"[dim]({SOURCE_LABELS.get(profile.label_source, profile.label_source)})[/dim]")

    emit(result, human=human)


@antcde_command(examples=[
    "antcde env ls --json",
])
def env_ls():
    """List all environments with the active one marked and token status per environment."""
    problem = None
    try:
        active, source = profiles.resolve_env(current())
    except AntcdeError as e:
        # Listing is still useful; report the problem next to it.
        active, source, problem = None, None, e.message

    rows = [{"env": name, "active": name == active, "apiUrl": config["base_url"],
             "token": profiles.has_token(name)} for name, config in ENVIRONMENTS.items()]

    def human():
        table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
        table.add_column("", width=1)
        table.add_column("Env", style="cyan")
        table.add_column("API URL")
        table.add_column("Token", justify="center")
        for row in rows:
            table.add_row("*" if row["active"] else "", row["env"], row["apiUrl"], _token_mark(row["token"]))
        console.print(table)
        if source in ("--env", "ANTCDE_ENV", "ANTCDE_PROFILE", "--profile"):
            console.print(f"  [dim]Active: {active} ({SOURCE_LABELS[source]}, overrides the stored value)[/dim]")
        if problem:
            typer.echo(f"Error: {problem}", err=True)

    emit({"environments": rows, "active": active, "source": source, "problem": problem}, human=human)


def _check_token(env: str) -> Optional[str]:
    """Report whether env has a working default token. Informational: never fails the switch."""
    from antcde.commands.auth_cmd import fetch_user

    try:
        token = profiles.Profile(env=env, label=profiles.DEFAULT_LABEL).token()
    except AntcdeError:
        logger.warning(f"No API token found for {env}. Run 'antcde auth token add --env {env}' to set one.")
        return None
    logger.info(f"API token found for {env}")
    logger.info("Validating token...")
    try:
        user = fetch_user(env, token)
    except AntcdeError as e:
        logger.error(f"Token validation failed for {env}: {e.message}")
        if e.hint:
            logger.info(f"  {e.hint}")
        return None
    logger.info(f"✓ Token validation successful - user: {user.get('name')}")
    return user.get("name")


@antcde_command(mcp=False, examples=[
    "antcde env use alpha",
])
def env_use(env: str = typer.Argument(..., help="Environment to make active")):
    """Make an environment active (stored in the keyring) and validate its token."""
    profiles.check_env(env)
    profiles.set_active_env(env)
    logger.info(f"Switched to environment: {env}")
    logger.info(f"Base URL: {ENVIRONMENTS[env]['base_url']}")

    user = None if json_mode() else _check_token(env)

    active, source = profiles.resolve_env(current())
    if active != env:
        typer.echo(
            f"Note: {active} ({SOURCE_LABELS[source]}) overrides the stored environment, "
            f"so commands here still target {active}.",
            err=True,
        )
    emit({"env": env, "active": active, "user": user})


@antcde_command(mcp=False, alias_of="env use")
def token_switch_alias(env: str = typer.Argument(..., help="Environment to switch to")):
    """Deprecated: use 'antcde env use'."""
    typer.echo(f"→ 'antcde token switch' is replaced by 'antcde env use {env}'", err=True)
    env_use(env)
