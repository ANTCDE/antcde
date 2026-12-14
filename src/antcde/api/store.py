"""
App Store endpoints.

Contracts (ant-backend, Store module):
- POST store/apps needs category_ids (1-2 assignable uuids) and an icon or
  image; admin rights on the X-License-ID license. project_required is
  ignored; supported_scopes ("project"/"license") replaces it.
- POST store/apps/{app}/versions is multipart: field `build` with a file
  name ending in .zip, plus release_notes unless the zip's root CHANGELOG.md
  has an entry for the version. The response is the app; the new version is
  in data.versions[]. A duplicate version is a 400/422 whose message says
  "Version X already exists for this app".
"""

import hashlib
import io
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from antcde.api.client import AntClient, ApiResponse, items

VERSION_EXISTS = re.compile(r"already exists for this app", re.IGNORECASE)


def unwrap(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        return data["data"]
    return data if isinstance(data, dict) else {}


def categories(client: AntClient, license_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Categories an app can be filed under (`assignable=1`)."""
    return [c for c in items(client.get("store/app-categories", params={"assignable": 1}, license_id=license_id))
            if isinstance(c, dict)]


def create_app(client: AntClient, license_id: str, payload: Dict[str, Any]) -> ApiResponse:
    return client.request("POST", "store/apps", json=payload, license_id=license_id)


def build_key(app_id: str, zip_bytes: bytes) -> str:
    """Idempotency key: stable for the same build, new for any other build."""
    return f"antcde-{app_id}-{hashlib.sha256(zip_bytes).hexdigest()[:40]}"


def upload_version(client: AntClient, app_id: str, zip_path: Path, *, license_id: Optional[str],
                   release_notes: Optional[str]) -> ApiResponse:
    data = zip_path.read_bytes()
    name = zip_path.name if zip_path.name.lower().endswith(".zip") else f"{zip_path.name}.zip"
    form = {"release_notes": release_notes} if release_notes else None
    return client.request(
        "POST", f"store/apps/{app_id}/versions",
        files={"build": (name, io.BytesIO(data), "application/zip")},
        data=form,
        license_id=license_id,
        idempotency_key=build_key(app_id, data),
        describe={"build": {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()},
                  "release_notes": release_notes},
    )


def find_version(app: Dict[str, Any], version: str) -> Optional[Dict[str, Any]]:
    """The uploaded version in the app returned by upload_version."""
    for entry in app.get("versions") or []:
        if isinstance(entry, dict) and entry.get("version") == version:
            return entry
    return None


def is_version_conflict(error) -> bool:
    if getattr(error, "status", None) not in (400, 422):
        return False
    texts = [error.message] + [m for msgs in ((error.details or {}).get("errors") or {}).values()
                               for m in (msgs if isinstance(msgs, list) else [msgs])]
    return any(VERSION_EXISTS.search(str(t)) for t in texts)
