"""
Where antcde keeps its files, per OS.

$XDG_STATE_HOME/antcde when set (tests, and Linux users who set it); otherwise
the platform's own place via platformdirs:

    Linux    ~/.local/state/antcde
    macOS    ~/Library/Application Support/antcde
    Windows  %LOCALAPPDATA%\\antcde

Tokens and the profile index live in the OS keyring, not here.
"""

import os
from pathlib import Path

import platformdirs

APP_NAME = "antcde"


def _state_dir(name: str) -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    if base:
        return Path(base) / name
    return Path(platformdirs.user_state_dir(name, appauthor=False))


def state_dir() -> Path:
    """Audit log and lock files."""
    return _state_dir(APP_NAME)


def config_dir() -> Path:
    """User configuration (none yet; config.toml is planned)."""
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / APP_NAME
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False))
