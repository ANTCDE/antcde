import typer
import json
import os
import subprocess
import re
import shutil
from importlib import resources
from typing import Optional

from antcde.api import context as api_context
from antcde.api.client import connect
from antcde.commands.auth import get_current_environment
from antcde.core.context import current
from antcde.core.errors import AntcdeError, ConfigError
from antcde.core.meta import antcde_command
from antcde.core.output import emit, subprocess_stdout
from antcde.core.prompts import choose


@antcde_command(long_running=True, examples=[
    'antcde app create "Site diary" --license <license-id> --project <project-id>',
    'antcde app create "Site diary" --license <license-id> --no-project-required',
])
def create_app(
    title: str = typer.Argument(None, help="App title. If omitted, interactive mode is used."),
    project_required: bool = typer.Option(True, "--project-required/--no-project-required", help="Whether a project context is required"),
    license_id: Optional[str] = typer.Option(None, "--license", help="License id for dev-settings.json"),
    project_id: Optional[str] = typer.Option(None, "--project", help="Project id for dev-settings.json"),
):
    """
    Create a new app with boilerplate from template.

    When title is provided, creates the app non-interactively (license/project come from
    --license/--project, or can be configured later in dev-settings.json).
    When title is omitted, runs in interactive mode with license/project selection.
    """
    interactive = title is None
    if interactive and not current().interactive:
        raise ConfigError("App title missing", code="input_required",
                          hint="pass the title: antcde app create \"My App\" [--license ID --project ID]")

    if interactive:
        client = connect()

        # Select license
        if not license_id:
            licenses = api_context.licenses(client)
            if not licenses:
                raise ConfigError("No licenses found for this token", code="not_found")
            license_id = choose("Select license", [(lic["id"], lic.get("name") or lic["id"]) for lic in licenses],
                                flag="--license", what="license")

        # Select project within the license
        if not project_id:
            projects = api_context.projects(client, license_id)
            if not projects:
                raise ConfigError("No projects found in this license", code="not_found")
            project_id = choose("Select project", [(proj["id"], proj.get("name") or proj["id"]) for proj in projects],
                                flag="--project", what="project")

        title = typer.prompt("App title")
        project_required = typer.confirm("Is project required?", default=True)

    # Sanitize folder name
    folder_name = "ca_" + re.sub(r"[^\w\-_]", "-", title.lower())

    # Create folder and clone
    if os.path.exists(folder_name):
        raise ConfigError(f"Folder {folder_name} already exists", code="exists",
                          hint="pick another title or remove the folder")

    typer.echo(f"Cloning template into {folder_name}...")
    try:
        subprocess.run(
            [
                "git",
                "clone",
                "https://github.com/ANTCDE/vue-template.git",
                folder_name,
            ],
            check=True,
            stdout=subprocess_stdout(),
        )
    except subprocess.CalledProcessError as e:
        raise AntcdeError(f"Failed to clone the template repository (git exit code {e.returncode})",
                        code="clone_failed", hint="check network access to github.com/ANTCDE/vue-template")
    except FileNotFoundError:
        raise ConfigError("git not found; install git to create an app from the template", code="missing_tool")

    # Always remove the template's .git folder
    git_folder = os.path.join(folder_name, ".git")
    if os.path.exists(git_folder):
        try:
            shutil.rmtree(git_folder)
        except Exception as e:
            typer.echo(f"Warning: Could not remove .git folder: {e}")

    # Get current environment
    current_env = get_current_environment()

    # Create dev-settings.json in the folder
    dev_settings_path = os.path.join(folder_name, "dev", "dev-settings.json")
    os.makedirs(os.path.dirname(dev_settings_path), exist_ok=True)

    dev_settings = {
        "environments": {
            current_env: {
                "license": license_id or "",
                "project": project_id or "",
                "store": {"app-id": ""},
            }
        },
        "title": title,
        "icon": "mdi-plus",
        "color": "#06D6A0",
        "project-required": project_required,
        "categories": [],
    }

    with open(dev_settings_path, "w") as f:
        json.dump(dev_settings, f, indent=4)

    # Copy the bundled ai-instructions into the new app's dev folder.
    # Resolved from package data, so this works from an installed wheel too.
    ai_instructions_dst = os.path.join(folder_name, "dev", "ai-instructions")
    try:
        with resources.as_file(
            resources.files("antcde") / "ai_instructions"
        ) as ai_instructions_src:
            shutil.copytree(ai_instructions_src, ai_instructions_dst)
        typer.echo("Copied AI instructions to dev folder.")
    except Exception as e:
        typer.echo(f"Warning: Could not copy AI instructions: {e}")

    # A CLAUDE.md that tells AI to use antcde (unless the template brought one).
    claude_md = os.path.join(folder_name, "CLAUDE.md")
    if not os.path.exists(claude_md):
        snippet = (resources.files("antcde") / "ai_instructions" / "claude-md-snippet.md").read_text(encoding="utf-8")
        with open(claude_md, "w", encoding="utf-8") as f:
            f.write(f"# {title}\n\n{snippet}")

    def human():
        typer.echo(f"Created app in {folder_name}")
        typer.echo(f"Run: cd {folder_name}")

    emit({"path": os.path.abspath(folder_name), "settings": dev_settings}, human=human)
