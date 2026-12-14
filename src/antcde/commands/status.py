"""
Show what is deployed where: per local app × environment, the local version,
the latest version uploaded to the app store, the active version per release
channel, and the install count.

Read-only. Uses only existing App Store GET endpoints; every failure is scoped
to the cell (or field) it happened in, so one bad token or stale app-id never
hides the rest of the overview.
"""

import contextvars
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl

import typer
from rich import box
from rich.table import Table

from antcde.logging_config import get_logger, get_console
from antcde.api import context as api_context
from antcde.api.client import AntClient, connect
from antcde.auth.environments import ENVIRONMENTS
from antcde.commands.auth import get_current_environment
from antcde.commands.app_finder import select_apps
from antcde.core.errors import AuthError, AntcdeError, ConfigError, NetworkError, UsageError
from antcde.core.context import current
from antcde.core.meta import antcde_command
from antcde.core.output import emit

logger = get_logger(__name__)
console = get_console()

REQUEST_TIMEOUT = (10, 10)
MAX_WORKERS = 8
DASH = "—"

# Errors after which further calls for the same cell are pointless.
FATAL_KINDS = {"unauthorized", "not_found", "unreachable"}


# --- Data model ---

@dataclass
class LocalVersions:
    package: Optional[str] = None
    app_config: Optional[str] = None

    @property
    def effective(self) -> Optional[str]:
        """What a deploy would upload: the store reads app-config.json from the ZIP."""
        return self.app_config or self.package


@dataclass
class Target:
    app: str
    path: Path
    env: str
    license_id: Optional[str] = None
    app_id: Optional[str] = None
    local: LocalVersions = field(default_factory=LocalVersions)
    skip_reason: Optional[str] = None


@dataclass
class Channel:
    name: str
    version: Optional[str]
    is_default: bool = False


@dataclass
class CellResult:
    target: Target
    latest: Optional[str] = None
    channels: Optional[List[Channel]] = None
    installs: Optional[int] = None
    errors: Dict[str, str] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    env_problem: Optional[str] = None
    license_name: Optional[str] = None


@dataclass
class FetchError:
    kind: str  # unauthorized | forbidden | not_found | unreachable | invalid | error
    status: Optional[int] = None


# --- Local state ---

