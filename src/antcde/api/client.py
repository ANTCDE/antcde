"""
AntClient: the only way antcde talks to the ANT API.

- One instance per profile, with its own requests.Session. The token is used
  only for the Authorization header of requests to that profile's host:
  paths are relative to /api/2.0/ (or start with /api/), and full URLs or
  other hosts are refused.
- Headers: a antcde User-Agent (Cloudflare blocks default Python agents),
  Accept: application/json, a fresh X-Request-Id per attempt, and optional
  X-License-ID / X-Project-ID / X-Idempotency-Key.
- Retries: 429 (Retry-After, else 1-2-4-8-16 s with jitter), 503 with
  Retry-After (database busy), network errors only for GET or idempotent
  requests. A 503 without Retry-After is maintenance: no retry.
- Write guard: POST/PUT/PATCH/DELETE (minus a list of read-POSTs) need --yes
  or a profile with writes: allow; --dry-run records them instead of sending.
- Every attempt is audited (core.audit); errors map onto AntcdeError with the
  backend code as apiCode and our X-Request-Id as requestId.
"""

import hashlib
import json
import platform
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

import requests

from antcde.auth import profiles
from antcde.auth.profiles import DEFAULT_LABEL, Profile
from antcde.core import audit
from antcde.core.context import RunContext, current
from antcde.core.errors import ApiError, AuthError, AntcdeError, ConfigError, NetworkError, WriteRefused
from antcde.core.redact import redact
from antcde.version import __version__

API_PREFIX = "/api/2.0/"
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 60
UPLOAD_TIMEOUT = 600

RATE_LIMIT_BACKOFF = (1, 2, 4, 8, 16)
BUSY_RETRIES = 3  # attempts for a 503 with Retry-After
NETWORK_RETRIES = 3  # attempts for network errors on safe requests
LOW_REMAINING = 5
LOW_REMAINING_PAUSE = 1.0

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# POSTs that only read. Matched against the path relative to /api/2.0/.
READ_POSTS = (
    re.compile(r"^tables/query$"),
    re.compile(r"^files/[^/]+/download-url$"),
    re.compile(r"(^|/)check-duplicates$"),
    re.compile(r"^labels/filter-targets$"),
    re.compile(r"^tasks/[^/]+/queries/execute$"),
    re.compile(r"^/api/broadcasting/auth$"),
)


def user_agent() -> str:
    return (f"antcde/{__version__} python-requests/{requests.__version__} "
            f"({platform.system().lower()}; {platform.machine() or 'unknown'})")


def new_session() -> requests.Session:
    """A fresh HTTP session. Patched in tests."""
    return requests.Session()


def is_write(method: str, rel_path: str) -> bool:
    if method.upper() not in WRITE_METHODS:
        return False
    if method.upper() == "POST" and any(p.search(rel_path) for p in READ_POSTS):
        return False
    return True


@dataclass
class ApiResponse:
    status: Optional[int]
    data: Any = None
    headers: Mapping[str, str] = field(default_factory=dict)
    content: bytes = b""
    request_id: Optional[str] = None
    dry_run: bool = False


def _body(response) -> Tuple[Any, Optional[str]]:
    """(parsed JSON or None, text) of a response."""
    try:
        return response.json(), None
    except ValueError:
        return None, (getattr(response, "text", "") or "")[:500]


