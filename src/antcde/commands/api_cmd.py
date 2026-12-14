"""
`antcde api METHOD PATH`: an authenticated request to the ANT API, like `gh api`.

For everything that has no command of its own yet, including the internal
Store routes. The token stays inside antcde: the path is relative to the
profile's API (/api/2.0/), other hosts are refused, writes need --yes (or a
writes: allow profile), --dry-run shows a write without sending it, and
every call is audited.

--form/--file send multipart/form-data (file uploads), streamed from disk;
--body sends JSON. The two cannot be combined.
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import typer

from antcde.api.client import connect
from antcde.api.multipart import MultipartBody
from antcde.commands.auth import get_dev_settings
from antcde.core.errors import ConfigError, UsageError
from antcde.core.meta import antcde_command
from antcde.core.output import dumps, emit

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
INCLUDED_HEADERS = ("Content-Type", "Location", "Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining")


def _query(pairs: List[str]) -> Optional[Dict[str, Any]]:
    """k=v pairs; a repeated key becomes a list (sent as k=a&k=b)."""
    params: Dict[str, Any] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise UsageError(f"--query expects key=value, got '{pair}'")
        if key in params:
            params[key] = (params[key] if isinstance(params[key], list) else [params[key]]) + [value]
        else:
            params[key] = value
    return params or None


def _body(value: Optional[str]) -> Any:
    """--body '<json>', @file or - (stdin), parsed as JSON."""
    if value is None:
        return None
    if value == "-":
        text = sys.stdin.read()
    elif value.startswith("@"):
        try:
            text = Path(value[1:]).read_text(encoding="utf-8")
        except OSError as e:
            raise ConfigError(f"Cannot read body file {value[1:]}: {e}")
    else:
        text = value
    try:
        return json.loads(text)
    except ValueError as e:
        raise UsageError(f"--body is not valid JSON: {e}")


def _pairs(option: str, pairs: List[str], example: str) -> List[Tuple[str, str]]:
    """key=value pairs, in order; a key may repeat (e.g. files[] for several files)."""
    result = []
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise UsageError(f"{option} expects key=value, got '{pair}'", hint=f"e.g. {option} {example}")
        result.append((key, value))
    return result


def _multipart(method: str, form: List[str], files: List[str]) -> MultipartBody:
    """--form name=value and --file field=@path (the @ is optional) as one multipart body."""
    if method not in ("POST", "PUT", "PATCH"):
        raise UsageError(f"--form/--file need POST, PUT or PATCH, not {method}")
    uploads = []
    for field, path in _pairs("--file", files, "'files[]=@demo.pdf'"):
        path = path[1:] if path.startswith("@") else path
        if not path:
            raise UsageError(f"--file {field}= has no path", hint="e.g. --file 'files[]=@demo.pdf'")
        uploads.append((field, path))
    return MultipartBody(_pairs("--form", form, "folder=maps"), uploads)


def _dev_context(env: str) -> Dict[str, Optional[str]]:
    path = Path("dev") / "dev-settings.json"
    try:
        settings = get_dev_settings(json.loads(path.read_text(encoding="utf-8")), env)
    except OSError:
        raise ConfigError("--dev-context needs dev/dev-settings.json in the current directory", code="file_not_found")
    except ValueError as e:
        raise ConfigError(f"Invalid JSON in {path}: {e}")
    return {"license": settings.get("license") or None, "project": settings.get("project") or None}


def _is_json(response) -> bool:
    content_type = (response.headers.get("Content-Type") or "").lower()
    return "json" in content_type or (not content_type and response.data is not None)


@antcde_command(writes=True, examples=[
    "antcde api GET licenses --json",
    "antcde api GET licenses/<license-id>/tables --license <license-id> --json",
    "antcde api POST tables/query --license <license-id> --body @query.json --json",
    "antcde api POST licenses/<license-id>/reseller/starter-kits/<kit-id>/seed/assets --form folder=maps --file 'files[]=@plan.pdf' --dry-run --json",
])
def api(
    method: str = typer.Argument(..., help="HTTP method: GET, POST, PUT, PATCH or DELETE"),
    path: str = typer.Argument(..., help="Path relative to /api/2.0/ (e.g. licenses), or /api/... for routes outside it"),
    license_id: Optional[str] = typer.Option(None, "--license", help="Send X-License-ID"),
    project_id: Optional[str] = typer.Option(None, "--project", help="Send X-Project-ID"),
    dev_context: bool = typer.Option(False, "--dev-context", help="Take license and project from dev/dev-settings.json"),
    query: Optional[List[str]] = typer.Option(None, "--query", help="Query parameter key=value (repeatable)"),
    body: Optional[str] = typer.Option(None, "--body", "-b", help="JSON body: '<json>', @file or - for stdin"),
    form: Optional[List[str]] = typer.Option(None, "--form", help="Multipart text field name=value (repeatable)"),
    files: Optional[List[str]] = typer.Option(
        None, "--file", help="Multipart file field=@path, streamed from disk (repeatable, e.g. 'files[]=@a.pdf')"),
    include: bool = typer.Option(False, "--include", "-i", help="Wrap the body with status, requestId and selected headers"),
    output_file: Optional[Path] = typer.Option(None, "--output", "-o", help="Write the response body to this file (required for binary responses)"),
):
    """
    Call any ANT API route with the active profile's token.

    Reads are always allowed; POST/PUT/PATCH/DELETE need --yes (or a profile
    with writes: allow) — try --dry-run first. HTTP errors follow the
    --json error contract.

    --body sends JSON. --form and --file send multipart/form-data instead
    (uploads): repeat them for more fields or files; a field name may repeat
    (files[]). Paths are relative to the current directory (MCP: cwd). Files
    are streamed, never loaded whole. ANT (PHP) only reads multipart on POST:
    for an update route use POST with --form _method=PUT.
    """
    method = method.upper()
    if method not in METHODS:
        raise UsageError(f"Unsupported method '{method}': use one of {', '.join(METHODS)}")

    multipart = None
    if form or files:
        if body is not None:
            raise UsageError("--body cannot be combined with --form/--file",
                             hint="--body sends JSON, --form/--file send multipart/form-data; pick one")
        multipart = _multipart(method, form or [], files or [])

    client = connect()
    if dev_context:
        context = _dev_context(client.profile.env)
        license_id = license_id or context["license"]
        project_id = project_id or context["project"]

    if multipart is None:
        response = client.request(method, path, params=_query(query or []), json=_body(body),
                                  license_id=license_id, project_id=project_id)
    else:
        with multipart:
            response = client.request(method, path, params=_query(query or []), data=multipart,
                                      headers={"Content-Type": multipart.content_type},
                                      describe=multipart.describe(), license_id=license_id,
                                      project_id=project_id)

    if response.dry_run:
        emit({"dryRun": True, "planned": client.planned})
        return

    content: Any
    if output_file is not None:
        output_file.write_bytes(response.content)
        content = {"output": str(output_file), "bytes": len(response.content),
                   "contentType": response.headers.get("Content-Type")}
    elif not response.content:
        content = None
    elif _is_json(response):
        content = response.data
    else:
        raise ConfigError(
            f"The response is not JSON ({response.headers.get('Content-Type') or 'unknown type'}, "
            f"{len(response.content)} bytes)", code="binary_response", hint="pass --output FILE to save it")

    if include:
        content = {
            "status": response.status,
            "requestId": response.request_id,
            "headers": {h: response.headers[h] for h in INCLUDED_HEADERS if h in response.headers},
            "body": content,
        }
    elif content is None:
        content = {"status": response.status}

    emit(content, human=lambda: typer.echo(dumps(content)))
