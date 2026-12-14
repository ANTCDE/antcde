"""
Seed tables with fake data generated from app-config.json.

Rows are generated per table for the columns that exist both in the config
and in ANT, and imported with one CSV upload per table (records/import).
"""

import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer

from antcde.api import tables as api_tables
from antcde.api.client import connect
from antcde.commands.config_validation import validate_and_normalize_tables_config
from antcde.commands.auth import get_current_environment
from antcde.commands.syncapptables import load_app_context
from antcde.core.context import current
from antcde.core.errors import UsageError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import confirm
from antcde.exceptions import FileNotFoundError, ValidationError
from antcde.logging_config import get_console, get_logger

logger = get_logger(__name__)
console = get_console()


class _LazyFaker:
    """Faker is big; import it on the first fake value, not on every antcde start."""

    _instance = None

    def __getattr__(self, name: str) -> Any:
        if _LazyFaker._instance is None:
            from faker import Faker

            _LazyFaker._instance = Faker()
        return getattr(_LazyFaker._instance, name)


fake = _LazyFaker()


def _options(column: Optional[Dict[str, Any]]) -> List[str]:
    """Dropdown options of an ANT column (a JSON string or a list)."""
    value = (column or {}).get("options_value")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [str(v) for v in value] if isinstance(value, list) else []


def generate_fake_data(column_type: str, column_name: str, options: Optional[List[str]] = None) -> Any:
    """
    Generate fake data based on column type and name hints, in the formats
    records/import accepts (booleans true/false, dates YYYY-MM-DD).
    """
    column_type = column_type.lower()
    column_name = column_name.lower()

    # Text-based fields
    if column_type in ["text", "text-field"]:
        if "name" in column_name:
            return fake.name()
        elif "email" in column_name or "mail" in column_name:
            return fake.email()
        elif "address" in column_name:
            return fake.address().replace("\n", ", ")
        elif "phone" in column_name:
            return fake.phone_number()
        elif "company" in column_name:
            return fake.company()
        elif "description" in column_name or "note" in column_name:
            return fake.text(max_nb_chars=200)
        elif "title" in column_name:
            return fake.sentence(nb_words=6)
        else:
            return fake.text(max_nb_chars=50)

    # Numeric fields
    elif column_type == "integer":
        if "age" in column_name:
            return str(fake.random_int(min=18, max=80))
        elif "year" in column_name:
            return str(fake.year())
        elif "count" in column_name or "number" in column_name:
            return str(fake.random_int(min=1, max=100))
        else:
            return str(fake.random_int(min=1, max=1000))

    elif column_type == "float":
        if "lat" in column_name:
            return str(round(random.uniform(51.0, 53.0), 6))
        elif "lng" in column_name or "lon" in column_name:
            return str(round(random.uniform(4.0, 6.0), 6))
        elif "price" in column_name or "cost" in column_name or "budget" in column_name:
            return str(round(fake.random_number(digits=4) / 100, 2))
        elif "rate" in column_name or "percentage" in column_name:
            return str(round(fake.random_number(digits=2) / 100, 2))
        else:
            return str(round(fake.random_number(digits=2), 2))

    # Boolean fields
    elif column_type == "boolean":
        return str(fake.boolean()).lower()

    # Date fields
    elif column_type == "date":
        return fake.date_this_decade().isoformat()

    # Special types
    elif column_type == "link":
        return fake.url()

    elif column_type == "email":
        return fake.email()

    elif column_type == "dropdown":
        # Only the column's own options pass the import's validation.
        return fake.random_element(options) if options else None

    elif column_type == "sbscode":
        # Dutch SBS code format
        return f"{fake.random_int(min=100000, max=999999)}"

    elif column_type in ("document", "uuid", "table"):
        # References to other records or files: nothing sensible to invent.
        return None

    # Default fallback
    else:
        return f"Sample {column_type}"


def plan_table(config_table: Dict[str, Any], ant_columns: List[Dict[str, Any]], count: int) -> Dict[str, Any]:
    """Rows for one table; only columns that exist in ANT, in ANT's column order."""
    by_name = {c.get("name"): c for c in ant_columns}
    config_columns = {c["name"]: c for c in config_table["columns"]}
    columns = [name for name in by_name if name in config_columns and name != "id"]
    records = []
    for _ in range(count):
        record = {}
        for name in columns:
            config_col, ant_col = config_columns[name], by_name[name]
            if config_col.get("required") or ant_col.get("required") or fake.boolean():
                value = generate_fake_data(ant_col.get("type") or config_col["type"], name, _options(ant_col))
                if value is not None:
                    record[name] = value
        if record:
            records.append(record)
    return {"columns": columns, "records": records}


