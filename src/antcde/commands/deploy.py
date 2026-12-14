"""
Deploy an ANT application to the app store.

Creates the store app on the first deploy (no app-id in dev-settings.json for
the profile's environment) and uploads a new version every time. Supports
fuzzy app search to deploy from any directory, or runs in the current
directory if no query is given.

The uploaded version is not put in a release channel; that is `app release`
(phase 2) or the store UI.
"""

import json
import os
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import typer
from rich.panel import Panel
from rich.table import Table

from antcde.api import store as api_store
from antcde.api.client import connect
from antcde.api.tables import COLUMN_TYPES
from antcde.commands.app_finder import (
    discover_apps,
    find_platform_root,
    install_dependencies,
    no_root_error,
    pnpm,
    pnpm_missing,
    NoPlatformRoot,
    print_app_list,
    resolve_app,
    source_label,
)
from antcde.commands.link import write_json_preserving
from antcde.core.context import current
from antcde.core.errors import ApiError, AntcdeError, ChoiceRequired, ConfigError, WriteRefused
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import confirm
from antcde.logging_config import get_console, get_logger

logger = get_logger(__name__)
console = get_console()

FORBIDDEN_EXTENSIONS = {".php", ".phar", ".sh", ".bash", ".exe", ".bat"}
VALID_COLUMN_TYPES = COLUMN_TYPES
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
LARGE_BUILD_BYTES = 90 * 1024 * 1024
SCOPES = ("project", "license")
AVAILABILITY = ("always_available", "request_access", "private")

# CHANGELOG.md headings the store recognises as a version entry (simplified from
# ant-backend's ChangelogEntryExtractor: `### v1.2.0`, `## [1.2.0] - date`, ...).
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_VERSION_HEADING = re.compile(
    r"^\[?(?:(?:version|release\s+notes)\s*\(?\s*)?v?(?P<version>\d+\.\d+(?:\.\d+)?(?:-[0-9a-z.-]+)?)"
    r"\]?(?:\([^)]*\))?\)?(?:\s*(?:[-–—:]\s*.*|\(.*\)))?$", re.IGNORECASE)


# --- Validation ---

def _validate_app_structure(app_path: Path):
    """Validate the app structure before building. Returns (errors, warnings)."""
    errors = []
    warnings = []

    dev_settings_path = app_path / "dev" / "dev-settings.json"
    if not dev_settings_path.exists():
        errors.append("dev/dev-settings.json not found. Run 'antcde init' first.")
    else:
        try:
            dev_settings = json.loads(dev_settings_path.read_text(encoding="utf-8"))
            if not dev_settings.get("title"):
                errors.append("dev-settings.json: 'title' is missing or empty")
            if not dev_settings.get("icon"):
                errors.append("dev-settings.json: 'icon' is missing or empty (the store requires an icon)")
            if not dev_settings.get("color"):
                warnings.append("dev-settings.json: 'color' is missing or empty")
            if "project-required" not in dev_settings and "supported-scopes" not in dev_settings:
                warnings.append("dev-settings.json: neither 'supported-scopes' nor 'project-required' is set "
                                "(defaults to project scope)")
        except json.JSONDecodeError as e:
            errors.append(f"dev-settings.json: invalid JSON — {e}")

    pkg_path = app_path / "package.json"
    if not pkg_path.exists():
        errors.append("package.json not found.")
    else:
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
            version = pkg.get("version", "")
            if not SEMVER.match(version):
                errors.append(f"package.json: invalid version format '{version}' (expected X.Y.Z)")
            if "build" not in pkg.get("scripts", {}):
                errors.append("package.json: no 'build' script defined")
        except json.JSONDecodeError as e:
            errors.append(f"package.json: invalid JSON — {e}")

    app_config_path = app_path / "app-config.json"
    if not app_config_path.exists():
        warnings.append("app-config.json not found (should be included in build output)")
    else:
        try:
            app_config = json.loads(app_config_path.read_text(encoding="utf-8"))
            if "version" not in app_config:
                errors.append("app-config.json: 'version' field is required")
            elif not SEMVER.match(app_config.get("version", "")):
                errors.append(f"app-config.json: invalid version '{app_config.get('version')}'")
            if "tables" not in app_config:
                errors.append("app-config.json: 'tables' field is required")
            else:
                for i, table in enumerate(app_config["tables"]):
                    tname = table.get("name", f"<unnamed table {i}>")
                    if not table.get("name"):
                        errors.append(f"app-config.json: table {i} has no 'name'")
                    for col in table.get("columns", []):
                        col_type = col.get("type", "")
                        if col_type and col_type not in VALID_COLUMN_TYPES:
                            errors.append(
                                f"app-config.json: table '{tname}' column '{col.get('name', '?')}' "
                                f"has invalid type '{col_type}'"
                            )
        except json.JSONDecodeError as e:
            errors.append(f"app-config.json: invalid JSON — {e}")

    if not (app_path / "index.html").exists():
        warnings.append("index.html not found in project root (must be in build output)")

    return errors, warnings


