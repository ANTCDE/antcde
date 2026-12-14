import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import typer

from antcde.api import tables as api_tables
from antcde.api.client import AntClient, connect
from antcde.commands.auth import (
    get_current_environment,
    get_dev_settings,
)
from antcde.logging_config import get_logger, get_console
from antcde.core.context import current
from antcde.core.errors import AntcdeError
from antcde.core.meta import antcde_command
from antcde.core.prompts import confirm
from antcde.core.output import emit
from antcde.exceptions import ConfigError, FileNotFoundError, APIError, ValidationError


logger = get_logger(__name__)
console = get_console()


"""
In-memory seed-profielen.

Gebruik:
- Key = profielnaam
- Value = lijst van (TABLE_NAME, rows)

Voorbeeld:
INTERNAL_SEED_PROFILES["sales-demo"] = [
    ("APP_CUSTOMERS", [{"id": "cust_1", "name": "Acme"}]),
    ("APP_ORDERS", [{"id": "ord_1", "customer_id": "cust_1"}]),
]
"""
INTERNAL_SEED_PROFILES: Dict[str, List[Tuple[str, List[Dict[str, Any]]]]] = {}
DEFAULT_SEED_DIR = Path("./dev/seeds")

# Tabellen in dev/tables-schema die geen vaste custom-seed zijn (transactioneel / runtime).
SCHEMA_TABLES_EXCLUDE_FROM_MISSING_SEED_HINT = frozenset()

DEFAULT_SEED_KEY_CONFIG = Path("./dev/seed-custom.keys.json")
TABLE_BUSINESS_KEY_FIELDS: Dict[str, Tuple[str, ...]] = {}


def _load_business_key_fields(config_path: Path = DEFAULT_SEED_KEY_CONFIG) -> Dict[str, Tuple[str, ...]]:
    """
    Optionele project-lokale match keys voor idempotente upsert.
    Formaat:
    {
      "tables": {
        "TABLE_NAME": ["field_a", "field_b"]
      }
    }
    """
    if not config_path.is_file():
        return {}
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValidationError(f"Invalid JSON in seed key config '{config_path}': {e}")

    tables = data.get("tables")
    if not isinstance(tables, dict):
        raise ValidationError(f"Seed key config '{config_path}' must contain object: tables")

    out: Dict[str, Tuple[str, ...]] = {}
    for table_name, fields in tables.items():
        if not isinstance(table_name, str) or not table_name.strip():
            continue
        if not isinstance(fields, list):
            raise ValidationError(
                f"Seed key config '{config_path}' table '{table_name}' must map to a field list"
            )
        normalized = tuple(str(f).strip() for f in fields if str(f).strip())
        if normalized:
            out[table_name.strip()] = normalized
    return out


def _load_internal_seed_profile(profile_name: str) -> List[Tuple[str, List[Dict[str, Any]]]]:
    profile = INTERNAL_SEED_PROFILES.get(profile_name)
    if not profile:
        return []
    return profile


def _preferred_table_order(table_names: List[str]) -> List[str]:
    """Standaard sortering voor seedbestanden."""
    return sorted(table_names)


