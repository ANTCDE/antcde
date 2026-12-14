"""
Connect the app in the current directory to a license and project in the
active environment (dev/dev-settings.json -> environments.<env>).
"""

import json
from pathlib import Path
from typing import Optional

import typer

from antcde.api import context as api_context
from antcde.api.client import connect
from antcde.commands.auth import get_current_environment
from antcde.core.errors import AntcdeError, ConfigError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import choose, confirm
from antcde.exceptions import FileNotFoundError
from antcde.logging_config import get_logger

logger = get_logger(__name__)


@antcde_command(examples=[
    "antcde app connect --license <license-id> --project <project-id>",
    "antcde app connect --profile alpha/default --license <license-id> --project <project-id> --json",
])
def app_connect(
    license_id: Optional[str] = typer.Option(None, "--license", help="License id (skips the license prompt)"),
    project_id: Optional[str] = typer.Option(None, "--project", help="Project id (skips the project prompt)"),
):
    """
    Connect the app to a license and project in the active environment.
    """
    # Load existing dev-settings.json
    dev_settings_path = Path("./dev/dev-settings.json")
    if not dev_settings_path.exists():
        raise FileNotFoundError(
            f"Dev settings file not found: {dev_settings_path}. Run 'antcde app create' first.",
            str(dev_settings_path),
        )
    try:
        dev_settings = json.loads(dev_settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"Invalid JSON in dev settings file: {e}", code="config")

    current_env = get_current_environment()
    client = connect()

    # Show current configuration
    env_settings = dev_settings.get("environments", {}).get(current_env, {})
    typer.echo(f"Current environment: {current_env}", err=True)
    typer.echo(f"Current license ID: {env_settings.get('license') or 'Not set'}", err=True)
    typer.echo(f"Current project ID: {env_settings.get('project') or 'Not set'}", err=True)

    # 1. Select new license
    licenses = {lic["id"]: lic for lic in api_context.licenses(client)}
    if not licenses:
        raise ConfigError("No licenses found for this token", code="not_found")
    if license_id:
        if license_id not in licenses:
            raise ConfigError(f"License {license_id} is not one of yours", code="not_found", hint="antcde license ls")
    else:
        license_id = choose("Select new license", [(lid, lic.get("name") or lid) for lid, lic in licenses.items()],
                            flag="--license", what="license")
    license_name = licenses[license_id].get("name") or license_id

    # 2. Select new project within the license
    projects = {proj["id"]: proj for proj in api_context.projects(client, license_id)}
    if not projects:
        raise ConfigError(f"No projects found for license '{license_name}'", code="not_found")
    if project_id:
        if project_id not in projects:
            raise ConfigError(f"Project {project_id} is not in license '{license_name}'", code="not_found",
                              hint=f"antcde project ls --license {license_id}")
    else:
        project_id = choose(f"Select new project for license '{license_name}'",
                            [(pid, proj.get("name") or pid) for pid, proj in projects.items()],
                            flag="--project", what="project")
    project_name = projects[project_id].get("name") or project_id

    # 3. Confirm the changes
    typer.echo(f"\nSelected license: {license_name}", err=True)
    typer.echo(f"Selected project: {project_name} ({project_id})", err=True)
    if not confirm("\nDo you want to update the dev-settings.json with these changes?", default=False, write=False):
        typer.echo("Operation cancelled.")
        return

    # 4. Update dev-settings.json
    env_entry = dev_settings.setdefault("environments", {}).setdefault(current_env, {})
    env_entry.setdefault("store", {"app-id": ""})
    env_entry["license"] = license_id
    env_entry["project"] = project_id
    dev_settings_path.write_text(json.dumps(dev_settings, indent=4), encoding="utf-8")
    logger.info("Updated dev-settings.json with new license and project")

    # 5. Validate the new connection
    validated = True
    try:
        api_context.project(client, project_id, license_id)
    except AntcdeError as e:
        validated = False
        logger.warning(f"⚠ Could not validate the connection to the new project: {e.message}")

    def human():
        if validated:
            typer.echo(f"✓ Connected to license '{license_name}' and project '{project_name}'")
        else:
            typer.echo("⚠ dev-settings.json was updated, but verify the connection manually.")

    emit({"env": current_env, "license": {"id": license_id, "name": license_name},
          "project": {"id": project_id, "name": project_name}, "validated": validated}, human=human)