def resolve_build_zip(app_path: Path) -> Path:
    """
    Locate the ZIP produced by `pnpm build`.

    There is no fixed filename: each app names its own archive in its
    `zip` package.json script (collab-app-form-builder.zip, notices.zip, ...).
    Resolution order, most explicit first:

      1. app-config.json -> store.build — the contract the old publish.ts used
      2. dev-settings.json -> build     — explicit per-app override
      3. the single *.zip in dist/      — for apps that declare neither

    Raises ConfigError with an actionable message if it cannot be resolved.
    """
    for config_name, keys in (
        ("app-config.json", ("store", "build")),
        ("dev/dev-settings.json", ("build",)),
    ):
        config_path = app_path / config_name
        if not config_path.is_file():
            continue
        try:
            value = json.loads(config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue  # structural validation reports this separately
        for key in keys:
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(key)
        if isinstance(value, str) and value.strip():
            declared = (app_path / value).resolve()
            if not declared.is_file():
                raise ConfigError(f"{config_name} declares build '{value}', but that file does not exist after the build",
                                  code="build_missing")
            return declared

    dist_dir = app_path / "dist"
    if not dist_dir.is_dir():
        raise ConfigError("No dist/ directory found after the build", code="build_missing")

    zips = sorted(p for p in dist_dir.glob("*.zip") if p.is_file())
    if len(zips) == 1:
        return zips[0]
    if not zips:
        raise ConfigError("No .zip found in dist/ after the build", code="build_missing",
                          hint="the app's build script must produce a ZIP (most apps use a 'zip' script with bestzip)")
    raise ConfigError(f"Multiple .zip files in dist/: {', '.join(p.name for p in zips)}", code="build_ambiguous",
                      hint='declare the one to upload in app-config.json: "store": {"build": "./dist/my-app.zip"}')


def changelog_has_entry(markdown: str, version: str) -> bool:
    """Whether CHANGELOG.md has exactly one non-empty entry for version, as the store requires."""
    def norm(value: str) -> Optional[str]:
        m = re.match(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(-[0-9a-z.-]+)?", value.strip(), re.IGNORECASE)
        return f"{int(m[1])}.{int(m[2])}.{int(m[3] or 0)}{(m[4] or '').lower()}" if m else None

    target = norm(version)
    lines = markdown.replace("\r\n", "\n").split("\n")
    headings = []
    for i, line in enumerate(lines):
        h = _HEADING.match(line)
        if h:
            v = _VERSION_HEADING.match(h.group(2) or "")
            headings.append((i, len(h.group(1)), norm(v.group("version")) if v else None))
    matches = [h for h in headings if target and h[2] == target]
    if len(matches) != 1:
        return False
    start, level, _ = matches[0]
    end = next((i for i, lvl, v in headings if i > start and (v is not None or lvl < level)), len(lines))
    body = "\n".join(lines[start + 1:end]).strip().strip("-*_ \n")
    return bool(body)


def _validate_build_output(zip_path: Path):
    """Validate the build output ZIP. Returns (errors, warnings, info)."""
    errors = []
    warnings = []
    info = {}

    if not zip_path.exists():
        errors.append(f"{zip_path.name} not found after build")
        return errors, warnings, info

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            info["file_count"] = len(names)
            size = zip_path.stat().st_size
            info["size_kb"] = round(size / 1024, 1)
            if size >= LARGE_BUILD_BYTES:
                warnings.append(f"build is {size / 1024 / 1024:.0f} MB; uploads near 100 MB are likely to be rejected")

            if "index.html" not in names:
                errors.append("ZIP missing required file: index.html")
            if "app-config.json" not in names:
                errors.append("ZIP missing required file: app-config.json")
            else:
                try:
                    with zf.open("app-config.json") as acf:
                        app_config = json.load(acf)
                    info["app_version"] = app_config.get("version", "?")
                    info["table_count"] = len(app_config.get("tables", []))
                except (json.JSONDecodeError, Exception) as e:
                    errors.append(f"app-config.json in ZIP is invalid: {e}")
            if "CHANGELOG.md" in names and info.get("app_version"):
                text = zf.read("CHANGELOG.md").decode("utf-8", "replace")
                info["changelog_entry"] = changelog_has_entry(text, info["app_version"])

            forbidden = [n for n in names if os.path.splitext(n)[1].lower() in FORBIDDEN_EXTENSIONS]
            if forbidden:
                errors.append(f"ZIP contains forbidden file types: {', '.join(forbidden)}")
    except zipfile.BadZipFile:
        errors.append(f"{zip_path.name} is not a valid ZIP file")

    return errors, warnings, info


def _print_validation_results(errors, warnings, title="Validation") -> bool:
    """Print validation results. Returns True if there are errors."""
    if not errors and not warnings:
        console.print(f"  [green]✓[/green] {title}: all checks passed")
        return False
    for w in warnings:
        console.print(f"  [yellow]![/yellow] {w}")
    for e in errors:
        console.print(f"  [red]✗[/red] {e}")
    return len(errors) > 0


# --- Version management ---

def _get_version(app_path: Path) -> str:
    """Get current version from package.json."""
    pkg = json.loads((app_path / "package.json").read_text(encoding="utf-8"))
    return pkg.get("version", "1.0.0")


def _compute_new_version(current_version: str, bump_type: str) -> str:
    """Compute new version string from current version and bump type."""
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", current_version)
    if not match:
        raise ConfigError(f"Invalid version format: {current_version}. Expected X.Y.Z")

    release, major, minor = map(int, match.groups())
    if bump_type == "major":
        major += 1
        minor = 0
    else:  # minor (default)
        minor += 1

    return f"{release}.{major}.{minor}"


def _bump_version(app_path: Path, bump_type: str = "minor") -> str:
    """Bump version in both package.json and app-config.json. Returns new version string."""
    pkg_path = app_path / "package.json"
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    old = pkg.get("version", "1.0.0")
    new_version = _compute_new_version(old, bump_type)

    pkg["version"] = new_version
    pkg_path.write_text(json.dumps(pkg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    console.print(f"  package.json: {old} → [bold]{new_version}[/bold]")

    app_config_path = app_path / "app-config.json"
    if app_config_path.exists():
        app_config = json.loads(app_config_path.read_text(encoding="utf-8"))
        old_config_version = app_config.get("version", old)
        app_config["version"] = new_version
        app_config_path.write_text(json.dumps(app_config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        console.print(f"  app-config.json: {old_config_version} → [bold]{new_version}[/bold]")
    else:
        console.print("  [yellow]app-config.json not found, skipped[/yellow]")

    return new_version


# --- Build ---

def _build_app(app_path: Path) -> None:
    """Build the app with pnpm build."""
    console.print("  Building with pnpm build...")
    try:
        subprocess.run(pnpm("build"), cwd=app_path, check=True, capture_output=True, text=True)
        console.print("  [green]✓[/green] Build completed")
    except FileNotFoundError:
        raise pnpm_missing()
    except subprocess.CalledProcessError as e:
        console.print(f"[red]Build failed:[/red]\n{e.stderr}")
        raise AntcdeError("pnpm build failed", code="build_failed", details={"stderr": (e.stderr or "")[-4000:]})


# --- Store metadata from dev-settings ---

def _scopes(dev_settings: Dict[str, Any]) -> List[str]:
    scopes = dev_settings.get("supported-scopes")
    if scopes is None:
        return ["project"] if dev_settings.get("project-required", True) else ["license"]
    if not isinstance(scopes, list) or not scopes or any(s not in SCOPES for s in scopes):
        raise ConfigError(f"dev-settings.json: 'supported-scopes' must be a non-empty list of {', '.join(SCOPES)}")
    return scopes


def _categories(client, dev_settings: Dict[str, Any], flags: List[str], license_id: str,
                settings_path: Path, settings_text: str) -> List[str]:
    """category_ids for a new store app: --category, dev-settings, or a choice (written back)."""
    chosen = list(flags) or list(dev_settings.get("categories") or [])
    if chosen:
        if not 1 <= len(chosen) <= 2 or not all(isinstance(c, str) and UUID.match(c) for c in chosen):
            raise ConfigError("Categories must be 1-2 category uuids", code="config",
                              hint="see the choices: antcde api GET store/app-categories --query assignable=1")
        return chosen
    available = api_store.categories(client, license_id)
    options = [(c.get("id"), c.get("name") or c.get("id")) for c in available if c.get("id")]
    if not current().interactive:
        raise ChoiceRequired(
            "A new store app needs 1-2 categories",
            hint='pass --category UUID (repeatable), or set "categories": ["<uuid>"] in dev/dev-settings.json',
            details={"flag": "--category", "choices": [{"value": v, "label": label} for v, label in options]},
        )
    for i, (_, label) in enumerate(options, 1):
        typer.echo(f"{i}. {label}", err=True)
    answer = typer.prompt("Category number(s), comma-separated (1-2)")
    try:
        chosen = [options[int(x.strip()) - 1][0] for x in answer.split(",") if x.strip()]
    except (ValueError, IndexError):
        raise ConfigError("Invalid category choice")
    if not 1 <= len(chosen) <= 2:
        raise ConfigError("Choose one or two categories")
    dev_settings["categories"] = chosen
    write_json_preserving(settings_path, dev_settings, settings_text)
    console.print("  [green]✓[/green] Saved categories to dev-settings.json")
    return chosen


def _release_notes(text: Optional[str], file: Optional[Path]) -> Optional[str]:
    if text and file:
        raise ConfigError("Use --release-notes or --release-notes-file, not both", code="usage")
    if file:
        try:
            return file.read_text(encoding="utf-8").strip() or None
        except OSError as e:
            raise ConfigError(f"Cannot read {file}: {e}")
    return text.strip() if text and text.strip() else None


def _print_deploy_summary(dev_settings, profile_name, env_settings, version, build_info, is_new: bool):
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column(style="dim")
    table.add_column()
    table.add_row("App", dev_settings.get("title", "?"))
    table.add_row("Action", "[green]New store app + version[/green]" if is_new else "New version")
    table.add_row("Version", version)
    table.add_row("Profile", profile_name)
    table.add_row("License", (env_settings.get("license") or "?")[:8] + "...")
    if not is_new:
        table.add_row("App ID", (env_settings.get("store", {}).get("app-id") or "?")[:8] + "...")
    if build_info:
        table.add_row("Build size", f"{build_info.get('size_kb', '?')} KB")
        table.add_row("Files in ZIP", str(build_info.get("file_count", "?")))
        if build_info.get("table_count", 0) > 0:
            table.add_row("Tables", str(build_info["table_count"]))
    console.print(Panel(table, title="Deploy Summary", border_style="blue"))


def _select_app(query: Optional[str]) -> Tuple[Path, str, str]:
    if query:
        selected = resolve_app(query, command_name="deploy")
        if selected is None:
            raise ConfigError(f"No app selected for '{query}'", code="not_found", hint="antcde app deploy --list")
        return selected["path"], selected["name"], source_label(selected["source"])
    app_path = Path.cwd().resolve()
    if not (app_path / "dev" / "dev-settings.json").exists():
        raise ConfigError("No dev/dev-settings.json found in current directory", code="file_not_found",
                          hint="run from an app directory, or pass an app name: antcde app deploy <app-name>")
    return app_path, app_path.name, "current directory"


# --- Main command ---

@antcde_command(writes=True, long_running=True, examples=[
    "antcde app deploy --profile alpha/default --dry-run --json",
    'antcde app deploy planner --release-notes "Fix totals" --yes --json',
    "antcde app deploy --category <category-uuid> --dry-run --json",
])
def deploy(
    query: str = typer.Argument(None, help="App name or partial match (fuzzy search). Omit to use current directory."),
    increase_version: bool = typer.Option(False, "--iv", help="Bump version before deploying (minor by default)"),
    major: bool = typer.Option(False, "--major", help="Bump major version instead of minor (use with --iv)"),
    install: bool = typer.Option(False, "--install", "-i", help="Run pnpm install before building"),
    list_all: bool = typer.Option(False, "--list", "-l", help="List all available apps"),
    category: Optional[List[str]] = typer.Option(None, "--category", help="Store category uuid for a new app (repeatable, 1-2)"),
    release_notes: Optional[str] = typer.Option(None, "--release-notes", help="Release notes for this version"),
    release_notes_file: Optional[Path] = typer.Option(None, "--release-notes-file", help="File with release notes"),
    bump_on_conflict: bool = typer.Option(False, "--bump-on-conflict", help="If the version exists, bump minor, rebuild and retry"),
):
    """
    Build and deploy an app to the store: creates the store app on the first
    deploy, then uploads a new version (not yet released to a channel).
    """
    run = current()

    if list_all:
        try:
            root = find_platform_root()
        except NoPlatformRoot:
            raise no_root_error("deploy")
        apps = discover_apps(root)
        emit({"apps": [{"name": a["name"], "path": str(a["path"]), "source": a["source"]} for a in apps]},
             human=lambda: print_app_list(apps))
        return

    app_path, app_name, label = _select_app(query)
    console.print(f"\n[bold]Deploying [cyan]{app_name}[/cyan][/bold]  [dim]({label})[/dim]")

    # --- Pre-flight checks ---
    console.print("\n[bold]Pre-flight checks[/bold]")
    errors, warnings = _validate_app_structure(app_path)
    if _print_validation_results(errors, warnings, "App structure"):
        raise ConfigError("Pre-flight checks failed", code="preflight", details={"errors": {"app": errors}})

    settings_path = app_path / "dev" / "dev-settings.json"
    settings_text = settings_path.read_bytes().decode("utf-8")
    dev_settings = json.loads(settings_text)

    client = connect()
    profile = client.profile
    env = profile.env
    env_settings = (dev_settings.get("environments") or {}).get(env) or {}
    license_id = env_settings.get("license") or None
    app_id = (env_settings.get("store") or {}).get("app-id") or None
    is_new = not app_id
    if is_new and not license_id:
        raise ConfigError(f"dev-settings.json has no license for {env}; a new store app needs one",
                          hint="antcde app connect --license ID --project ID")
    notes = _release_notes(release_notes, release_notes_file)
    scopes = _scopes(dev_settings)
    categories = _categories(client, dev_settings, category or [], license_id, settings_path, settings_text) \
        if is_new else None
    needs_consent = not run.dry_run and not profile.writes_allowed
    if needs_consent and not run.yes and not run.interactive:
        raise WriteRefused(f"Deploying {app_name} to {profile.name} uploads to the store",
                           hint="pass --yes to deploy, or --dry-run to check everything without uploading")

    console.print(f"  [green]✓[/green] Profile: {profile.name}")
    console.print(f"  [green]✓[/green] Mode: {'[green]new store app[/green]' if is_new else 'new version'}")

    if install:
        install_dependencies(app_path)

    if increase_version:
        if run.dry_run:
            console.print("  [dim]--dry-run: version not bumped[/dim]")
        else:
            console.print("\n[bold]Version[/bold]")
            _bump_version(app_path, "major" if major else "minor")

    created = False
    while True:
        console.print("\n[bold]Build[/bold]")
        _build_app(app_path)
        zip_path = resolve_build_zip(app_path)
        console.print("\n[bold]Validate build[/bold]")
        console.print(f"  [dim]Artifact: {zip_path.name}[/dim]")
        build_errors, build_warnings, build_info = _validate_build_output(zip_path)
        if not notes and not build_info.get("changelog_entry"):
            build_errors.append(f"release notes missing: pass --release-notes/--release-notes-file, or add a "
                                f"'### v{build_info.get('app_version', '?')}' entry to CHANGELOG.md in the build")
        if _print_validation_results(build_errors, build_warnings, "Build output"):
            raise ConfigError("Build output validation failed", code="preflight",
                              details={"errors": {"build": build_errors}})
        version = build_info.get("app_version") or _get_version(app_path)

        console.print()
        _print_deploy_summary(dev_settings, profile.name, env_settings, version, build_info, is_new and not created)
        if needs_consent and not confirm(f"Deploy {app_name} v{version} to {profile.name}?", default=True):
            console.print("  Deploy cancelled.")
            return

        console.print("\n[bold]Deploy[/bold]")
        if is_new and not created:
            payload = {
                "title": dev_settings.get("title"),
                "icon": dev_settings.get("icon"),
                "color": dev_settings.get("color"),
                "category_ids": categories,
                "supported_scopes": scopes,
            }
            for key, field in (("tagline", "tagline"), ("availability", "availability")):
                if dev_settings.get(key):
                    payload[field] = dev_settings[key]
            response = api_store.create_app(client, license_id, payload)
            created = True
            if response.dry_run:
                app_id = "<new app>"
            else:
                app_id = api_store.unwrap(response.data).get("id")
                if not app_id:
                    raise ApiError("The store did not return an app id", code="invalid_response")
                env_entry = dev_settings.setdefault("environments", {}).setdefault(env, {})
                env_entry.setdefault("store", {})["app-id"] = app_id
                write_json_preserving(settings_path, dev_settings, settings_text)
                settings_text = settings_path.read_bytes().decode("utf-8")
                console.print(f"  [green]✓[/green] Store app created (id: {app_id[:8]}...), saved to dev-settings.json")

        try:
            response = api_store.upload_version(client, app_id, zip_path, license_id=license_id, release_notes=notes)
        except AntcdeError as e:
            if not api_store.is_version_conflict(e):
                raise
            console.print(f"\n  [yellow]Version {version} already exists on the store.[/yellow]")
            if run.dry_run or not (bump_on_conflict or (run.interactive and confirm(
                    "  Bump minor version and try again?", write=False))):
                raise ApiError(f"Version {version} already exists for this app", code="version_exists",
                               status=e.status, request_id=e.request_id,
                               hint="bump the version (--iv), or pass --bump-on-conflict")
            _bump_version(app_path, "minor")
            continue
        break

    result = {
        "appId": None if response.dry_run else app_id,
        "version": version,
        "versionId": None,
        "environment": env,
        "profile": profile.name,
        "created": created,
        "released": False,
        "dryRun": run.dry_run,
    }
    if response.dry_run:
        result["planned"] = client.planned
    else:
        uploaded = api_store.find_version(api_store.unwrap(response.data), version)
        result["versionId"] = uploaded.get("id") if uploaded else None
    hint = "the version is not in a release channel yet; release it in the store (antcde app release follows in phase 2)"
    result["hint"] = hint

    def human():
        if run.dry_run:
            console.print("\n[bold blue]DRY RUN — nothing was sent. Planned requests:[/bold blue]")
            for planned in client.planned:
                console.print(f"  {planned['method']} {planned['url']}")
        else:
            console.print(f"\n[bold green]Deploy complete![/bold green] {app_name} v{version} → {profile.name}")
            console.print(f"  [dim]{hint}[/dim]")

    emit(result, human=human)