def _load_seed_rows_from_file(seed_file: Path, table_name: str) -> List[Dict[str, Any]]:
    try:
        raw = json.loads(seed_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValidationError(f"Invalid JSON in seed file '{seed_file}': {e}")

    if isinstance(raw, list):
        rows = raw
    elif isinstance(raw, dict) and isinstance(raw.get("rows"), list):
        rows = raw["rows"]
    else:
        raise ValidationError(
            f"Seed file '{seed_file}' for table '{table_name}' must contain a list "
            "or an object with a 'rows' list"
        )

    normalized_rows: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValidationError(
                f"Seed file '{seed_file}' row {idx} for table '{table_name}' must be an object"
            )
        normalized_rows.append(row)
    return normalized_rows


def _load_seed_tables_from_dir(seed_dir: Path) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """
    Load generic seed tables from `*.seed.json` files in seed_dir.
    Filename format: <TABLE_NAME>.seed.json.
    """
    if not seed_dir.exists() or not seed_dir.is_dir():
        return []

    seed_files = sorted(seed_dir.glob("*.seed.json"))
    if not seed_files:
        return []

    by_table: Dict[str, List[Dict[str, Any]]] = {}
    for seed_file in seed_files:
        table_name = seed_file.name[: -len(".seed.json")]
        if not table_name:
            continue
        rows = _load_seed_rows_from_file(seed_file, table_name)
        by_table[table_name] = rows

    ordered_names = _preferred_table_order(list(by_table.keys()))
    return [(name, by_table[name]) for name in ordered_names]


def _load_schema_table_names() -> Optional[set]:
    """Namen uit ./dev/tables-schema.json (zelfde bron als table sync), of None als bestand ontbreekt."""
    p = Path("./dev/tables-schema.json")
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.warning("Kon dev/tables-schema.json niet parsen - schema-hints voor seed-custom overgeslagen")
        return None
    tables = data.get("tables")
    if not isinstance(tables, list):
        return None
    return {str(t["name"]) for t in tables if isinstance(t, dict) and t.get("name")}


def _tables_missing_custom_seed_definition(
    in_project: set, schema_names: Optional[set], configured_seed_table_names: set
) -> List[str]:
    """Tabellen die wel in het project horen (en idealiter in het schema), maar geen rijen in seed_custom.py."""
    excl = SCHEMA_TABLES_EXCLUDE_FROM_MISSING_SEED_HINT
    if schema_names is not None:
        candidates = (schema_names & in_project) - configured_seed_table_names - excl
    else:
        candidates = in_project - configured_seed_table_names - excl
    return sorted(candidates)


def _project_table_index(client: AntClient, project_id: str, license_id: Optional[str]) -> Tuple[set, Dict[str, Any]]:
    """Een keer de tabellen ophalen - minder API-calls; dict voor snelle lookup bij upsert."""
    by_name: Dict[str, Any] = {
        str(t["name"]): t for t in api_tables.project_tables(client, project_id, license_id) if t.get("name")
    }
    return set(by_name.keys()), by_name


TableQueryCache = Dict[Tuple[str, str], Dict[str, Any]]


# Pauze tussen opeenvolgende PUT/POST (accept-omgeving rate-limiet bij grote stock-seed).
SEED_WRITE_PAUSE_SEC = 0.08


def _query_table_rows_block(
    client: AntClient,
    project_id: str,
    table_name: str,
    cache: Optional[TableQueryCache] = None,
) -> Dict[str, Any]:
    """
    Een query per tabel per seed-run: gebruik dezelfde `cache` dict voor preview en upsert
    (voorkomt dubbele /tables/query; de client wacht zelf bij 429).
    """
    key = (project_id, table_name)
    if cache is not None and key in cache:
        return cache[key]
    block = api_tables.query_rows(client, table_name, project_id)
    if cache is not None:
        cache[key] = block
    return block


def _table_record_count_summary(
    client: AntClient, project_id: str, table_name: str, cache: Optional[TableQueryCache] = None
) -> str:
    """Huidig aantal records (via metadata.count of pagina); bij geen metadata en limit bereikt: >=n."""
    try:
        block = _query_table_rows_block(client, project_id, table_name, cache=cache)
    except AntcdeError as e:
        if e.exit_code != 1:
            raise
        return "? (query mislukt)"
    records = block.get("records") or []
    meta = block.get("metadata") or block.get("stats") or {}
    cnt = meta.get("count")
    if cnt is not None:
        return str(int(cnt))
    n = len(records)
    if n >= 5000:
        return f">={n}"
    return str(n)


def _existing_records(
    client: AntClient, project_id: str, table_name: str, cache: Optional[TableQueryCache] = None
) -> List[Dict[str, Any]]:
    block = _query_table_rows_block(client, project_id, table_name, cache=cache)
    return block.get("records", []) or []


def _row_key(table_name: str, row: Dict[str, Any]) -> str:
    key_fields = TABLE_BUSINESS_KEY_FIELDS.get(table_name)
    if key_fields:
        parts: List[str] = []
        has_any = False
        for field in key_fields:
            v = row.get(field)
            c = _canon(v).strip().lower()
            parts.append(c)
            if c:
                has_any = True
        if has_any:
            return f"{table_name}:{'|'.join(parts)}"

    rid = str(row.get("id", "")).strip().lower()
    if rid:
        return rid
    return f"{table_name}:{_canon(row)}"


def _canon(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _coerce_float(v: Any) -> Optional[float]:
    if type(v) is bool:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _coerce_bool_for_api_field(x: Any) -> Optional[bool]:
    """
    ANT levert soms 0/1 i.p.v. False/True. Alleen gebruiken als de andere kant een echte bool is,
    zodat gewone integers (bijv. stock_qty) niet als vlag worden gelezen.
    """
    if type(x) is bool:
        return x
    if x is None or x == "":
        return False
    if isinstance(x, int) and type(x) is not bool:
        if x == 0:
            return False
        if x == 1:
            return True
        return None
    if isinstance(x, str):
        s = x.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
        if s == "":
            return False
        return None
    return None


def _values_equivalent(a: Any, b: Any) -> bool:
    """ANT levert vaak 18.0 i.p.v. 18; bools soms als 0/1. `id`-vergelijking zit in _is_same_record."""
    if type(a) is bool or type(b) is bool:
        if type(a) is bool:
            cb = _coerce_bool_for_api_field(b)
            return cb is not None and a == cb
        ca = _coerce_bool_for_api_field(a)
        return ca is not None and ca == b
    if a is None or a == "":
        return b is None or b == ""
    if b is None or b == "":
        return a is None or a == ""
    fa = _coerce_float(a)
    fb = _coerce_float(b)
    if fa is not None and fb is not None and math.isfinite(fa) and math.isfinite(fb):
        return math.isclose(fa, fb, rel_tol=0, abs_tol=1e-5)
    return _canon(a) == _canon(b)


def _is_same_record(
    existing: Dict[str, Any], desired: Dict[str, Any], table_name: str
) -> bool:
    # Match gebeurt op key uit _row_key; `id` overslaan omdat ANT soms andere id gebruikt.
    for key, desired_value in desired.items():
        if key == "id":
            continue
        existing_value = existing.get(key)
        if type(desired_value) is bool and existing_value is None and not desired_value:
            continue
        if not _values_equivalent(existing_value, desired_value):
            return False
    return True


def _upsert_rows(
    client: AntClient,
    project_id: str,
    table_name: str,
    rows: List[Dict[str, Any]],
    dry_run: bool,
    cache: Optional[TableQueryCache] = None,
    tables_by_name: Optional[Dict[str, Any]] = None,
    license_id: Optional[str] = None,
) -> Tuple[int, int, int]:
    if tables_by_name is None:
        tables_by_name = _project_table_index(client, project_id, license_id)[1]
    table = tables_by_name.get(table_name)
    if table is None:
        raise APIError(f"Tabel niet gevonden in project: {table_name}")
    context = {"license_id": license_id, "project_id": project_id}
    existing_rows = _existing_records(client, project_id, table_name, cache=cache)
    existing_by_key: Dict[str, Dict[str, Any]] = {}
    for existing in existing_rows:
        key = _row_key(table_name, existing)
        if key and key not in existing_by_key:
            existing_by_key[key] = existing
    created = 0
    updated = 0
    unchanged = 0

    for row in rows:
        key = _row_key(table_name, row)
        if not key:
            continue
        existing = existing_by_key.get(key)
        same = bool(existing and _is_same_record(existing, row, table_name))
        existing_record_id = str(existing.get("id", "")).strip() if existing else ""

        if dry_run:
            if same:
                unchanged += 1
            elif existing:
                updated += 1
            else:
                created += 1
            continue

        if same:
            unchanged += 1
        elif existing:
            time.sleep(SEED_WRITE_PAUSE_SEC)
            merged = {**existing, **row}
            merged["id"] = existing_record_id
            api_tables.update_record(client, table["id"], existing_record_id, merged, **context)
            updated += 1
        else:
            time.sleep(SEED_WRITE_PAUSE_SEC)
            api_tables.create_record(client, table["id"], row, **context)
            created += 1

    return created, updated, unchanged


def _run_custom_seed_tables(
    client: AntClient,
    project_id: str,
    to_run: List[Tuple[str, List[Dict[str, Any]]]],
    dry_run_flag: bool,
    query_cache: TableQueryCache,
    tables_by_name: Dict[str, Any],
    license_id: Optional[str] = None,
) -> Tuple[int, int, int, List[str]]:
    """Voert custom-seed-tabellen in volgorde uit."""
    tc = tu = tun = 0
    summary_parts: List[str] = []
    for table_name, rows in to_run:
        c, u, unch = _upsert_rows(
            client,
            project_id,
            table_name,
            rows,
            dry_run_flag,
            cache=query_cache,
            tables_by_name=tables_by_name,
            license_id=license_id,
        )
        tc += c
        tu += u
        tun += unch
        summary_parts.append(f"{table_name} created={c} updated={u} unchanged={unch}")
    return tc, tu, tun, summary_parts


@antcde_command(writes=True, examples=[
    "antcde table seed-custom --dry-run --json",
    "antcde table seed-custom --seed-dir dev/seeds --yes",
])
def app_seed_custom(
    seed_dir: str = typer.Option(
        str(DEFAULT_SEED_DIR),
        "--seed-dir",
        help="Map met generieke seedbestanden per tabel (*.seed.json)",
    ),
    profile: str = typer.Option(
        "",
        "--seed-profile",
        help="Interne profielnaam uit INTERNAL_SEED_PROFILES in seed_custom.py",
    ),
):
    """
    Haal eerst projecttabellen op en seed alleen ondersteunde tabellen die echt bestaan.

    Seedbron:
    - Eerst: `--seed-dir` met `*.seed.json` per tabel (bijv. APP_MATERIALS.seed.json)
    - Optioneel: intern profiel via `--seed-profile` (zie INTERNAL_SEED_PROFILES in seed_custom.py)
    Ontbrekende tabellen worden overgeslagen met een melding.
    """
    dry_run = current().dry_run
    force = current().yes
    dev_settings_path = Path("./dev/dev-settings.json")
    if not dev_settings_path.exists():
        raise FileNotFoundError(
            f"Dev settings file not found: {dev_settings_path}. Run 'antcde init' first.",
            str(dev_settings_path),
        )

    try:
        dev_settings = json.loads(dev_settings_path.read_text(encoding="utf-8"))
        current_env = get_current_environment()
        settings = get_dev_settings(dev_settings, current_env)
        project_id = settings["project"]
        license_id = settings["license"] or None
        if not project_id:
            raise ConfigError("Geen project ingesteld in dev-settings.json", str(dev_settings_path))
    except json.JSONDecodeError as e:
        raise ConfigError(f"Invalid JSON in dev settings file: {e}", str(dev_settings_path))

    global TABLE_BUSINESS_KEY_FIELDS
    TABLE_BUSINESS_KEY_FIELDS = _load_business_key_fields()
    client = connect()

    query_cache: TableQueryCache = {}

    in_project, tables_by_name = _project_table_index(client, project_id, license_id)
    console.print(
        f"[dim]Projecttabellen opgehaald: {len(in_project)} gevonden. "
        "Seed-custom controleert eerst welke doel-tabellen hiervan bestaan.[/dim]"
    )
    requested_seed_tables = _load_seed_tables_from_dir(Path(seed_dir))
    if requested_seed_tables:
        console.print(
            f"[dim]Seedbron: {len(requested_seed_tables)} tabelbestand(en) uit "
            f"{Path(seed_dir)} (*.seed.json).[/dim]"
        )
    else:
        requested_seed_tables = _load_internal_seed_profile(profile) if profile else []
        if requested_seed_tables:
            console.print(
                f"[dim]Seedbron: intern profiel '{profile}' uit seed_custom.py.[/dim]"
            )
        else:
            if profile:
                console.print(
                    f"[yellow]Profiel '{profile}' niet gevonden of leeg in INTERNAL_SEED_PROFILES. "
                    "Gebruik een bestaand profiel of vul deze in seed_custom.py.[/yellow]"
                )
            else:
                console.print(
                    "[yellow]Geen seedbestanden gevonden. Plaats seedbestanden als "
                    f"<TABLE_NAME>.seed.json in {Path(seed_dir)} of gebruik --seed-profile.[/yellow]"
                )
            return

    schema_table_names = _load_schema_table_names()
    to_run: List[Tuple[str, List[Dict[str, Any]]]] = []
    skipped: List[str] = []
    for table_name, rows in requested_seed_tables:
        if table_name in in_project:
            to_run.append((table_name, rows))
        else:
            skipped.append(table_name)

    mode = "DRY RUN" if dry_run else "EXECUTE"
    console.print(f"\n[bold cyan]{mode} seed-custom voor project {project_id}[/bold cyan]")
    if not to_run:
        console.print(
            "[yellow]Geen van de custom-seed tabellen staat in dit project. "
            "Voer eerst `antcde app sync tables` uit (app-config / dev/tables-schema).[/yellow]"
        )
        return

    console.print("[dim]Tabellen in project die worden meegenomen (seed vs. huidige database):[/dim]")
    for table_name, rows in to_run:
        n_seed = len(rows)
        n_db_label = _table_record_count_summary(client, project_id, table_name, cache=query_cache)
        extra = ""
        if n_db_label.isdigit() and int(n_db_label) == 0:
            extra = " [yellow](tabel leeg - nog niet geseed)[/yellow]"
        elif n_db_label.startswith(">="):
            extra = " [dim](minimaal; totaal mogelijk hoger)[/dim]"
        console.print(
            f"- {table_name}: {n_seed} seed-rijen | nu in database: {n_db_label}{extra}"
        )

    if skipped:
        console.print("[dim]Overgeslagen (tabel ontbreekt in project - eerst sync tables):[/dim]")
        for name in skipped:
            console.print(f"  [dim]- {name}[/dim]")

    configured_seed_table_names = {name for name, _ in requested_seed_tables}
    missing_seed_def = _tables_missing_custom_seed_definition(
        in_project, schema_table_names, configured_seed_table_names
    )
    if missing_seed_def:
        src = "dev/tables-schema.json + project" if schema_table_names is not None else "projecttabellen (minus uitzonderingen)"
        console.print(
            f"[yellow]Geen custom-seed gedefinieerd in seed_custom.py ({src}) - voeg daar rijen toe indien nodig:[/yellow]"
        )
        for name in missing_seed_def:
            nd = _table_record_count_summary(client, project_id, name, cache=query_cache)
            console.print(f"  - {name}  [dim](in DB nu: {nd})[/dim]")
    elif schema_table_names is None:
        console.print(
            "[dim]Tip: zet dev/tables-schema.json naast dev-settings voor gerichte "
            "\"ontbrekende seed\"-hints met minder ruis.[/dim]"
        )

    if schema_table_names is not None:
        extra_project_only = sorted(
            n
            for n in in_project
            if n not in schema_table_names
            and n not in configured_seed_table_names
        )
        if extra_project_only:
            console.print(
                "[dim]Tabellen alleen in het project (niet in lokaal dev/tables-schema.json):[/dim]"
            )
            for name in extra_project_only:
                console.print(f"  [dim]- {name}[/dim]")

    console.print(
        "[dim]Zoals `app sync tables` alleen schema-diff doorvoert, schrijft seed-custom alleen rijen die "
        "afwijken van de seed (identiek -> geen PUT/POST).[/dim]"
    )

    if not dry_run and not force:
        plan_c, plan_u, plan_unch, _ = _run_custom_seed_tables(
            client,
            project_id,
            to_run,
            True,
            query_cache,
            tables_by_name,
            license_id,
        )
        if plan_c == 0 and plan_u == 0:
            console.print(
                "[green]Geen seed-wijzigingen nodig: alle rijen komen al overeen met seed_custom "
                "(zoals 'No changes needed' bij app sync tables).[/green]"
            )
            logger.info("seed-custom: geen creates/updates nodig")
            return
        console.print(
            f"[dim]Na bevestiging: {plan_c} create(s), {plan_u} update(s); "
            f"{plan_unch} rijen ongewijzigd (geen write).[/dim]"
        )

    if not dry_run and not force:
        if not confirm("\nDoorgaan met custom seed?", default=False):
            logger.info("Custom seed geannuleerd")
            return

    exec_c, exec_u, exec_unch, summary_parts = _run_custom_seed_tables(
        client,
        project_id,
        to_run,
        dry_run,
        query_cache,
        tables_by_name,
        license_id,
    )
    total_writes = exec_c + exec_u

    def human():
        logger.info("seed-custom klaar | " + " | ".join(summary_parts))
        if total_writes == 0:
            logger.info("Niets te seeden: alle custom seed-waarden staan al correct in de gezochte tabellen.")

    emit({"project": project_id, "dryRun": dry_run, "created": exec_c, "updated": exec_u,
          "unchanged": exec_unch, "tables": summary_parts, "skipped": skipped}, human=human)