def _read_json(path: Path) -> Optional[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read_local_versions(app_path: Path) -> LocalVersions:
    """Read versions from package.json and app-config.json; missing files are fine."""
    pkg = _read_json(app_path / "package.json") or {}
    app_config = _read_json(app_path / "app-config.json") or {}
    return LocalVersions(package=pkg.get("version"), app_config=app_config.get("version"))


def build_targets(apps: List[Dict], envs: List[str], explicit_env: bool) -> List[Target]:
    """
    Expand apps into one Target per configured environment.

    With an explicit single env, an unconfigured env still yields a row (so the
    user sees why nothing shows); with --env all it is simply omitted.
    """
    targets = []
    for app in apps:
        path = app["path"]
        local = read_local_versions(path)
        settings = _read_json(path / "dev" / "dev-settings.json")

        def target(env, **kwargs):
            return Target(app=app["name"], path=path, env=env, local=local, **kwargs)

        if settings is None:
            targets.append(target(envs[0] if explicit_env else DASH, skip_reason="invalid dev-settings.json"))
            continue

        environments = settings.get("environments")
        if not isinstance(environments, dict):
            # Flat legacy format: the app-id belongs to an unknown environment,
            # so querying any env would only produce misleading 404s.
            targets.append(target(envs[0] if explicit_env else DASH, skip_reason="legacy dev-settings (no environments)"))
            continue

        for env in envs:
            env_settings = environments.get(env)
            if not isinstance(env_settings, dict):
                if explicit_env:
                    targets.append(target(env, skip_reason="not configured"))
                continue
            license_id = env_settings.get("license") or None
            store = env_settings.get("store")
            app_id = (store.get("app-id") if isinstance(store, dict) else None) or None
            skip = None
            if not license_id:
                skip = "no license"
            elif not app_id:
                skip = "not deployed"
            targets.append(target(env, license_id=license_id, app_id=app_id, skip_reason=skip))
    return targets


# --- Store API ---

class StoreClient:
    """App Store GETs for one environment that report failures as values, not exceptions."""

    def __init__(self, client: AntClient):
        self.client = client

    def get(self, path: str, license_id: str) -> Tuple[Optional[object], Optional[FetchError]]:
        path, _, query = path.partition("?")
        try:
            response = self.client.request("GET", f"store{path}", params=dict(parse_qsl(query)) or None,
                                           license_id=license_id, timeout=REQUEST_TIMEOUT)
        except NetworkError as e:
            logger.debug(f"GET store{path} failed: {e.message}")
            return None, FetchError("unreachable")
        except AntcdeError as e:
            logger.debug(f"GET store{path} -> {e.status}: {e.message}")
            if e.status == 401:
                return None, FetchError("unauthorized", 401)
            if e.status == 403:
                return None, FetchError("forbidden", 403)
            if e.status == 404:
                return None, FetchError("not_found", 404)
            return None, FetchError("error", e.status)
        if response.data is None:
            return None, FetchError("invalid", response.status)
        return response.data, None


def _error_label(err: FetchError, not_found: str = "not found") -> str:
    if err.kind == "unauthorized":
        return "token expired"
    if err.kind == "forbidden":
        return "no access"
    if err.kind == "not_found":
        return not_found
    if err.kind == "unreachable":
        return "unreachable"
    if err.kind == "invalid":
        return "invalid response"
    return f"error {err.status}" if err.status else "error"


def _env_problem(err: FetchError, env: str) -> Optional[str]:
    if err.kind == "unauthorized":
        return f"token rejected (expired?) → antcde auth token add --env {env}"
    if err.kind == "unreachable":
        return f"store unreachable ({ENVIRONMENTS[env]['app_store_url']})"
    return None


def _items(payload) -> list:
    """Accept both a bare JSON array and a {"data": [...]} envelope."""
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError("expected a list")
    return items


def parse_latest(payload) -> Optional[str]:
    versions = [i["version"] for i in _items(payload) if isinstance(i, dict) and i.get("version")]
    if not versions:
        return None
    semver = [v for v in versions if parse_version(v)]
    return max(semver, key=parse_version) if semver else versions[0]


def parse_channels(payload) -> List[Channel]:
    channels = []
    for item in _items(payload):
        active = item.get("active_version") or {}
        channels.append(Channel(
            name=item.get("name") or "?",
            version=active.get("version") if isinstance(active, dict) else None,
            is_default=bool(item.get("is_default")),
        ))
    return channels


def parse_installs(payload) -> int:
    return int(payload["data"]["total_install_count"])


def fetch_cell(client: StoreClient, target: Target, installs: bool = True) -> CellResult:
    """Run the GETs for one app × env. Never raises for API problems."""
    result = CellResult(target=target)
    app = f"/apps/{target.app_id}"

    calls = [("store", f"{app}/versions", parse_latest, "latest"),
             ("channels", f"{app}/release-channels", parse_channels, "channels")]
    if installs:
        calls.append(("installs", f"{app}/impact-analysis", parse_installs, "installs"))

    for field_name, path, parse, attr in calls:
        payload, err = client.get(path, target.license_id)
        if err is None:
            try:
                setattr(result, attr, parse(payload))
                continue
            except (KeyError, TypeError, ValueError):
                result.errors[field_name] = "invalid response"
                continue
        not_found = "not on store (stale app-id?)" if field_name == "store" else "not found"
        result.errors[field_name] = _error_label(err, not_found)
        result.env_problem = result.env_problem or _env_problem(err, target.env)
        if err.kind in FATAL_KINDS and (field_name == "store" or err.kind != "not_found"):
            break

    result.notes = drift_notes(result)
    return result


# --- Drift detection ---

def parse_version(version: Optional[str]) -> Optional[Tuple[int, int, int]]:
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", version or "")
    return tuple(int(p) for p in match.groups()) if match else None


def drift_notes(result: CellResult) -> List[str]:
    notes = []
    local = result.target.local
    if local.package and local.app_config and local.package != local.app_config:
        notes.append("pkg/app-config mismatch")

    local_v, latest_v = parse_version(local.effective), parse_version(result.latest)
    if local_v and latest_v:
        if local_v > latest_v:
            notes.append("local ahead")
        elif local_v < latest_v:
            notes.append("store ahead")

    if latest_v and result.channels is not None:
        active = [v for v in (parse_version(c.version) for c in result.channels) if v]
        if not active or latest_v > max(active):
            notes.append("unreleased")
    return notes


# --- Orchestration ---

def resolve_clients(envs: List[str]) -> Dict[str, Optional[AntClient]]:
    """A client per environment; None where the profile has no token. Patched in tests."""
    clients = {}
    for env in envs:
        try:
            clients[env] = connect(env)
        except AuthError as e:
            if e.code != "auth_missing":
                raise
            clients[env] = None
    return clients


def list_licenses(client: AntClient) -> List[Tuple[str, str]]:
    """(id, name) of every license the client's token can see. Patched in tests."""
    return [(lic.get("id"), lic.get("name")) for lic in api_context.licenses(client)]


def license_names(targets: List[Target], clients: Dict[str, Optional[AntClient]],
                  lookup=None) -> Dict[str, Dict[str, str]]:
    """
    License id → name per environment, one lookup per environment that has a
    client and at least one target with a license. A failed lookup yields {} so
    the table falls back to short ids.
    """
    lookup = lookup if lookup is not None else list_licenses
    names = {}
    for env in sorted({t.env for t in targets if t.license_id and clients.get(t.env)}):
        try:
            names[env] = dict(lookup(clients[env]))
        except Exception as e:
            logger.debug(f"Could not list licenses for {env}: {e}")
            names[env] = {}
    return names


def _local_only(result: CellResult) -> CellResult:
    """A cell that made no API calls still reports local-only drift."""
    result.notes = drift_notes(result)
    return result


def collect(targets: List[Target], clients: Dict[str, Optional[AntClient]], installs: bool = True,
            license_lookup=None) -> List[CellResult]:
    """Fetch all cells concurrently; skipped targets and missing tokens make no calls."""
    names = license_names(targets, clients, license_lookup)
    stores: Dict[str, StoreClient] = {}
    results: List[Optional[CellResult]] = [None] * len(targets)
    jobs = []

    for i, target in enumerate(targets):
        if target.skip_reason:
            results[i] = _local_only(CellResult(target=target))
            continue
        client = clients.get(target.env)
        if client is None:
            results[i] = _local_only(CellResult(
                target=target,
                errors={"store": "no token"},
                env_problem=f"no token → antcde auth token add --env {target.env}",
            ))
            continue
        if target.env not in stores:
            stores[target.env] = StoreClient(client)
        jobs.append((i, stores[target.env], target))

    if jobs:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            # Each job runs in a copy of this context, so the run context (audit, guard) carries over.
            futures = {i: pool.submit(contextvars.copy_context().run, fetch_cell, client, target, installs)
                       for i, client, target in jobs}
            for i, future in futures.items():
                results[i] = future.result()

    for result in results:
        result.license_name = names.get(result.target.env, {}).get(result.target.license_id)
    return results


# --- Output ---

def _format_channels(result: CellResult) -> str:
    if "channels" in result.errors:
        return f"[red]{result.errors['channels']}[/red]"
    if result.channels is None:
        return DASH
    if not result.channels:
        return "[dim]no channels[/dim]"
    return " · ".join(
        f"{c.name}{'*' if c.is_default else ''} {c.version or DASH}" for c in result.channels
    )


def _format_field(result: CellResult, name: str, value) -> str:
    if name in result.errors:
        return f"[red]{result.errors[name]}[/red]"
    return DASH if value is None else str(value)


def _format_license(result: CellResult) -> str:
    """Publisher license name, or a short id when the name is unknown."""
    license_id = result.target.license_id
    if not license_id:
        return DASH
    return result.license_name or f"{license_id[:8]}…"


def render_table(results: List[CellResult], show_env: bool) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    table.add_column("App", style="cyan", no_wrap=True)
    if show_env:
        table.add_column("Env")
    table.add_column("License")
    table.add_column("Local")
    table.add_column("Store")
    table.add_column("Channels")
    table.add_column("Inst", justify="right")
    table.add_column("Note")

    for r in results:
        t = r.target
        notes = [f"[dim]{t.skip_reason}[/dim]"] if t.skip_reason else []
        notes += [f"[yellow]{n}[/yellow]" for n in r.notes]
        row = [t.app]
        if show_env:
            row.append(t.env)
        row += [
            _format_license(r),
            t.local.effective or DASH,
            _format_field(r, "store", r.latest),
            _format_channels(r),
            _format_field(r, "installs", r.installs),
            ", ".join(notes),
        ]
        table.add_row(*row)
    return table


def env_problems(results: List[CellResult]) -> Dict[str, str]:
    problems = {}
    for r in results:
        if r.env_problem and r.target.env not in problems:
            problems[r.target.env] = r.env_problem
    return problems


def to_json(results: List[CellResult]) -> dict:
    rows = []
    for r in results:
        t = r.target
        rows.append({
            "app": t.app,
            "path": str(t.path),
            "env": t.env,
            "license_id": t.license_id,
            "license_name": r.license_name,
            "app_id": t.app_id,
            "local": {**asdict(t.local), "effective": t.local.effective},
            "latest": r.latest,
            "channels": [asdict(c) for c in r.channels] if r.channels is not None else None,
            "installs": r.installs,
            "skipped": t.skip_reason,
            "errors": r.errors,
            "notes": r.notes,
        })
    return {"results": rows, "problems": env_problems(results)}


# --- App selection ---

def _select_apps(query: Optional[str]) -> Tuple[List[Dict], int]:
    """
    Return (apps with dev-settings, number of directories skipped for lacking one).

    Multi-app checkout: every discovered app, filtered by query. Otherwise the
    app in the current directory.
    """
    apps = select_apps(query, "status", "dev/dev-settings.json")

    with_settings = [a for a in apps if (a["path"] / "dev" / "dev-settings.json").is_file()]
    if not with_settings:
        what = f"matching '{query}' " if query else ""
        raise ConfigError(f"No apps {what}with dev/dev-settings.json found", code="app_not_found",
                          hint="run from an app directory (MCP: pass cwd) or a checkout; "
                               "antcde init or antcde app link creates dev-settings.json")
    return with_settings, len(apps) - len(with_settings)


# --- Command ---

@antcde_command(examples=[
    "antcde app status --json",
    "antcde app status planner --env all --json",
])
def status(
    query: str = typer.Argument(None, help="Filter apps by name (fuzzy). Omit for all apps."),
    env: str = typer.Option(None, "--env", "-e", help="Environment to show, or 'all'. Defaults to the current environment."),
    no_installs: bool = typer.Option(False, "--no-installs", help="Skip install counts (impact-analysis)"),
):
    """Show local vs. store versions, release channels and installs per app × environment."""
    if env is None:
        envs, explicit = [get_current_environment()], True
    elif env == "all":
        envs, explicit = list(ENVIRONMENTS), False
    elif env in ENVIRONMENTS:
        envs, explicit = [env], True
    else:
        raise UsageError(f"Unknown environment '{env}'", code="unknown_env",
                         hint=f"use one of: {', '.join(ENVIRONMENTS)}, all")

    apps, skipped_dirs = _select_apps(query)
    targets = build_targets(apps, envs, explicit)
    clients = resolve_clients(sorted({t.env for t in targets if not t.skip_reason}))

    if current().json:
        results = collect(targets, clients, installs=not no_installs)
        emit(to_json(results))
        return

    with console.status("Querying app store..."):
        results = collect(targets, clients, installs=not no_installs)

    if not results:
        console.print(f"[yellow]No app has an environment configured among: {', '.join(envs)}[/yellow]")
        return

    console.print(render_table(results, show_env=not explicit))
    for problem_env, problem in env_problems(results).items():
        console.print(f"  [yellow]![/yellow] {problem_env}: {problem}")
    if skipped_dirs:
        console.print(f"  [dim]{skipped_dirs} director{'y' if skipped_dirs == 1 else 'ies'} without dev/dev-settings.json skipped[/dim]")
