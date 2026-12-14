"""
Append-only audit log of every HTTP attempt antcde makes.

One JSON line per attempt in audit.jsonl in antcde's state directory
(core/paths.py; Linux ~/.local/state/antcde/): who (profile), what (method, path, query), outcome
(status, requestId, ok/error/refused/dry-run) and timing. Never bodies,
never headers. Rotated to audit.jsonl.1 at 10 MB. Writing it is best
effort: a full disk must not break a deploy.
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from antcde.core.paths import state_dir

MAX_BYTES = 10 * 1024 * 1024
FILENAME = "audit.jsonl"

logger = logging.getLogger(__name__)


def log_path() -> Path:
    return state_dir() / FILENAME


def record(entry: Dict[str, Any]) -> None:
    line = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "pid": os.getpid(), **entry}
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            os.replace(path, path.with_name(FILENAME + ".1"))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except OSError as e:
        logger.debug(f"audit log not written: {e}")
