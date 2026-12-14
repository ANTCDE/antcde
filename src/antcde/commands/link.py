"""
Link local apps to their App Store apps by writing dev/dev-settings.json.

An app that exists in the store but has no app-id locally gets a *second*
store app on its next `antcde app deploy`. This command matches local apps to
the store apps our licenses own, shows what it would change (dry run by
default) and, with --write, creates or completes dev-settings.json.

Writing never replaces an existing non-empty value. The one exception is the
license, and only when a decision file entry explicitly lists it under
"override"; every such change is reported separately.
"""

import difflib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlencode

import typer
from rich import box
from rich.markup import escape
from rich.table import Table

from antcde.logging_config import get_logger, get_console
from antcde.core import envvars
from antcde.core.errors import ConfigError
from antcde.core.meta import antcde_command
from antcde.commands.auth import (
    ENVIRONMENTS,
    get_current_environment,
    require_known_environment,
)
from antcde.commands.app_finder import select_apps
from antcde.api.client import AntClient
from antcde.commands.status import StoreClient, _items, list_licenses, resolve_clients

logger = get_logger(__name__)
console = get_console()

# Same defaults as `antcde init`.
DEFAULT_ICON = "mdi-plus"
DEFAULT_COLOR = "#06D6A0"
DEFAULT_PROJECT_REQUIRED = True

FUZZY_THRESHOLD = 0.75
DECISION_KEYS = {"app_id", "license", "override", "needs_decision", "comment"}
OVERRIDABLE = {"license"}
_UNSET = object()

# Actions that write a file.
WRITE_ACTIONS = ("create", "fill", "change")


class DecisionError(ValueError):
    """The decision file is unreadable or malformed."""


# --- Decision file ---

@dataclass
class Decision:
    app_id: object = _UNSET          # _UNSET | None | "<uuid>"
    license: object = _UNSET         # _UNSET | None | "<uuid>"
    override: Set[str] = field(default_factory=set)
    needs_decision: Optional[str] = None


@dataclass
class EnvDecisions:
    default_license: Optional[str] = None
    default_project: Optional[str] = None
    apps: Dict[str, Decision] = field(default_factory=dict)


def _optional_str(value, where: str):
    if value is not None and not isinstance(value, str):
        raise DecisionError(f"{where}: expected a string or null")
    return value


def parse_decisions(data) -> Dict[str, EnvDecisions]:
    """Validate a decoded decision file. Raises DecisionError on any problem."""
    if not isinstance(data, dict):
        raise DecisionError("top level must be an object keyed by environment")
    result = {}
    for env, block in data.items():
        if env not in ENVIRONMENTS:
            raise DecisionError(f"unknown environment '{env}' (available: {', '.join(ENVIRONMENTS)})")
        if not isinstance(block, dict) or set(block) - {"defaults", "apps"}:
            raise DecisionError(f"{env}: only 'defaults' and 'apps' are allowed")
        defaults = block.get("defaults") or {}
        if not isinstance(defaults, dict) or set(defaults) - {"license", "project"}:
            raise DecisionError(f"{env}.defaults: only 'license' and 'project' are allowed")
        env_dec = EnvDecisions(
            default_license=_optional_str(defaults.get("license"), f"{env}.defaults.license"),
            default_project=_optional_str(defaults.get("project"), f"{env}.defaults.project"),
        )
        apps = block.get("apps") or {}
        if not isinstance(apps, dict):
            raise DecisionError(f"{env}.apps must be an object keyed by folder name")
        for name, entry in apps.items():
            where = f"{env}.apps.{name}"
            if not isinstance(entry, dict):
                raise DecisionError(f"{where}: expected an object")
            unknown = set(entry) - DECISION_KEYS
            if unknown:
                raise DecisionError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
            override = entry.get("override", [])
            if not isinstance(override, list) or not all(isinstance(o, str) for o in override):
                raise DecisionError(f"{where}.override: expected a list of field names")
            if set(override) - OVERRIDABLE:
                raise DecisionError(f"{where}.override: only {', '.join(sorted(OVERRIDABLE))} can be overridden")
            needs = entry.get("needs_decision")
            if needs is not None and not isinstance(needs, str):
                raise DecisionError(f"{where}.needs_decision: expected a string")
            env_dec.apps[name] = Decision(
                app_id=_optional_str(entry["app_id"], f"{where}.app_id") if "app_id" in entry else _UNSET,
                license=_optional_str(entry["license"], f"{where}.license") if "license" in entry else _UNSET,
                override=set(override),
                needs_decision=needs,
            )
        result[env] = env_dec
    return result


