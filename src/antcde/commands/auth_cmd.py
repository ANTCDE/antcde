"""
`antcde auth`: tokens and profiles.

There is deliberately no command that prints a token: no `show`, no
`export`. `token ls` shows who a token belongs to and when it expires.
"""

import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional

import typer
from rich import box
from rich.table import Table

from antcde.auth import jwt, profiles
from antcde.auth.profiles import DEFAULT_LABEL, Profile, ProfileInfo
from antcde.core.context import current
from antcde.core.errors import AuthError, AntcdeError, ConfigError, UsageError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import confirm, secret
from antcde.logging_config import get_console, get_logger

logger = get_logger(__name__)
console = get_console()


# --- Token checks against the API ---

def fetch_user(env: str, token: str, label: str = DEFAULT_LABEL) -> Dict[str, Optional[str]]:
    """`GET users` for token in env (never with a license header). Patched in tests."""
    from antcde.api import context as api_context
    from antcde.api.client import AntClient

    user = api_context.user(AntClient(Profile(env=env, label=label), token))
    return {"id": user.get("id"), "name": user.get("name"), "email": user.get("email")}


def _expiry_fields(token: Optional[str]) -> Dict[str, object]:
    expires = jwt.expiry(token) if token else None
    return {
        "expires": expires.isoformat() if expires else None,
        "expired": bool(expires and expires <= datetime.now(timezone.utc)),
    }


def _stored_token(env: str, label: str) -> Optional[str]:
    try:
        return Profile(env=env, label=label).token()
    except AntcdeError:
        return None


def _target(profile_arg: Optional[str], env: Optional[str] = None) -> Profile:
    """The profile named by a PROFILE argument ('env/label' or 'label'), else the resolved one."""
    run = current()
    if profile_arg:
        p_env, p_label = profiles.parse_profile(profile_arg, "PROFILE")
        if p_env is None:
            p_env = env or profiles.resolve_env(run)[0]
        return Profile(env=p_env, label=p_label)
    return profiles.resolve(run, env)


def _active_name() -> Optional[str]:
    try:
        return profiles.resolve(current()).name
    except AntcdeError:
        return None


# --- token add / ls / rm / validate ---

@antcde_command(mcp=False, examples=[
    "antcde auth token add --env alpha",
    "antcde auth token add --env production --as demo-planner --writes allow",
])
def token_add(
    env: Optional[str] = typer.Option(None, "--env", help="Environment the token belongs to. Defaults to the active one."),
    writes: Optional[str] = typer.Option(None, "--writes", help="Write policy for this profile: guard (needs --yes) or allow."),
    use_stdin: bool = typer.Option(False, "--stdin", help="Read the token from stdin (automatic without a TTY)."),
    no_validate: bool = typer.Option(False, "--no-validate", help="Store without checking the token against the API."),
):
    """
    Store an API token for a profile (env/label) in the keyring.

    The label comes from --as (default: "default"). Input is hidden; the
    token is validated with
    `GET users` before it is stored.
    """
    run = current()
    p_env, label = profiles.parse_profile(run.profile) if run.profile else (None, DEFAULT_LABEL)
    if env and p_env and env != p_env:
        raise UsageError(f"--env {env} conflicts with profile {run.profile}")
    env = profiles.check_env(env or p_env or profiles.resolve_env(run)[0])
    if writes is not None and writes not in profiles.WRITE_POLICIES:
        raise UsageError(f"--writes must be one of {', '.join(profiles.WRITE_POLICIES)}")
    name = profiles.profile_name(env, label)

    if use_stdin or not run.interactive:
        token = (sys.stdin.readline() if sys.stdin is not None else "").strip()
    else:
        token = secret(f"API token for {name}").strip()
    if not token:
        raise ConfigError("No token given", code="input_required",
                          hint=f"paste it at the prompt, or pipe it: ... | antcde auth token add --env {env} --stdin")

    user = None
    if not no_validate:
        user = fetch_user(env, token, label)
    profiles.store_token(env, label, token, writes=writes, user=(user or {}).get("name"))
    entry = profiles.load_index().get(name, {})
    result = {
        "profile": name,
        "user": (user or {}).get("name"),
        "email": (user or {}).get("email"),
        "writes": entry.get("writes", "guard"),
        "validated": not no_validate,
        **_expiry_fields(token),
    }

    def human():
        who = f" ({result['user']})" if result["user"] else ""
        logger.info(f"✓ Token for {name}{who} stored securely.")
        warning = profiles.plaintext_warning()
        if warning:
            console.print(f"[yellow]![/yellow] {warning}", style="dim")

    emit(result, human=human)


def _profile_rows(infos: List[ProfileInfo]) -> List[Dict[str, object]]:
    active = _active_name()
    rows = []
    for info in infos:
        token = _stored_token(info.env, info.label) if info.has_token else None
        rows.append({
            "profile": info.name,
            "env": info.env,
            "label": info.label,
            "active": info.name == active,
            "token": "stored" if info.has_token else ("unknown" if info.has_token is None else "missing"),
            "user": info.user,
            "writes": info.writes,
            **_expiry_fields(token),
        })
    return rows


def _render_profiles(rows: List[Dict[str, object]], with_tokens: bool) -> None:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    table.add_column("", width=1)
    table.add_column("Profile", style="cyan")
    if with_tokens:
        table.add_column("Token")
        table.add_column("User")
        table.add_column("Expires")
    table.add_column("Writes")
    for row in rows:
        cells = ["*" if row["active"] else "", row["profile"]]
        if with_tokens:
            expires = (row["expires"] or "—")[:10]
            if row["expired"]:
                expires = f"[red]{expires} expired[/red]"
            token = {"stored": "[green]✓[/green]", "missing": "[red]✗[/red]"}.get(row["token"], "[yellow]?[/yellow]")
            cells += [token, row["user"] or "—", expires]
        cells.append(row["writes"])
        table.add_row(*cells)
    console.print(table)


