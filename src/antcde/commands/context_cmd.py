"""
Context for humans and AI: who am I, which licenses and projects can I use.

`auth whoami` is client-side (E1: no backend changes): GET users without a
license header, GET licenses for admin flag and roles, the token's expiry
and id from its JWT payload, and best effort GET tokens for its name and
last use.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer
from rich import box
from rich.table import Table

from antcde.api import context as api_context
from antcde.api.client import AntClient, connect, items
from antcde.auth import jwt, profiles
from antcde.commands.auth import get_dev_settings
from antcde.core.errors import AntcdeError, ConfigError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.logging_config import get_console, get_logger

logger = get_logger(__name__)
console = get_console()


def _roles(entry: Dict[str, Any]) -> List[str]:
    roles = entry.get("user_roles") or []
    return [r.get("name") or r.get("id") for r in roles if isinstance(r, dict)] if isinstance(roles, list) else []


def license_rows(client: AntClient) -> List[Dict[str, Any]]:
    return [{"id": lic.get("id"), "name": lic.get("name"), "admin": bool(lic.get("user_is_admin")),
             "roles": _roles(lic)} for lic in api_context.licenses(client)]


def _token_info(client: AntClient) -> Dict[str, Any]:
    token = client.profile.token()
    expires = jwt.expiry(token)
    info: Dict[str, Any] = {
        "id": jwt.token_id(token),
        "expires": expires.isoformat() if expires else None,
        "expired": bool(expires and expires <= datetime.now(timezone.utc)),
        "name": None,
        "lastUsedAt": None,
        "scopes": None,
    }
    if info["id"]:
        try:
            match = next((t for t in items(client.get("tokens")) if isinstance(t, dict) and t.get("id") == info["id"]),
                         None)
        except AntcdeError as e:
            logger.debug(f"GET tokens failed: {e.message}")
            match = None
        if match:
            info.update(name=match.get("name"), lastUsedAt=match.get("last_used_at"), scopes=match.get("scopes"))
            info["expires"] = info["expires"] or match.get("expires_at")
    return info


@antcde_command(examples=[
    "antcde auth whoami --json",
    "antcde auth whoami --profile alpha/default --json",
])
def whoami():
    """Show the active profile's user, licenses (admin, roles) and token expiry."""
    client = connect()
    profile = client.profile
    user = api_context.user(client)
    result = {
        "profile": profile.name,
        "env": profile.env,
        "apiUrl": profile.base_url,
        "writes": "guard" if profile.from_env_token else profile.writes,
        "user": {"id": user.get("id"), "name": user.get("name"), "email": user.get("email")},
        "licenses": license_rows(client),
        "token": _token_info(client),
        "keyring": profile.label_source if profile.from_env_token else profiles.keyring_backend(),
        "warning": None if profile.from_env_token else profiles.plaintext_warning(),
    }

    def human():
        token = result["token"]
        console.print(f"[bold]{result['user']['name']}[/bold] <{result['user']['email']}>  "
                      f"[dim]{profile.name} · {profile.base_url}[/dim]")
        expires = (token["expires"] or "unknown")[:10]
        name = f" ({token['name']})" if token["name"] else ""
        console.print(f"  token{name}: expires {'[red]' + expires + ' (expired)[/red]' if token['expired'] else expires}"
                      f"  · writes: {result['writes']}")
        for lic in result["licenses"]:
            role = "admin" if lic["admin"] else ", ".join(lic["roles"]) or "member"
            console.print(f"  - {lic['name']}  [dim]{lic['id']} · {role}[/dim]")
        if result["warning"]:
            console.print(f"  [yellow]![/yellow] {result['warning']}")

    emit(result, human=human)


@antcde_command(examples=[
    "antcde license ls --json",
])
def license_ls():
    """List the licenses of the active profile, with admin flag and roles."""
    rows = license_rows(connect())

    def human():
        table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
        table.add_column("License", style="cyan")
        table.add_column("Id")
        table.add_column("Role")
        for row in rows:
            table.add_row(row["name"] or "—", row["id"], "admin" if row["admin"] else ", ".join(row["roles"]) or "member")
        console.print(table)

    emit({"licenses": rows}, human=human)


def _project_row(project: Dict[str, Any], license_id: str) -> Dict[str, Any]:
    return {
        "id": project.get("id"),
        "name": project.get("name"),
        "number": project.get("number"),
        "license": license_id,
        "archived": bool(project.get("is_archive") or project.get("archived_at")),
        "admin": bool(project.get("user_is_admin")),
    }


def _dev_license(env: str) -> str:
    path = Path("dev") / "dev-settings.json"
    try:
        settings = get_dev_settings(json.loads(path.read_text(encoding="utf-8")), env)
    except (OSError, ValueError):
        raise ConfigError("--dev-context needs a valid dev/dev-settings.json in the current directory",
                          code="file_not_found")
    if not settings.get("license"):
        raise ConfigError(f"dev-settings.json has no license for {env}")
    return settings["license"]


@antcde_command(examples=[
    'antcde project ls --name "App tests" --json',
    "antcde project ls --license <license-id> --json",
    "antcde project ls --dev-context --json",
])
def project_ls(
    license_id: Optional[str] = typer.Option(None, "--license", help="Only this license (default: all your licenses)"),
    dev_context: bool = typer.Option(False, "--dev-context", help="Only the license in dev/dev-settings.json"),
    name: Optional[str] = typer.Option(None, "--name", help="Only projects whose name contains this text"),
    archived: bool = typer.Option(False, "--archived", help="Include archived projects"),
):
    """List projects, per license."""
    client = connect()
    if dev_context:
        license_id = license_id or _dev_license(client.profile.env)
    license_ids = [license_id] if license_id else [lic["id"] for lic in api_context.licenses(client)]
    rows = []
    for lid in license_ids:
        rows += [_project_row(p, lid) for p in api_context.projects(client, lid)]
    if name:
        rows = [r for r in rows if name.lower() in (r["name"] or "").lower()]
    if not archived:
        rows = [r for r in rows if not r["archived"]]

    def human():
        table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
        table.add_column("Project", style="cyan")
        table.add_column("Id")
        table.add_column("License")
        for row in rows:
            label = row["name"] or "—"
            table.add_row(f"{label} [dim](archived)[/dim]" if row["archived"] else label, row["id"], row["license"][:8])
        console.print(table)

    emit({"projects": rows}, human=human)


@antcde_command(examples=[
    "antcde project show <project-id> --json",
])
def project_show(project_id: str = typer.Argument(..., help="Project id")):
    """Show one project."""
    project = api_context.project(connect(), project_id)
    keep = ("id", "number", "name", "description", "is_archive", "archived_at", "created_at", "license",
            "user_is_admin", "user_roles", "labels", "limits")
    result = {k: project.get(k) for k in keep if k in project}
    emit(result, human=lambda: console.print_json(data=result))