def load_decisions(path: Path) -> Dict[str, EnvDecisions]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise DecisionError(f"cannot read {path}: {e}")
    except ValueError as e:
        raise DecisionError(f"{path} is not valid JSON: {e}")
    return parse_decisions(data)


# --- Store index ---

@dataclass
class StoreApp:
    id: str
    title: str
    license: str
    icon: Optional[str] = None
    color: Optional[str] = None
    deprecated: bool = False


def make_client(client: AntClient) -> StoreClient:
    """Store client on top of an API client. Patched in tests."""
    return StoreClient(client)


def build_store_index(client: StoreClient, licenses: List[Tuple[str, str]]) -> Tuple[Dict[str, StoreApp], List[str]]:
    """All store apps owned by any of the licenses, keyed by app id, plus per-license errors."""
    index, errors = {}, []
    for license_id, name in licenses:
        query = urlencode({"store_mode": "owned", "publisher": license_id, "include_deprecated": "true"})
        payload, err = client.get(f"/apps?{query}", license_id)
        if err is not None:
            errors.append(f"{name}: {err.kind}{f' {err.status}' if err.status else ''}")
            continue
        try:
            items = _items(payload)
        except ValueError:
            errors.append(f"{name}: invalid response")
            continue
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            owner = item.get("license")
            owner_id = owner.get("id") if isinstance(owner, dict) else None
            index[item["id"]] = StoreApp(
                id=item["id"],
                title=item.get("title") or "",
                license=owner_id or license_id,
                icon=item.get("icon"),
                color=item.get("color"),
                deprecated=bool(item.get("is_deprecated")),
            )
    return index, errors


# --- Local apps ---

@dataclass
class LocalApp:
    name: str
    path: Path
    package_name: Optional[str]
    app_config: dict
    settings: Optional[dict]
    settings_text: Optional[str]
    settings_error: Optional[str] = None

    @property
    def settings_path(self) -> Path:
        return self.path / "dev" / "dev-settings.json"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_local_app(app: Dict) -> LocalApp:
    path = app["path"]
    pkg = _read_json(path / "package.json")
    app_config = _read_json(path / "app-config.json")
    settings_path = path / "dev" / "dev-settings.json"
    settings, text, error = None, None, None
    if settings_path.is_file():
        # Bytes, not read_text(): universal newlines would turn CRLF into LF
        # and the rewrite would then silently change every CRLF file.
        text = settings_path.read_bytes().decode("utf-8")
        try:
            settings = json.loads(text)
        except ValueError:
            error = "invalid dev-settings.json"
        else:
            if not isinstance(settings, dict):
                settings, error = None, "invalid dev-settings.json"
    return LocalApp(
        name=app["name"],
        path=path,
        package_name=pkg.get("name") if isinstance(pkg, dict) else None,
        app_config=app_config if isinstance(app_config, dict) else {},
        settings=settings,
        settings_text=text,
        settings_error=error,
    )


# Name prefixes dropped before matching. ANTCDE_APP_PREFIXES (comma-separated,
# e.g. "acme-,acme_") adds your own naming convention to the generic ones.
DEFAULT_PREFIXES = ("app-",)


def name_prefixes() -> List[str]:
    extra = [p.strip().lower() for p in envvars.get("ANTCDE_APP_PREFIXES").split(",") if p.strip()]
    return sorted({*DEFAULT_PREFIXES, *extra}, key=len, reverse=True)


def norm(value: Optional[str]) -> str:
    """Normalise a name or title for matching: no scope, prefix, case or punctuation."""
    value = (value or "").lower()
    value = re.sub(r"^@[^/]+/", "", value)
    for prefix in name_prefixes():
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    return re.sub(r"[^a-z0-9]", "", value)


