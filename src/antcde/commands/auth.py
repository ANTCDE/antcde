"""
Environment and token helpers for the existing commands.

The logic lives in antcde.auth (environments, profiles); this module
keeps the names the commands import, resolved per invocation from the
RunContext instead of module globals. `token store|validate` remain as
hidden aliases of `auth token add|validate`.
"""

from typing import Optional, Tuple

import typer

from antcde.auth import profiles
from antcde.auth.environments import ENVIRONMENTS, RETIRED_ENVIRONMENTS, available, retired_note
from antcde.auth.profiles import ANTCDE_ENV_VAR, CURRENT_PROFILE_USERNAME, SERVICE_NAME
from antcde.core.context import current
from antcde.core.meta import antcde_command
from antcde.exceptions import ConfigError
from antcde.logging_config import get_logger

__all__ = [
    "ENVIRONMENTS", "RETIRED_ENVIRONMENTS", "SERVICE_NAME", "CURRENT_PROFILE_USERNAME", "ANTCDE_ENV_VAR",
    "available", "retired_note",
]

logger = get_logger(__name__)


def _env_config(env: str) -> dict:
    try:
        return ENVIRONMENTS[env]
    except KeyError:
        raise ConfigError(f"Unknown environment: {env}{retired_note(env)}. Available: {available()}")


def require_known_environment(env: str) -> str:
    """Config error (exit 2) if env is not a known environment."""
    return profiles.check_env(env)


def resolve_environment() -> Tuple[str, str]:
    """
    The active environment and where it came from.

    --profile env/label > --env > ANTCDE_PROFILE > ANTCDE_ENV > stored (keyring).
    Never guesses: nothing selected, an unknown value or an unreadable
    keyring is an error, because a wrong guess sends a deploy to the wrong
    environment.
    """
    return profiles.resolve_env(current())


def get_current_environment() -> str:
    return resolve_environment()[0]


def set_current_environment(env: str):
    """Store env as the active environment (keeps the label only if it belongs to env)."""
    profiles.set_active_env(env)
    logger.info(f"Switched to environment: {env}")


def get_environment_config(env: str = None) -> dict:
    if env is None:
        env = get_current_environment()
    return _env_config(env)


def get_api_token(env: str = None) -> str:
    """
    The token of the resolved profile (for env, when given).

    Raises:
        AuthError: no token stored for the profile, or the keyring is unreadable.
    """
    return profiles.resolve(current(), env).token()


def has_token(env: str) -> Optional[bool]:
    """Whether a default token is stored for env, without validating it; None if the keyring fails."""
    return profiles.has_token(env)


def get_dev_settings(dev_settings: dict, current_env: str) -> dict:
    """
    Extract license, project, and store settings from dev-settings.json.

    Supports two formats:
    - Flat: { "license": "...", "project": "...", "store": {...} }
    - Nested: { "environments": { "<env>": { "license": "...", "project": "..." } }, "store": {...} }

    Returns a flat dict with keys: license, project, store, project_required.
    """
    # Try nested format first (created by create.py)
    env_config = dev_settings.get("environments", {}).get(current_env, {})
    if env_config:
        return {
            "license": env_config.get("license"),
            "project": env_config.get("project"),
            "store": env_config.get("store", dev_settings.get("store", {})),
            "project_required": dev_settings.get("project-required", True),
        }

    # Fall back to flat format (created by init.py)
    return {
        "license": dev_settings.get("license"),
        "project": dev_settings.get("project"),
        "store": dev_settings.get("store", {}),
        "project_required": dev_settings.get("project-required", True),
    }


# --- Hidden aliases (one release) ---

@antcde_command(mcp=False, alias_of="auth token add")
def store_token(
    env: Optional[str] = typer.Option(None, "--env", help="Environment to store the token for. Defaults to the active environment."),
):
    """Deprecated: use 'antcde auth token add'."""
    from antcde.commands.auth_cmd import token_add

    typer.echo("→ 'antcde token store' is replaced by 'antcde auth token add'", err=True)
    token_add(env=env, writes=None, use_stdin=False, no_validate=False)


@antcde_command(alias_of="auth token validate")
def validate_token(
    env: Optional[str] = typer.Option(None, "--env", help="Environment to validate the token for. Defaults to the active environment."),
):
    """Deprecated: use 'antcde auth token validate'."""
    from antcde.commands.auth_cmd import token_validate

    typer.echo("→ 'antcde token validate' is replaced by 'antcde auth token validate'", err=True)
    token_validate(profile=None, env=env)
