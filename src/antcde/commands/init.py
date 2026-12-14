"""
Initialize dev/dev-settings.json for the app in the current directory.
"""

import json
import os
from typing import Optional

import typer

from antcde.api import context as api_context
from antcde.api.client import connect
from antcde.commands.auth import get_current_environment
from antcde.core.context import current
from antcde.core.errors import ConfigError
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.core.prompts import choose, confirm, text


@antcde_command(examples=[
    'antcde init --license <license-id> --project <project-id> --title "Site diary"',
])
def init(
    license_id: Optional[str] = typer.Option(None, "--license", help="License id (skips the license prompt)"),
    project_id: Optional[str] = typer.Option(None, "--project", help="Project id (skips the project prompt)"),
    title: Optional[str] = typer.Option(None, "--title", help="App title (skips the title prompt)"),
    project_required: Optional[bool] = typer.Option(
        None, "--project-required/--no-project-required", help="Whether the app needs a project context"
    ),
):
    """
    Initialize dev-settings.json with boilerplate configuration.
    """
    # Check if dev-settings.json already exists
    dev_settings_path = "./dev/dev-settings.json"
    if os.path.exists(dev_settings_path):
        if not confirm("dev-settings.json already exists. Overwrite?", write=False):
            typer.echo("Aborted.")
            return

    current_env = get_current_environment()
    client = connect()

    # 1. Select license
    if not license_id:
        licenses = api_context.licenses(client)
        if not licenses:
            raise ConfigError("No licenses found for this token", code="not_found")
        license_id = choose("Select license", [(lic["id"], lic.get("name") or lic["id"]) for lic in licenses],
                            flag="--license", what="license")

    # 2. Select project within the license
    if not project_id:
        projects = api_context.projects(client, license_id)
        if not projects:
            raise ConfigError("No projects found in this license", code="not_found",
                              hint="create one in ANT, or pass --project")
        project_id = choose("Select project", [(proj["id"], proj.get("name") or proj["id"]) for proj in projects],
                            flag="--project", what="project")

    # 3. Name of app (title)
    if not title:
        title = text("App title", flag="--title")

    # 4. Project-required
    if project_required is None:
        project_required = typer.confirm("Is project required?", default=True) if current().interactive else True

    # Create boilerplate
    dev_settings = {
        "environments": {
            current_env: {
                "license": license_id,
                "project": project_id,
                "store": {"app-id": ""},
            }
        },
        "title": title,
        "icon": "mdi-plus",
        "color": "#06D6A0",
        "project-required": project_required,
        "categories": [],
    }

    os.makedirs("./dev", exist_ok=True)
    with open(dev_settings_path, "w") as f:
        json.dump(dev_settings, f, indent=4)

    emit({"path": dev_settings_path, "settings": dev_settings},
         human=lambda: typer.echo(f"Created {dev_settings_path}"))
