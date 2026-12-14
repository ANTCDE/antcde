"""Known ANT environments.

Only production is built in. Other environments (a test or staging API, an
on-premises install) are added per user with `antcde env add NAME --url URL`
and kept in environments.json in the antcde config directory.
"""

import json
import re
from pathlib import Path
from typing import Dict
from urllib.parse import urlparse

BUILTIN: Dict[str, Dict[str, str]] = {
    "production": {
        "base_url": "https://api.antcde.io",
        "app_store_url": "https://api.antcde.io",
    },
}

# Environments that no longer exist. Referring to one gets a "retired" message
# instead of a bare "unknown"; a token still stored for one is left untouched.
RETIRED_ENVIRONMENTS = ("demo",)

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

# The live table: built-in plus user-added. Mutated in place by load(), so
# modules that imported it see changes.
ENVIRONMENTS: Dict[str, Dict[str, str]] = {}


def custom_file() -> Path:
    from antcde.core.paths import config_dir

    return config_dir() / "environments.json"


def _read_custom() -> Dict[str, Dict[str, str]]:
    try:
        data = json.loads(custom_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    if isinstance(data, dict):
        for name, cfg in data.items():
            if (isinstance(cfg, dict) and NAME_RE.match(str(name)) and name not in BUILTIN
                    and isinstance(cfg.get("base_url"), str) and valid_url(cfg["base_url"])):
                url = cfg["base_url"].rstrip("/")
                store = cfg.get("app_store_url")
                out[name] = {"base_url": url,
                             "app_store_url": store.rstrip("/") if isinstance(store, str) and valid_url(store) else url}
    return out


def load() -> Dict[str, Dict[str, str]]:
    ENVIRONMENTS.clear()
    ENVIRONMENTS.update(BUILTIN)
    ENVIRONMENTS.update(_read_custom())
    return ENVIRONMENTS


def custom() -> Dict[str, Dict[str, str]]:
    return {k: v for k, v in ENVIRONMENTS.items() if k not in BUILTIN}


def valid_url(url: str) -> bool:
    p = urlparse(url)
    if p.scheme == "https" and p.hostname:
        return not p.query and not p.fragment and not p.username
    # Plain http only for a local development API.
    return p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1") and not p.username


def save_custom(envs: Dict[str, Dict[str, str]]) -> None:
    path = custom_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(envs, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    load()


def available() -> str:
    return ", ".join(ENVIRONMENTS)


def retired_note(env: str) -> str:
    """Suffix for error messages when env is a retired environment."""
    return f" ('{env}' has been retired)" if env in RETIRED_ENVIRONMENTS else ""


load()
