"""
Sync tables and columns in ANT to match app-config.json.

Creates missing tables and columns and deletes columns that are not in the
config. (Phase 2 replaces this with `schema apply`, which never deletes.)
Project-level for apps with a project, license-level otherwise.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer

from antcde.api import tables as api_tables
from antcde.api.client import connect
from antcde.commands.auth import get_current_environment, get_dev_settings
from antcde.core.context import current
from antcde.core.errors import AntcdeError, EXIT_ERROR, ApiError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import confirm
from antcde.exceptions import ConfigError, FileNotFoundError, ValidationError
from antcde.logging_config import get_console, get_logger

logger = get_logger(__name__)
console = get_console()

# Type aliases accepted in app-config.json
TYPE_ALIASES = {
    "string": "text",
    "int": "integer",
    "bool": "boolean",
}


def load_app_context(dev_settings_path: Path = Path("./dev/dev-settings.json")) -> Dict[str, Any]:
    """License, project and level from dev-settings.json for the active environment."""
    if not dev_settings_path.exists():
        raise FileNotFoundError(
            f"Dev settings file not found: {dev_settings_path}. Run 'antcde init' first.",
            str(dev_settings_path),
        )
    try:
        dev_settings = json.loads(dev_settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"Invalid JSON in dev settings file: {e}", str(dev_settings_path))

    env = get_current_environment()
    settings = get_dev_settings(dev_settings, env)
    license_id = settings["license"]
    if not license_id:
        raise ConfigError(f"No license configured in dev settings for {env}", str(dev_settings_path),
                          hint="antcde app connect --license ID --project ID")
    project_id = settings["project"] or None
    license_level = not settings["project_required"] or not project_id
    return {
        "env": env,
        "license": license_id,
        "project": None if license_level else project_id,
        "level": "license" if license_level else "project",
    }


def load_config_tables(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}", str(path))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValidationError(f"Invalid JSON in config file: {e}")
    tables = data.get("tables", []) if isinstance(data, dict) else []
    return [t for t in tables if isinstance(t, dict) and t.get("name")]


def plan_sync(client, ctx: Dict[str, Any], config_tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Per table: create it?, which columns to add, which to delete (with their ids)."""
    existing = {t["name"]: t for t in api_tables.tables(client, ctx["license"], ctx["project"])}
    logger.info(f"Found {len(existing)} tables in {ctx['level']}")
    changes = []
    for config_table in config_tables:
        name = config_table["name"]
        desired = [c for c in config_table.get("columns", []) if isinstance(c, dict) and c.get("name")]
        table = existing.get(name)
        current_cols = api_tables.columns(client, table["id"], ctx["license"]) if table else []
        current_names = {c["name"]: c for c in current_cols}
        desired_names = {c["name"] for c in desired}
        change = {
            "name": name,
            "table_id": table["id"] if table else None,
            "create_table": table is None,
            "add_columns": [
                {**c, "type": TYPE_ALIASES.get(str(c.get("type", "")).lower(), str(c.get("type", "")).lower()),
                 "required": bool(c.get("required", False))}
                for c in desired if c["name"] not in current_names
            ],
            "delete_columns": [{"name": n, "id": col.get("id")} for n, col in current_names.items()
                               if n not in desired_names],
        }
        if change["create_table"] or change["add_columns"] or change["delete_columns"]:
            changes.append(change)
    return changes


def _print_plan(changes: List[Dict[str, Any]], dry_run: bool) -> None:
    title = "DRY RUN - The following changes would be made:" if dry_run else "The following changes will be made:"
    console.print(f"\n[bold {'blue' if dry_run else 'yellow'}]{title}[/]")
    for change in changes:
        console.print(f"\n[bold]Table: {change['name']}[/bold]")
        if change["create_table"]:
            console.print("  [green]+ Create table[/green]")
        if change["add_columns"]:
            console.print("  [green]+ Add columns:[/green]")
            for col in change["add_columns"]:
                req = " (required)" if col["required"] else ""
                console.print(f"    - {col['name']} ({col['type']}){req}")
        if change["delete_columns"]:
            console.print("  [red]- Delete columns:[/red]")
            for col in change["delete_columns"]:
                console.print(f"    - {col['name']}")


def apply_sync(client, ctx: Dict[str, Any], changes: List[Dict[str, Any]]) -> List[str]:
    """Execute the plan; returns failure messages. Refusals and auth errors propagate."""
    failures = []

    def attempt(what: str, action):
        try:
            return action()
        except AntcdeError as e:
            if e.exit_code != EXIT_ERROR:
                raise
            logger.error(f"Failed to {what}: {e.message}")
            failures.append(f"{what}: {e.message}")
            return None

    for change in changes:
        name = change["name"]
        table_id = change["table_id"]
        if change["create_table"]:
            created = attempt(f"create table {name}",
                              lambda: api_tables.create_table(client, name, ctx["license"], ctx["project"]))
            if created is None:
                continue
            table_id = created.get("id") or f"<new table {name}>"
            logger.info(f"Created table '{name}'")
        for col in change["add_columns"]:
            if col["type"] not in api_tables.COLUMN_TYPES:
                logger.warning(f"Unknown column type '{col['type']}' for column '{col['name']}', skipping")
                failures.append(f"add column {name}.{col['name']}: unknown type '{col['type']}'")
                continue
            if attempt(f"add column {name}.{col['name']}",
                       lambda: api_tables.create_column(client, table_id, col, ctx["license"])) is not None:
                logger.info(f"Added column '{col['name']}' ({col['type']}) to '{name}'")
        for col in change["delete_columns"]:
            if attempt(f"delete column {name}.{col['name']}",
                       lambda: api_tables.delete_column(client, col["id"], ctx["license"]) or True):
                logger.info(f"Deleted column '{col['name']}' from '{name}'")
    return failures


@antcde_command(writes=True, destructive=True, examples=[
    "antcde table sync --dry-run --json",
    "antcde table sync --yes --json",
])
def app_tables(
    file: str = typer.Option(
        "app-config.json", "--file", "-f", help="Path to app config JSON"
    ),
):
    """
    Sync app tables and columns to match the given app-config.json file.
    """
    path = Path(file)
    dry_run = current().dry_run
    logger.info(f"Starting table synchronization from {path}")

    ctx = load_app_context()
    config_tables = load_config_tables(path)
    client = connect()
    changes = plan_sync(client, ctx, config_tables)

    result = {"env": ctx["env"], "level": ctx["level"], "license": ctx["license"], "project": ctx["project"],
              "changes": changes, "dryRun": dry_run}
    if not changes:
        emit({**result, "applied": False},
             human=lambda: logger.info("No changes needed - all tables and columns are already in sync"))
        return

    _print_plan(changes, dry_run)
    if not dry_run and not confirm("\nDo you want to proceed with these changes?", default=False):
        logger.info("Operation cancelled by user")
        return

    failures = apply_sync(client, ctx, changes)
    if dry_run:
        emit({**result, "applied": False, "planned": client.planned},
             human=lambda: logger.info("Dry run completed - no changes were made"))
        return
    if failures:
        raise ApiError(f"{len(failures)} table change(s) failed", code="partial_failure",
                       details={"failures": failures})
    emit({**result, "applied": True}, human=lambda: logger.info("Table and column synchronization completed"))