@antcde_command(examples=[
    "antcde auth token ls --json",
])
def token_ls():
    """List profiles with their user, expiry and write policy. Never shows a token."""
    rows = _profile_rows(profiles.list_profiles())
    warning = profiles.plaintext_warning()

    def human():
        if not rows:
            console.print("No tokens stored. Add one with [cyan]antcde auth token add --env <env>[/cyan].")
        else:
            _render_profiles(rows, with_tokens=True)
        console.print(f"  [dim]keyring: {profiles.keyring_backend()}[/dim]")
        if warning:
            console.print(f"  [yellow]![/yellow] {warning}")

    emit({"profiles": rows, "keyring": profiles.keyring_backend(), "warning": warning}, human=human)


@antcde_command(writes=True, mcp=False, destructive=True, examples=[
    "antcde auth token rm alpha/old-demo --yes",
])
def token_rm(profile: str = typer.Argument(..., help="Profile to remove: env/label, or a label in the active environment")):
    """Remove a profile's token from the keyring."""
    target = _target(profile)
    if not profiles.has_token(target.env, target.label) and target.name not in profiles.load_index():
        raise ConfigError(f"Profile {target.name} does not exist", code="not_found", hint="antcde auth token ls")
    if not confirm(f"Remove the token of {target.name}?"):
        logger.info("Cancelled.")
        return
    profiles.remove_token(target.env, target.label)
    emit({"profile": target.name, "removed": True}, human=lambda: logger.info(f"Removed {target.name}."))


@antcde_command(examples=[
    "antcde auth token validate --json",
    "antcde auth token validate production/demo-planner --json",
])
def token_validate(
    profile: Optional[str] = typer.Argument(None, help="Profile to validate (env/label or label). Defaults to the active one."),
    env: Optional[str] = typer.Option(None, "--env", help="Environment, for a bare label or the default profile."),
):
    """Check a profile's token against the API (`GET users`)."""
    target = _target(profile, env and profiles.check_env(env))
    token = target.token()
    user = fetch_user(target.env, token, target.label)
    result = {"profile": target.name, "valid": True, "user": user.get("name"), "email": user.get("email"),
              **_expiry_fields(token)}

    def human():
        logger.info(f"✓ Token for {target.name} is valid, user is {result['user']}")
        if result["expires"]:
            logger.info(f"  expires {result['expires'][:10]}")

    emit(result, human=human)


# --- profile ls / use / set ---

@antcde_command(examples=[
    "antcde auth profile ls --json",
])
def profile_ls():
    """List profiles; the active one is marked."""
    rows = _profile_rows(profiles.list_profiles())
    emit({"profiles": rows}, human=lambda: _render_profiles(rows, with_tokens=False))


def _existing(profile_arg: str) -> Profile:
    target = _target(profile_arg)
    if not profiles.has_token(target.env, target.label):
        raise AuthError(f"No token stored for profile {target.name}", code="auth_missing",
                        hint=f"antcde auth token add --env {target.env}"
                             + ("" if target.label == DEFAULT_LABEL else f" --as {target.label}"))
    return target


@antcde_command(writes=True, mcp=False, examples=[
    "antcde auth profile use production/demo-planner",
])
def profile_use(profile: str = typer.Argument(..., help="Profile to make active: env/label")):
    """Make a profile the active one (stored in the keyring)."""
    target = _existing(profile)
    if not confirm(f"Make {target.name} the active profile?"):
        logger.info("Cancelled.")
        return
    profiles.set_active(target.env, target.label)
    emit({"profile": target.name, "active": True}, human=lambda: logger.info(f"Active profile: {target.name}"))


@antcde_command(writes=True, mcp=False, examples=[
    "antcde auth profile set alpha/demo --writes allow",
    "antcde auth profile set alpha/demo --writes guard",
])
def profile_set(
    profile: str = typer.Argument(..., help="Profile to configure: env/label"),
    writes: str = typer.Option(..., "--writes", help="guard: writes need --yes · allow: writes without --yes"),
):
    """Configure a profile, e.g. allow writes without --yes for a demo account."""
    target = _existing(profile)
    if writes not in profiles.WRITE_POLICIES:
        raise UsageError(f"--writes must be one of {', '.join(profiles.WRITE_POLICIES)}")
    if not confirm(f"Set writes={writes} for {target.name}?"):
        logger.info("Cancelled.")
        return
    profiles.set_writes(target.env, target.label, writes)
    emit({"profile": target.name, "writes": writes},
         human=lambda: logger.info(f"{target.name}: writes={writes}"))


@antcde_command(examples=[
    "antcde auth keyring --json",
])
def keyring_check():
    """
    Check that the OS keyring can hold antcde's tokens, without reading any.

    Exits 4 (keyring_unavailable) with what to do when there is no usable
    backend, e.g. on Linux/WSL without a Secret Service.
    """
    status = profiles.keyring_status()
    if not status["usable"]:
        raise AuthError("No usable OS keyring for antcde's tokens", code="keyring_unavailable",
                        hint=status["hint"], details={"backend": status["backend"]})

    def human():
        state = "ok" if status["encrypted"] else "usable, but tokens are stored unencrypted"
        typer.echo(f"Keyring: {status['backend']} ({state})")
        if status["hint"]:
            typer.echo(f"Warning: {status['hint']}", err=True)

    emit(status, human=human)