def _retry_after(response) -> Optional[float]:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def _summary(value: Any) -> Any:
    """Body description for --dry-run output: JSON as-is (redacted), binaries as size + sha256."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
    return value


_ID = re.compile(r"^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|\d+)$")
_LOOKUP = {"license": "antcde license ls", "project": "antcde project ls --name <part of the name>"}


def not_found_hint(rel: str, license_id: Optional[str] = None, project_id: Optional[str] = None) -> str:
    """What to do about a 404: most often a name where ANT wants an id."""
    candidates = [("license", license_id), ("project", project_id)]
    segments = rel.split("?")[0].split("/")
    for i, segment in enumerate(segments[:-1]):
        if segment in ("licenses", "projects"):
            candidates.append((segment[:-1], segments[i + 1]))
    for kind, value in candidates:
        if value and not _ID.match(value):
            return f"'{value}' is not a {kind} id; use the id from {_LOOKUP[kind]}"
    return "check the ids in the path (antcde license ls, antcde project ls) and the route (antcde help --json)"


class AntClient:
    def __init__(self, profile: Profile, token: str, base_url: Optional[str] = None, http=None,
                 run: Optional[RunContext] = None):
        self.profile = profile
        self._token = token
        self.base_url = (base_url or profile.base_url).rstrip("/")
        self.http = http if http is not None else new_session()
        self._run = run
        self.planned: List[Dict[str, Any]] = []
        self.sleep = time.sleep

    # --- plumbing ---

    @property
    def run(self) -> RunContext:
        """The run context at request time (a confirmation may grant --yes mid-command)."""
        return self._run if self._run is not None else current()

    def __repr__(self) -> str:
        return f"AntClient({self.profile.name}, {self.base_url})"

    def _split(self, path: str) -> Tuple[str, str]:
        """(url, path relative to /api/2.0/ for matching and audit). Refuses other hosts."""
        if not isinstance(path, str) or not path.strip():
            raise ConfigError("Empty API path", code="bad_path")
        path = path.strip()
        parsed = urlparse(path)
        if parsed.scheme or parsed.netloc or path.startswith("//") or "\\" in path:
            raise ConfigError(
                f"Refusing '{path}': give a path relative to /api/2.0/ (e.g. licenses), not a URL",
                code="bad_path", hint="the token is only ever sent to the profile's own API host")
        if path.startswith(API_PREFIX):
            rel = path[len(API_PREFIX):]
            return f"{self.base_url}{path}", rel
        if path.startswith("/api/"):
            return f"{self.base_url}{path}", path
        rel = path.lstrip("/")
        return f"{self.base_url}{API_PREFIX}{rel}", rel

    def _headers(self, request_id: str, license_id, project_id, idempotency_key, extra) -> Dict[str, str]:
        headers = {
            "User-Agent": user_agent(),
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "X-Request-Id": request_id,
        }
        if license_id:
            headers["X-License-ID"] = license_id
        if project_id:
            headers["X-Project-ID"] = project_id
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        headers.update(extra or {})
        return headers

    def _audit(self, method, rel, params, write, outcome, status=None, request_id=None, started=None):
        audit.record({
            "command": self.run.command,
            "profile": self.profile.name,
            "method": method,
            "path": rel,
            "query": dict(params) if params else None,
            "status": status,
            "requestId": request_id,
            "durationMs": round((time.monotonic() - started) * 1000) if started else None,
            "write": write,
            "outcome": outcome,
        })

    def _scrub(self, text: str) -> str:
        """Server text never carries our token back out (nor anything token-shaped)."""
        return redact(text.replace(self._token, "***") if self._token else text)

    # --- the request ---

    def request(self, method: str, path: str, *, params: Optional[Mapping[str, Any]] = None,
                json: Any = None, data: Any = None, files: Any = None,
                license_id: Optional[str] = None, project_id: Optional[str] = None,
                idempotency_key: Optional[str] = None, headers: Optional[Dict[str, str]] = None,
                timeout: Optional[Tuple[float, float]] = None, write: Optional[bool] = None,
                describe: Any = None) -> ApiResponse:
        """
        Send one request (with retries) and return the parsed response.

        `write` overrides the method-based write detection; `describe` replaces
        the body in --dry-run output (e.g. file name, size and sha256 of an upload).
        `data` may be a file-like stream (api.multipart.MultipartBody): it is
        sent in blocks with the upload timeout and rewound before a retry.
        Raises AntcdeError subclasses for HTTP errors, refusals and network failures.
        """
        method = method.upper()
        url, rel = self._split(path)
        writes = is_write(method, rel) if write is None else write
        run = self.run

        if writes and run.dry_run:
            self.planned.append({
                "method": method,
                "url": url,
                "query": dict(params) if params else None,
                "headers": {k: redact(v) if k == "Authorization" else v
                            for k, v in self._headers("<per attempt>", license_id, project_id,
                                                      idempotency_key, headers).items()
                            if k != "User-Agent"},
                "body": describe if describe is not None else _summary(json if json is not None else data),
            })
            self._audit(method, rel, params, True, "dry-run")
            return ApiResponse(status=None, dry_run=True)

        if writes and not (run.yes or self.profile.writes_allowed):
            self._audit(method, rel, params, True, "refused")
            raise WriteRefused(
                f"{method} {rel} is a write and needs confirmation",
                hint=(f"pass --yes, or try --dry-run first; demo profiles can allow writes with "
                      f"'antcde auth profile set {self.profile.name} --writes allow --yes'"),
                details={"method": method, "path": rel, "profile": self.profile.name},
            )

        streams = data is not None and hasattr(data, "read")
        if timeout is None:
            timeout = (CONNECT_TIMEOUT, UPLOAD_TIMEOUT if files is not None or streams else READ_TIMEOUT)
        safe_to_repeat = method == "GET" or bool(idempotency_key)
        rate_attempt = busy_attempt = network_attempt = 0

        while True:
            request_id = str(uuid.uuid4())
            started = time.monotonic()
            for handle in (files or {}).values() if isinstance(files, dict) else ():
                fileobj = handle[1] if isinstance(handle, tuple) else handle
                if hasattr(fileobj, "seek"):
                    fileobj.seek(0)
            if streams and hasattr(data, "seek"):
                data.seek(0)
            try:
                response = self.http.request(
                    method, url, params=params, json=json, data=data, files=files,
                    headers=self._headers(request_id, license_id, project_id, idempotency_key, headers),
                    timeout=timeout,
                )
            except (requests.ConnectionError, requests.Timeout) as e:
                self._audit(method, rel, params, writes, "error", None, request_id, started)
                network_attempt += 1
                if safe_to_repeat and network_attempt < NETWORK_RETRIES:
                    self.sleep(RATE_LIMIT_BACKOFF[network_attempt - 1])
                    continue
                host = urlparse(self.base_url).netloc
                raise NetworkError(f"Could not reach {host}: {type(e).__name__}", request_id=request_id,
                                   hint="check your connection or VPN; nothing was changed" if not writes
                                   else "check your connection; the write may or may not have been applied")
            except requests.RequestException as e:
                self._audit(method, rel, params, writes, "error", None, request_id, started)
                raise NetworkError(f"Request failed: {type(e).__name__}", request_id=request_id)

            status = response.status_code
            ok = status < 400
            self._audit(method, rel, params, writes, "ok" if ok else "error", status, request_id, started)

            if status == 429 and rate_attempt < len(RATE_LIMIT_BACKOFF):
                wait = _retry_after(response)
                if wait is None:
                    wait = RATE_LIMIT_BACKOFF[rate_attempt] + random.uniform(0, 0.5)
                rate_attempt += 1
                self.sleep(wait)
                continue
            if status == 503:
                wait = _retry_after(response)
                busy_attempt += 1
                if wait is not None and busy_attempt < BUSY_RETRIES:
                    self.sleep(wait)
                    continue

            if not ok:
                raise self._error(method, rel, response, request_id, license_id=license_id, project_id=project_id)

            remaining = response.headers.get("X-RateLimit-Remaining")
            if remaining is not None and remaining.isdigit() and int(remaining) < LOW_REMAINING:
                self.sleep(LOW_REMAINING_PAUSE)

            parsed, _ = _body(response) if response.content else (None, None)
            return ApiResponse(status=status, data=parsed, headers=response.headers,
                               content=response.content, request_id=request_id)

    def _error(self, method: str, rel: str, response, request_id: str, *, license_id: Optional[str] = None,
               project_id: Optional[str] = None) -> AntcdeError:
        status = response.status_code
        body, text = _body(response)
        body = body if isinstance(body, dict) else {}
        message = self._scrub(str(body.get("message") or text or f"HTTP {status}"))
        api_code = body.get("code")
        api_code = str(api_code) if api_code not in (None, "", 0, "0") else None
        details: Dict[str, Any] = {"method": method, "path": rel}
        for key in ("errors", "warnings"):
            if isinstance(body.get(key), (dict, list)) and body[key]:
                details[key] = json.loads(self._scrub(json.dumps(body[key])))
        common = dict(status=status, request_id=request_id, api_code=api_code, details=details)
        where = f"{method} {rel}"
        add = f"antcde auth token add --env {self.profile.env}" + (
            "" if self.profile.label in (DEFAULT_LABEL, profiles.ENV_TOKEN_LABEL) else f" --as {self.profile.label}")

        if status == 401:
            return AuthError(f"Token for {self.profile.name} was rejected (expired or revoked)",
                             code="auth_invalid", hint=add, **common)
        if status == 403:
            if api_code == "AUTH403LICENSE":
                return AuthError(f"{message} ({where})", code="license_not_member",
                                 hint="check the license id in dev-settings.json or --license; antcde license ls", **common)
            if "required_scopes" in body:
                details["required_scopes"] = body["required_scopes"]
                return AuthError(f"This token's scopes do not allow {where}", code="token_scope",
                                 hint="antcde needs a full-access personal access token (scope 'api')", **common)
            if api_code == "PROJECT_ARCHIVED":
                if body.get("project"):
                    details["project"] = body["project"]
                return ApiError(message, code="project_archived", **common)
            return ApiError(f"{message} ({where})", code="forbidden", **common)
        if status == 404:
            return ApiError(f"Not found: {where}", code="not_found",
                            hint=not_found_hint(rel, license_id, project_id), **common)
        if status == 409:
            return ApiError(message, code="conflict", **common)
        if status == 422:
            return ApiError(message, code="validation", **common)
        if status == 429:
            return ApiError("Rate limited by ANT; try again in a minute", code="rate_limited", **common)
        if status == 503 and _retry_after(response) is None:
            return ApiError("ANT is under maintenance or unavailable", code="unavailable", **common)
        if status >= 500:
            return ApiError(f"{message} ({where})", code="server_error", **common)
        return ApiError(f"{message} ({where})", code="bad_request", **common)

    # --- conveniences returning the JSON body ---

    def get(self, path: str, **kwargs) -> Any:
        return self.request("GET", path, **kwargs).data

    def post(self, path: str, **kwargs) -> Any:
        return self.request("POST", path, **kwargs).data

    def put(self, path: str, **kwargs) -> Any:
        return self.request("PUT", path, **kwargs).data

    def patch(self, path: str, **kwargs) -> Any:
        return self.request("PATCH", path, **kwargs).data

    def delete(self, path: str, **kwargs) -> Any:
        return self.request("DELETE", path, **kwargs).data


def items(payload: Any) -> list:
    """Accept both a bare JSON array and a {"data": [...]} envelope."""
    values = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(values, list):
        raise ApiError("Unexpected response from ANT: expected a list", code="invalid_response")
    return values


def connect(env: Optional[str] = None, *, http=None) -> AntClient:
    """A client for the resolved profile (or its counterpart in `env`)."""
    profile = profiles.resolve(current(), env)
    return AntClient(profile, profile.token(), http=http)
