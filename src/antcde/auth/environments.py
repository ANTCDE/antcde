"""Known ANT environments."""

from typing import Dict

ENVIRONMENTS: Dict[str, Dict[str, str]] = {
    "production": {
        "base_url": "https://api.antcde.io",
        "app_store_url": "https://api.antcde.io",
    },
    "alpha": {
        "base_url": "https://api.alpha.antcde.io",
        "app_store_url": "https://api.alpha.antcde.io",
    },
    "accept": {
        "base_url": "https://api.accept.antcde.io",
        "app_store_url": "https://api.accept.antcde.io",
    },
}

# Environments that no longer exist. Referring to one gets a "retired" message
# instead of a bare "unknown"; a token still stored for one is left untouched.
RETIRED_ENVIRONMENTS = ("demo",)


def available() -> str:
    return ", ".join(ENVIRONMENTS)


def retired_note(env: str) -> str:
    """Suffix for error messages when env is a retired environment."""
    return f" ('{env}' has been retired)" if env in RETIRED_ENVIRONMENTS else ""
