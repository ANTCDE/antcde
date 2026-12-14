"""
Pull table definitions from ANT into app-config.json.

Adds the selected tables (with their columns) to the "tables" array; tables
already in the file are left as they are.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer

from antcde.api import tables as api_tables
from antcde.api.client import connect
from antcde.commands.syncapptables import load_app_context
from antcde.core.context import current
from antcde.core.errors import ChoiceRequired, ConfigError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import confirm
from antcde.exceptions import ValidationError
from antcde.logging_config import get_console, get_logger

logger = get_logger(__name__)
console = get_console()


def column_config(col: Dict[str, Any]) -> Dict[str, Any]:
    """An ANT column as an app-config.json column."""
    out = {"name": col.get("name"), "type": col.get("type"), "required": bool(col.get("required", False))}
    for key in ("hint", "field_name"):
        if col.get(key):
            out[key] = col[key]
    if col.get("order") is not None:
        out["order"] = col["order"]
    return out


def _select(ant_tables: List[Dict[str, Any]], names: List[str], all_tables: bool) -> List[Dict[str, Any]]:
    if names:
        by_name = {t["name"]: t for t in ant_tables}
        missing = [n for n in names if n not in by_name]
        if missing:
            raise ConfigError(f"Table(s) not found: {', '.join(missing)}", code="not_found",
                              details={"choices": sorted(by_name)})
        return [by_name[n] for n in names]
    if all_tables:
        return ant_tables
    if not current().interactive:
        raise ChoiceRequired(
            "Select the tables to pull",
            hint="pass --table NAME (repeatable), or --yes for all tables",
            details={"flag": "--table", "choices": [{"value": t["name"], "label": t["name"]} for t in ant_tables]},
        )
    console.print("\n[bold blue]Available tables in ANT DB:[/bold blue]")
    for i, table in enumerate(ant_tables, 1):
        console.print(f"  {i}. {table['name']}")
    answer = typer.prompt("\nEnter table numbers to include (comma-separated, e.g., '1,3,5' or 'all')",
                          type=str, default="")
    if not answer.strip():
        return []
    if answer.strip().lower() == "all":
        return ant_tables
    try:
        indices = [int(x.strip()) - 1 for x in answer.split(",")]
    except ValueError:
        raise ValidationError("Invalid table selection. Use comma-separated numbers or 'all'")
    return [ant_tables[i] for i in indices if 0 <= i < len(ant_tables)]


@antcde_command(examples=[
    "antcde table pull --json",
    "antcde table pull --table projects --table tasks",
])
def app_tables_get(
    file: str = typer.Option(
        "app-config.json", "--file", "-f", help="Path to app config JSON file"
    ),
    table: Optional[List[str]] = typer.Option(None, "--table", "-t", help="Table to pull (repeatable)"),
):
    """
    Get tables from ANT DB and update app-config.json with selected tables and columns.

    Choose tables with --table (repeatable); --yes selects all tables and writes without asking.
    """
    path = Path(file)
    run = current()
    logger.info(f"Starting table retrieval from ANT DB to {path}")

    ctx = load_app_context()
    client = connect()
    ant_tables = api_tables.tables(client, ctx["license"], ctx["project"])
    logger.info(f"Found {len(ant_tables)} tables in {ctx['level']}")
    if not ant_tables:
        emit({"added": [], "tables": []}, human=lambda: logger.info(f"No tables found in the {ctx['level']}"))
        return

    selected = _select(ant_tables, list(table or []), all_tables=run.yes)
    if not selected:
        emit({"added": [], "tables": []}, human=lambda: logger.info("No tables selected"))
        return
    console.print(f"\n[bold green]Selected {len(selected)} table(s):[/bold green]")
    for t in selected:
        console.print(f"  - {t['name']}")

    tables_config = [
        {"name": t["name"], "columns": [column_config(c) for c in api_tables.columns(client, t["id"], ctx["license"])]}
        for t in selected
    ]

    config_data = {"version": "1.0.0", "tables": []}
    if path.exists():
        try:
            config_data.update(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError as e:
            raise ValidationError(f"Invalid JSON in existing config file: {e}")
    else:
        logger.info(f"Config file {path} does not exist, will create new one")

    existing = {t.get("name") for t in config_data.get("tables", [])}
    new_tables = [t for t in tables_config if t["name"] not in existing]
    config_data.setdefault("tables", []).extend(new_tables)

    console.print(f"\n[bold green]Adding {len(new_tables)} new table(s) to config[/bold green]"
                  if new_tables else "\n[bold yellow]All selected tables already exist in config file[/bold yellow]")
    for t in new_tables:
        console.print(f"  - {t['name']} ({len(t['columns'])} columns)")

    result = {"file": str(path), "added": [t["name"] for t in new_tables], "tables": tables_config,
              "dryRun": run.dry_run}
    if run.dry_run:
        emit(result, human=lambda: console.print("\n[bold blue]DRY RUN - Config file would be updated as shown above[/bold blue]"))
        return
    if not new_tables:
        emit(result)
        return
    if not confirm("\nDo you want to update the app-config.json file?", default=False, write=False):
        logger.info("Operation cancelled by user")
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config_data, indent=2, ensure_ascii=False), encoding="utf-8")
    emit(result, human=lambda: console.print(f"\n[bold green]✓ Updated {path} with {len(new_tables)} new table(s)[/bold green]"))