def local_keys(local: LocalApp) -> Set[str]:
    store_block = local.app_config.get("store") if isinstance(local.app_config.get("store"), dict) else {}
    candidates = [
        local.name,
        local.package_name,
        local.app_config.get("title"),
        store_block.get("title"),
        (local.settings or {}).get("title"),
    ]
    return {k for k in (norm(c) for c in candidates if isinstance(c, str)) if k}


# --- Matching ---

@dataclass
class Match:
    level: str  # decided | verified | stale | exact | ambiguous | fuzzy | none | error
    app: Optional[StoreApp] = None
    candidates: List[StoreApp] = field(default_factory=list)
    note: str = ""


def _env_settings(local: LocalApp, env: str) -> dict:
    envs = (local.settings or {}).get("environments")
    entry = envs.get(env) if isinstance(envs, dict) else None
    return entry if isinstance(entry, dict) else {}


def _existing_app_id(entry: dict) -> str:
    store = entry.get("store")
    return (store.get("app-id") if isinstance(store, dict) else None) or ""


def match_app(local: LocalApp, env: str, index: Dict[str, StoreApp], decision: Optional[Decision]) -> Match:
    """Find the store app for a local app; the first applicable level wins."""
    if decision is not None:
        if decision.needs_decision:
            return Match("decided", note=decision.needs_decision)
        if decision.app_id is not _UNSET:
            if decision.app_id is None:
                return Match("decided", note="not linked (decision file)")
            app = index.get(decision.app_id)
            if app is None:
                return Match("error", note=f"decision app_id {decision.app_id} is not owned by any of our licenses")
            return Match("decided", app=app)

    entry = _env_settings(local, env)
    existing = _existing_app_id(entry)
    if existing:
        app = index.get(existing)
        return Match("verified", app=app) if app else Match("stale", note="stale app-id? not owned by any of our licenses")

    keys = local_keys(local)
    exact = [a for a in index.values() if norm(a.title) in keys]
    if len(exact) == 1:
        return Match("exact", app=exact[0])
    if len(exact) > 1:
        license_id = entry.get("license")
        on_license = [a for a in exact if license_id and a.license == license_id]
        if len(on_license) == 1:
            return Match("exact", app=on_license[0], candidates=exact, note="ambiguous, picked by dev-settings license")
        return Match("ambiguous", candidates=exact)

    fuzzy = []
    for app in index.values():
        title = norm(app.title)
        if not title:
            continue
        score = max(difflib.SequenceMatcher(None, title, k).ratio() for k in keys) if keys else 0
        substring = any(len(k) > 4 and (k in title or title in k) for k in keys)
        if score >= FUZZY_THRESHOLD or substring:
            fuzzy.append((score, app))
    if fuzzy:
        fuzzy.sort(key=lambda pair: -pair[0])
        return Match("fuzzy", candidates=[a for _, a in fuzzy[:3]])
    return Match("none")


def flag_double_claims(matches: Dict[str, Match]) -> None:
    """A store app claimed by more than one folder needs a human decision."""
    claims = defaultdict(list)
    for name, m in matches.items():
        if m.app is not None and m.level in ("decided", "verified", "exact"):
            claims[m.app.id].append(name)
    for app_id, names in claims.items():
        if len(names) > 1:
            for name in names:
                m = matches[name]
                matches[name] = Match("ambiguous", candidates=[m.app],
                                      note=f"store app {app_id[:8]} claimed by {', '.join(sorted(names))}")


# --- Planning ---

