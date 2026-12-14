"""
antcde's environment variables.

    ANTCDE_ENV, ANTCDE_PROFILE, ANTCDE_TOKEN, ANTCDE_NONINTERACTIVE,
    ANTCDE_APPS_ROOT, ANTCDE_APP_DIRS, ANTCDE_APP_ROOTS
"""

import os
from typing import Optional

PREFIX = "ANTCDE_"


def source(name: str) -> Optional[str]:
    """`name` when that variable is set, else None (callers report where a value came from)."""
    return name if name in os.environ else None


def get(name: str, default: str = "") -> str:
    """The value of `name`, else `default`."""
    return os.environ.get(name, default)
