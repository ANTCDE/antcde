"""Who am I, which licenses and projects can I see."""

from typing import Any, Dict, List, Optional

from antcde.api.client import AntClient, items


def user(client: AntClient) -> Dict[str, Any]:
    """`GET users`: the token's user. Never with X-License-ID: a foreign license makes it fail."""
    data = client.get("users")
    return data.get("data", data) if isinstance(data, dict) and isinstance(data.get("data"), dict) else (data or {})


def licenses(client: AntClient) -> List[Dict[str, Any]]:
    return [lic for lic in items(client.get("licenses")) if isinstance(lic, dict)]


def projects(client: AntClient, license_id: str) -> List[Dict[str, Any]]:
    return [p for p in items(client.get(f"licenses/{license_id}/projects", license_id=license_id))
            if isinstance(p, dict)]


def project(client: AntClient, project_id: str, license_id: Optional[str] = None) -> Dict[str, Any]:
    data = client.get(f"projects/{project_id}", license_id=license_id)
    return data.get("data", data) if isinstance(data, dict) and isinstance(data.get("data"), dict) else (data or {})