@dataclass
class Row:
    app: str
    env: str
    action: str  # keep | create | fill | change | skip | needs decision | error
    match: str
    app_id: str = ""
    license: str = ""
    project: str = ""
    changes: List[str] = field(default_factory=list)
    overrides: List[Tuple[str, str, str]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    new_settings: Optional[dict] = None
    local: Optional[LocalApp] = None


def _first(*values):
    for value in values:
        if value not in (None, ""):
            return value
    return None


def _top_level_defaults(local: LocalApp, store_app: Optional[StoreApp]) -> Dict[str, object]:
    store_block = local.app_config.get("store") if isinstance(local.app_config.get("store"), dict) else {}
    project_required = store_block.get("project_required")
    return {
        "title": _first(store_block.get("title"), local.app_config.get("title"),
                        store_app.title if store_app else None, re.sub(r"^ca_", "", local.name)),
        "icon": _first(store_block.get("icon"), store_app.icon if store_app else None, DEFAULT_ICON),
        "color": _first(store_block.get("color"), store_app.color if store_app else None, DEFAULT_COLOR),
        "project-required": project_required if isinstance(project_required, bool) else DEFAULT_PROJECT_REQUIRED,
    }


def _short(value: str) -> str:
    return f"{value[:8]}…" if value else "''"


def plan_changes(local: LocalApp, env: str, match: Match, decision: Optional[Decision],
                 env_dec: EnvDecisions) -> Row:
    """Decide what to write for one app × env. Pure: touches no files."""
    row = Row(app=local.name, env=env, action="keep", match=match.level, local=local)

    def stop(action: str, note: str) -> Row:
        row.action = action
        row.notes.append(note)
        return row

    if local.settings_error:
        return stop("error", local.settings_error)
    if local.settings is not None and not isinstance(local.settings.get("environments"), dict):
        return stop("skip", "legacy dev-settings (no environments)")
    if match.level == "error":
        return stop("error", match.note)
    if match.level == "stale":
        row.app_id = _existing_app_id(_env_settings(local, env))
        return stop("skip", match.note)
    if decision is not None and decision.needs_decision:
        return stop("needs decision", decision.needs_decision)
    if match.level in ("ambiguous", "fuzzy"):
        titles = "; ".join(f"{c.title} ({c.id[:8]})" for c in match.candidates)
        return stop("needs decision", match.note or f"{match.level}: {titles}")

    creating = local.settings is None
    settings = {"environments": {}} if creating else deepcopy(local.settings)
    envs = settings["environments"]
    new_entry = env not in envs
    entry = envs.setdefault(env, {})
    store_app = match.app

    # --- license ---
    if decision is not None and decision.license is not _UNSET:
        target_license = decision.license or ""
        license_source = "decision file"
    elif store_app is not None:
        target_license = store_app.license
        license_source = "store app owner"
    else:
        target_license = env_dec.default_license or ""
        license_source = "default"
    current_license = entry.get("license") or ""
    final_license = current_license
    if not current_license and target_license:
        entry["license"] = final_license = target_license
        row.changes.append(f"license ← {_short(target_license)} ({license_source})")
    elif current_license and target_license and current_license != target_license:
        if decision is not None and "license" in decision.override:
            entry["license"] = final_license = target_license
            row.overrides.append(("license", current_license, target_license))
            row.changes.append(f"license {_short(current_license)} → {_short(target_license)} (override)")
            if entry.get("project"):
                row.notes.append("project was chosen under the previous license; verify with 'antcde app sync reconnect'")
        elif license_source != "default":
            return stop("needs decision",
                        f"license differs: dev-settings {_short(current_license)}, {license_source} "
                        f"{_short(target_license)}; add \"override\": [\"license\"]")
    if not final_license:
        row.notes.append("license empty")

    # --- app-id ---
    target_app_id = store_app.id if store_app else ""
    store = entry.get("store")
    if not isinstance(store, dict):
        store = entry["store"] = {}
    current_app_id = store.get("app-id") or ""
    if not current_app_id and target_app_id:
        store["app-id"] = target_app_id
        row.changes.append(f"app-id ← {_short(target_app_id)}")
    elif current_app_id and target_app_id and current_app_id != target_app_id:
        return stop("needs decision", f"existing app-id {_short(current_app_id)} differs from {_short(target_app_id)}")
    elif current_app_id and not target_app_id and match.level == "decided":
        row.notes.append("decision says not linked, existing app-id kept")
    store.setdefault("app-id", "")
    row.app_id = store["app-id"]

    # --- project (Sandbox rule) ---
    current_project = entry.get("project") or ""
    if not current_project:
        if final_license and final_license == env_dec.default_license and env_dec.default_project:
            entry["project"] = env_dec.default_project
            row.changes.append(f"project ← {_short(env_dec.default_project)} (default)")
        else:
            entry.setdefault("project", "")
            row.notes.append("project empty")
    row.license = entry.get("license") or ""
    row.project = entry.get("project") or ""

    if new_entry:
        # Same key order `antcde init` writes; existing entries keep theirs.
        ordered = {k: entry[k] for k in ("license", "project", "store") if k in entry}
        ordered.update({k: v for k, v in entry.items() if k not in ordered})
        envs[env] = ordered

    # --- top-level metadata, only where missing ---
    defaults = _top_level_defaults(local, store_app)
    for key, value in defaults.items():
        if settings.get(key) in (None, ""):
            settings[key] = value
            if not creating:
                row.changes.append(f"{key} ← {value!r}")

    if creating:
        settings.setdefault("categories", [])  # filled on the first deploy (store category uuids)
        row.action = "create"
    elif row.overrides:
        row.action = "change"
    elif row.changes:
        row.action = "fill"
    if row.action in WRITE_ACTIONS:
        row.new_settings = settings
    return row


# --- Writing ---

@dataclass
class JsonFormat:
    newline: str = "\n"
    indent: int = 4
    trailing_newline: bool = True
    ensure_ascii: bool = False


NEW_FILE_FORMAT = JsonFormat()


def detect_format(text: str) -> JsonFormat:
    indent = 4
    for line in text.splitlines()[1:]:
        stripped = line.lstrip(" ")
        if stripped and len(stripped) != len(line):
            indent = len(line) - len(stripped)
            break
    return JsonFormat(
        newline="\r\n" if "\r\n" in text else "\n",
        indent=indent,
        trailing_newline=text.endswith("\n"),
        ensure_ascii="\\u" in text,
    )


def render_json(data: dict, fmt: JsonFormat) -> str:
    out = json.dumps(data, indent=fmt.indent, ensure_ascii=fmt.ensure_ascii)
    if fmt.newline != "\n":
        out = out.replace("\n", fmt.newline)
    return out + (fmt.newline if fmt.trailing_newline else "")


def write_json_preserving(path: Path, data: dict, original_text: Optional[str]) -> None:
    """Write data, keeping the original file's line endings, indent and final newline."""
    fmt = detect_format(original_text) if original_text is not None else NEW_FILE_FORMAT
    content = render_json(data, fmt)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".dev-settings.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def apply_changes(rows: List[Row]) -> int:
    """
    Write every planned file. Rows for the same app (several envs) are merged
    into one write, starting from the file as it is on disk now.
    """
    by_app: Dict[Path, List[Row]] = defaultdict(list)
    for row in rows:
        if row.action in WRITE_ACTIONS and row.local is not None:
            by_app[row.local.settings_path].append(row)

    written = 0
    for path, app_rows in by_app.items():
        local = app_rows[0].local
        merged = deepcopy(local.settings) if local.settings is not None else None
        for row in app_rows:
            if merged is None:
                merged = deepcopy(row.new_settings)
                continue
            merged["environments"][row.env] = row.new_settings["environments"][row.env]
            for key, value in row.new_settings.items():
                if key != "environments" and merged.get(key) in (None, ""):
                    merged[key] = value
        write_json_preserving(path, merged, local.settings_text)
        written += 1
    return written


# --- Output ---

ACTION_STYLE = {
    "create": "green", "fill": "green", "change": "yellow",
    "needs decision": "magenta", "skip": "dim", "error": "red", "keep": "dim",
}


def render_table(rows: List[Row], license_names: Dict[str, str], show_env: bool) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    table.add_column("App", style="cyan", no_wrap=True)
    if show_env:
        table.add_column("Env")
    table.add_column("Action")
    table.add_column("Match")
    table.add_column("App-id")
    table.add_column("License")
    table.add_column("Project")
    table.add_column("Note")
    for row in rows:
        style = ACTION_STYLE.get(row.action, "")
        cells = [row.app]
        if show_env:
            cells.append(row.env)
        cells += [
            f"[{style}]{row.action}[/{style}]",
            row.match,
            row.app_id[:8] if row.app_id else "—",
            license_names.get(row.license, row.license[:8]) if row.license else "—",
            row.project[:8] if row.project else "—",
            "; ".join(row.changes + row.notes),
        ]
        table.add_row(*cells)
    return table


def summarize(rows: List[Row]) -> str:
    counts = Counter(row.action for row in rows)
    order = ["create", "fill", "change", "needs decision", "skip", "error", "keep"]
    return ", ".join(f"{counts[a]} {a}" for a in order if counts[a])


# --- Command ---

def _resolve_envs(env: Optional[str]) -> Tuple[List[str], bool]:
    if env is None:
        return [get_current_environment()], False
    if env == "all":
        return list(ENVIRONMENTS), True
    return [require_known_environment(env)], False


@antcde_command(examples=[
    "antcde app link --env all",
    "antcde app link --map decisions.json --write",
])
def link(
    query: str = typer.Argument(None, help="Filter apps by name (fuzzy). Omit for all apps."),
    env: str = typer.Option(None, "--env", "-e", help="Environment to link, or 'all'. Defaults to the active environment."),
    map_file: Optional[Path] = typer.Option(None, "--map", help="Decision file (JSON) with per-app decisions and defaults"),
    write: bool = typer.Option(False, "--write", help="Write dev-settings.json files. Without it this is a dry run."),
):
    """Link local apps to their App Store apps and create or complete dev-settings.json."""
    envs, show_env = _resolve_envs(env)

    decisions: Dict[str, EnvDecisions] = {}
    if map_file is not None:
        try:
            decisions = load_decisions(map_file)
        except DecisionError as e:
            raise ConfigError(f"Decision file: {e}", code="bad_map", details={"file": str(map_file)})

    apps = select_apps(query, "link", "app-config.json")
    candidates = [a for a in apps if (a["path"] / "app-config.json").is_file()]
    skipped_dirs = sorted(a["name"] for a in apps if a not in candidates)
    if not candidates:
        what = f"matching '{query}' " if query else ""
        raise ConfigError(f"No apps {what}with app-config.json found", code="app_not_found",
                          hint="run from an app directory (MCP: pass cwd) or a checkout with several apps")
    locals_ = [load_local_app(a) for a in candidates]

    clients = resolve_clients(envs)
    rows: List[Row] = []
    problems: List[str] = []
    license_names: Dict[str, str] = {}

    for current_env in envs:
        client = clients.get(current_env)
        if client is None:
            problems.append(f"{current_env}: no token → antcde auth token add --env {current_env}")
            continue
        env_dec = decisions.get(current_env, EnvDecisions())
        with console.status(f"Reading {current_env} app store..."):
            try:
                licenses = list_licenses(client)
            except Exception as e:
                problems.append(f"{current_env}: could not list licenses: {e}")
                continue
            license_names.update({lid: name for lid, name in licenses})
            index, errors = build_store_index(make_client(client), licenses)
        problems += [f"{current_env}: {e}" for e in errors]

        matches = {}
        for local in locals_:
            matches[local.name] = match_app(local, current_env, index, env_dec.apps.get(local.name))
        flag_double_claims(matches)
        for local in locals_:
            rows.append(plan_changes(local, current_env, matches[local.name],
                                     env_dec.apps.get(local.name), env_dec))

        if query is None:
            known = {local.name for local in locals_}
            unknown = sorted(set(env_dec.apps) - known)
            if unknown:
                problems.append(f"{current_env}: decision file names unknown folder(s): {', '.join(unknown)}")

    rows.sort(key=lambda r: (r.app, r.env))
    if rows:
        console.print(render_table(rows, license_names, show_env))
        console.print(f"  {summarize(rows)}")

    overrides = [(r, o) for r in rows for o in r.overrides]
    if overrides:
        console.print("\n[yellow]Overrides (existing values replaced via decision file):[/yellow]")
        for row, (key, old, new) in overrides:
            old_name = license_names.get(old, old)
            new_name = license_names.get(new, new)
            console.print(f"  [yellow]![/yellow] {row.app} {escape(f'[{row.env}]')} {key}: {old_name} ({old[:8]}) → {new_name} ({new[:8]})")

    for problem in problems:
        console.print(f"  [yellow]![/yellow] {problem}")
    if skipped_dirs:
        console.print(f"  [dim]skipped (no app-config.json): {', '.join(skipped_dirs)}[/dim]")

    if write:
        written = apply_changes(rows)
        console.print(f"\n[bold green]{written} file{'s' if written != 1 else ''} written.[/bold green]")
    elif any(r.action in WRITE_ACTIONS for r in rows):
        console.print("\n[dim]Dry run: nothing written. Re-run with --write to apply.[/dim]")