def config_from_columns(name: str, ant_columns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A table config built from ANT's own columns, for a table without app-config.json: fill every column."""
    return {"name": name, "columns": [{"name": c["name"], "type": c.get("type") or "text", "required": True}
                                      for c in ant_columns if c.get("name")]}


def seed_context(license_id: Optional[str], project_id: Optional[str]) -> Dict[str, Any]:
    """License and project from the flags, or else from dev/dev-settings.json."""
    if not license_id:
        if project_id:
            raise UsageError("--project needs --license", hint="antcde project ls --name <part> shows both ids")
        return load_app_context()
    return {"env": get_current_environment(), "license": license_id, "project": project_id,
            "level": "project" if project_id else "license"}


def load_config_tables(path: Path, names: List[str]) -> List[Dict[str, Any]]:
    """Tables from app-config.json, narrowed to `names`; without the file only --table works."""
    if not path.exists():
        if names:
            return []
        raise FileNotFoundError(f"Config file not found: {path}", str(path),
                                hint="pass --table NAME to seed a table from its ANT columns, or run in an app "
                                     "directory (MCP: pass cwd)")
    try:
        config_tables = validate_and_normalize_tables_config(json.loads(path.read_text(encoding="utf-8")))
    except json.JSONDecodeError as e:
        raise ValidationError(f"Invalid JSON in config file: {e}")
    return [t for t in config_tables if not names or t["name"] in names]


@antcde_command(writes=True, long_running=True, examples=[
    "antcde table seed --count 20 --dry-run --json",
    "antcde table seed --table tasks --license <license-id> --project <project-id> --count 20 --dry-run --json",
])
def app_seed(
    file: str = typer.Option(
        "app-config.json", "--file", "-f", help="Path to app config JSON"
    ),
    count: int = typer.Option(
        10, "--count", "-c", help="Number of records to seed per table"
    ),
    no_wait: bool = typer.Option(False, "--no-wait", help="Do not wait for background imports (100+ rows); report the job ids"),
    table_names: Optional[List[str]] = typer.Option(None, "--table", "-t", help="Only this table (repeatable); works without app-config.json, using the table's ANT columns"),
    license_id: Optional[str] = typer.Option(None, "--license", help="License id instead of dev-settings.json"),
    project_id: Optional[str] = typer.Option(None, "--project", help="Project id instead of dev-settings.json (needs --license)"),
):
    """
    Seed tables with fake data: every table in app-config.json, or only the
    tables named with --table.
    """
    path = Path(file)
    names = list(table_names or [])
    dry_run = current().dry_run
    logger.info(f"Starting data seeding from {path}" if not names else f"Seeding {', '.join(names)}")

    ctx = seed_context(license_id, project_id)
    config_tables = load_config_tables(path, names)
    configured = {t["name"] for t in config_tables}

    client = connect()
    ant_tables = {t["name"]: t for t in api_tables.tables(client, ctx["license"], ctx["project"])}
    logger.info(f"Found {len(ant_tables)} tables in {ctx['level']}")

    plans, skipped = [], []
    for config_table in config_tables + [{"name": n} for n in names if n not in configured]:
        table = ant_tables.get(config_table["name"])
        if table is None:
            logger.warning(f"Table '{config_table['name']}' not found in ANT, skipping")
            skipped.append(config_table["name"])
            continue
        ant_columns = api_tables.columns(client, table["id"], ctx["license"])
        if "columns" not in config_table:
            config_table = config_from_columns(config_table["name"], ant_columns)
        plan = plan_table(config_table, ant_columns, count)
        if plan["records"]:
            plans.append({"table": config_table["name"], "table_id": table["id"], **plan})

    result = {"env": ctx["env"], "level": ctx["level"], "dryRun": dry_run, "skipped": skipped, "tables": []}
    if not plans:
        emit(result, human=lambda: logger.info("No tables found to seed"))
        return

    total = sum(len(p["records"]) for p in plans)
    verb = "Would seed" if dry_run else "Will seed"
    console.print(f"\n[bold]{verb} {total} records across {len(plans)} tables:[/bold]")
    for plan in plans:
        console.print(f"  {plan['table']}: {len(plan['records'])} records, columns {', '.join(plan['columns'])}")

    if not dry_run and not confirm(f"\nDo you want to proceed with seeding {total} records?", default=False):
        logger.info("Seeding cancelled by user")
        return

    for plan in plans:
        logger.info(f"Seeding {len(plan['records'])} records into table '{plan['table']}'")
        imported = api_tables.import_csv(client, plan["table_id"], plan["records"], plan["columns"],
                                         license_id=ctx["license"], project_id=ctx["project"], wait=not no_wait)
        result["tables"].append({"table": plan["table"], **imported})
    if dry_run:
        result["planned"] = client.planned

    def human():
        for table in result["tables"]:
            counts = ", ".join(f"{table[k]} {k}" for k in ("created", "updated", "skipped") if table.get(k))
            jobs = [c["jobId"] for c in table["chunks"] if c.get("jobId") and not c.get("status")]
            note = f" — running in the background: {', '.join(jobs)}" if jobs else ""
            logger.info(f"  {table['table']}: {table['rows']} rows{f' ({counts})' if counts else ''}{note}")
        logger.info("Dry run completed - no data was inserted" if dry_run
                    else f"Seeded {total} records across {len(plans)} tables")

    emit(result, human=human)
