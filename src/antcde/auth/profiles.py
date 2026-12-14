"""
Profiles: `env/label` identities whose tokens live in the keyring.

Keyring layout (service "antcde"):

    token:<env>/<label>        the token of one profile, e.g. token:alpha/default
    current-profile            the active profile, "env/label" (`antcde env use`,
                               `antcde auth profile use`)
    profiles                   JSON index with metadata only, never tokens:
                               {"version": 2, "profiles": {"env/label": {"writes", "added", "user"}}}

The index is the list of profiles; a token without an index entry is not one.

Resolution happens per call from the RunContext; nothing is cached in module
state, so parallel invocations can use different identities.
"""

import json
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import keyring

from antcde.auth.environments import ENVIRONMENTS, RETIRED_ENVIRONMENTS, available, retired_note
from antcde.core.context import RunContext
from antcde.core import envvars
from antcde.core.errors import AuthError, ConfigError, UsageError
from antcde.core.paths import state_dir

SERVICE_NAME = "antcde"
TOKEN_PREFIX = "token:"
CURRENT_PROFILE_USERNAME = "current-profile"
INDEX_USERNAME = "profiles"
INDEX_VERSION = 2

DEFAULT_LABEL = "default"
ENV_TOKEN_LABEL = "$ANTCDE_TOKEN"
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
WRITE_POLICIES = ("guard", "allow")

ANTCDE_ENV_VAR = "ANTCDE_ENV"
ANTCDE_PROFILE_VAR = "ANTCDE_PROFILE"
ANTCDE_TOKEN_VAR = "ANTCDE_TOKEN"
DEV_SETTINGS = Path("dev") / "dev-settings.json"


# --- Names ---

def token_username(env: str, label: str) -> str:
    return f"{TOKEN_PREFIX}{profile_name(env, label)}"


def profile_name(env: str, label: str) -> str:
    return f"{env}/{label}"


ADD_HINT = "add an extra environment with 'antcde env add NAME --url URL'"


def check_env(env: str, where: str = "environment") -> str:
    if env not in ENVIRONMENTS:
        raise ConfigError(f"Unknown {where} '{env}'{retired_note(env)}. Available: {available()}",
                          code="unknown_env", hint=ADD_HINT)
    return env


def check_label(label: str) -> str:
    if not LABEL_RE.match(label or ""):
        raise UsageError(f"Invalid profile label '{label}': use 1-32 of a-z, 0-9 and '-', starting with a letter or digit")
    return label


def parse_profile(value: str, where: str = "--profile") -> Tuple[Optional[str], str]:
    """'env/label' -> (env, label); a bare 'label' -> (None, label)."""
    value = (value or "").strip()
    if "/" in value:
        env, _, label = value.partition("/")
        return check_env(env, f"environment in {where}"), check_label(label)
    return None, check_label(value)


# --- Keyring access (errors are auth errors: exit 4) ---

def _is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def keyring_hint(available: bool = False) -> str:
    """What to do when the OS keyring cannot be used, per OS. `available`: a backend exists but failed."""
    session = (f"or, for this session only, pass the token in {ANTCDE_TOKEN_VAR} "
               f"(with --env or {ANTCDE_ENV_VAR}; writes always need --yes)")
    if sys.platform == "darwin":
        return f"unlock the login Keychain (Keychain Access) and allow antcde when macOS asks, {session}"
    if sys.platform == "win32":
        return f"Windows Credential Manager could not be used; sign in to Windows normally (not as a service), {session}"
    where = "WSL" if _is_wsl() else "Linux"
    service = ("start the Secret Service (e.g. `gnome-keyring-daemon --start --components=secrets` inside a D-Bus "
               "session, or unlock KeePassXC)" if available else
               "install and start a Secret Service: gnome-keyring (`sudo apt install gnome-keyring`, then "
               "`dbus-run-session -- bash` and `gnome-keyring-daemon --unlock`) or KeePassXC with Secret Service "
               "integration enabled")
    return (f"antcde keeps tokens in a Secret Service keyring on {where}. {service[0].upper()}{service[1:]}; "
            f"{session}. keyrings.alt would store tokens unencrypted: only as a conscious choice, and only for "
            "pip/pipx installs (`pipx inject antcde keyrings.alt`)")


def _no_backend(error: Optional[Exception] = None) -> bool:
    return isinstance(error, keyring.errors.NoKeyringError) or keyring_backend().endswith("fail.Keyring")


def _keyring_error(action: str, error: Exception) -> AuthError:
    missing = _no_backend(error)
    message = ("No usable OS keyring for antcde's tokens" if missing
               else f"Could not {action} the keyring ({keyring_backend()})")
    return AuthError(
        message,
        code="keyring_unavailable",
        hint=keyring_hint(available=not missing),
        details={"backend": keyring_backend(), "reason": str(error)[:300]},
    )


def keyring_status() -> Dict[str, object]:
    """Which keyring backend antcde would use, without reading any entry."""
    backend = keyring_backend()
    usable = backend != "unavailable" and not backend.endswith("fail.Keyring")
    encrypted = usable and "PlaintextKeyring" not in backend
    return {"backend": backend, "usable": usable, "encrypted": encrypted,
            "hint": None if encrypted else keyring_hint() if not usable else plaintext_warning()}


# Windows Credential Manager keeps at most this many bytes per secret (UTF-16: 2 per character).
WINDOWS_CREDENTIAL_LIMIT = 2560


def _token_write_error(name: str, length: int, error: AuthError) -> AuthError:
    """Storing a token failed; never mentions the token itself, only its length."""
    hint = error.hint
    if sys.platform == "win32":
        hint = (f"Windows Credential Manager stores at most {WINDOWS_CREDENTIAL_LIMIT} bytes per secret; this "
                f"token is {length} characters ({2 * length} bytes as UTF-16). Use {ANTCDE_TOKEN_VAR} for now and "
                "report it")
    return AuthError(f"Could not store the token for {name} in the keyring", code="keyring_write_failed",
                     hint=hint, details={"reason": error.message, "backend": keyring_backend(),
                                         "tokenLength": length})


def _get(username: str) -> Optional[str]:
    try:
        return keyring.get_password(SERVICE_NAME, username)
    except Exception as e:  # noqa: BLE001 - any backend failure
        raise _keyring_error("read", e)


def _set(username: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE_NAME, username, value)
    except Exception as e:  # noqa: BLE001
        raise _keyring_error("write", e)


def _delete(username: str) -> None:
    try:
        keyring.delete_password(SERVICE_NAME, username)
    except keyring.errors.PasswordDeleteError:
        pass
    except Exception as e:  # noqa: BLE001
        raise _keyring_error("write", e)


def has_token(env: str, label: str = DEFAULT_LABEL) -> Optional[bool]:
    """Whether a token is stored, without validating it; None if the keyring fails."""
    try:
        return bool(keyring.get_password(SERVICE_NAME, token_username(env, label)))
    except Exception:  # noqa: BLE001
        return None


def keyring_backend() -> str:
    try:
        backend = keyring.get_keyring()
    except Exception:  # noqa: BLE001
        return "unavailable"
    return f"{type(backend).__module__}.{type(backend).__name__}"


def plaintext_warning() -> Optional[str]:
    """A warning when tokens end up unencrypted on disk (keyrings.alt PlaintextKeyring)."""
    if "PlaintextKeyring" not in keyring_backend():
        return None
    return ("the keyring backend is keyrings.alt PlaintextKeyring: tokens are stored unencrypted "
            "in ~/.local/share/python_keyring/keyring_pass.cfg")


# --- Index ---

@contextmanager
def _index_lock():
    """Serialise index writes between processes; best effort where fcntl is missing."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        yield
        return
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / "profiles.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_index(raw: Optional[str]) -> Optional[Dict[str, Dict]]:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    profiles = data.get("profiles") if isinstance(data, dict) else None
    return {k: v for k, v in profiles.items() if isinstance(v, dict)} if isinstance(profiles, dict) else None


def _write_index(profiles: Dict[str, Dict]) -> None:
    _set(INDEX_USERNAME, json.dumps({"version": INDEX_VERSION, "profiles": profiles}, sort_keys=True))


def load_index() -> Dict[str, Dict]:
    """Profile metadata (empty before the first token is added)."""
    return _parse_index(_get(INDEX_USERNAME)) or {}


def update_index(name: str, **fields) -> Dict:
    """Set fields on one profile entry (creating it); returns the entry."""
    with _index_lock():
        index = _parse_index(_get(INDEX_USERNAME)) or {}
        entry = index.setdefault(name, {"writes": "guard", "added": _now(), "user": None})
        entry.update(fields)
        _write_index(index)
    return entry


def remove_from_index(name: str) -> None:
    with _index_lock():
        index = _parse_index(_get(INDEX_USERNAME)) or {}
        if index.pop(name, None) is not None:
            _write_index(index)


# --- Profiles ---

@dataclass(frozen=True)
class Profile:
    env: str
    label: str
    writes: str = "guard"
    env_source: str = ""
    label_source: str = ""
    from_env_token: bool = False

    @property
    def name(self) -> str:
        return profile_name(self.env, self.label)

    @property
    def base_url(self) -> str:
        return ENVIRONMENTS[self.env]["base_url"]

    @property
    def writes_allowed(self) -> bool:
        return self.writes == "allow" and not self.from_env_token

    def token(self) -> str:
        """The token for this profile. Only the HTTP client should call this."""
        if self.from_env_token:
            return envvars.get(ANTCDE_TOKEN_VAR).strip()
        value = _get(token_username(self.env, self.label))
        if not value:
            add = f"antcde auth token add --env {self.env}" + ("" if self.label == DEFAULT_LABEL else f" --as {self.label}")
            raise AuthError(f"No token stored for profile {self.name}", code="auth_missing", hint=add)
        return value


@dataclass(frozen=True)
class ProfileInfo:
    """A profile as listed by `auth token ls` / `auth profile ls`."""

    env: str
    label: str
    has_token: Optional[bool]
    writes: str
    user: Optional[str]
    added: Optional[str]

    @property
    def name(self) -> str:
        return profile_name(self.env, self.label)


def list_profiles() -> List[ProfileInfo]:
    index = load_index()
    names = {n for n in index if n.split("/", 1)[0] in ENVIRONMENTS}
    infos = []
    for name in sorted(names, key=lambda n: (list(ENVIRONMENTS).index(n.split("/")[0]), n.split("/")[1] != DEFAULT_LABEL, n)):
        env, label = name.split("/", 1)
        meta = index.get(name, {})
        infos.append(ProfileInfo(env=env, label=label, has_token=has_token(env, label),
                                 writes=meta.get("writes", "guard"), user=meta.get("user"),
                                 added=meta.get("added")))
    return infos


def _dev_settings_label() -> Optional[str]:
    """The label from ./dev/dev-settings.json "profile" (a label only, never a token)."""
    try:
        data = json.loads(DEV_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("profile") if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    if "/" in value:
        raise ConfigError(f"{DEV_SETTINGS}: \"profile\" must be a label, not '{value}'", code="config")
    return check_label(value.strip())


def _stored_profile() -> Tuple[Optional[str], Optional[str]]:
    """The stored active profile as (env, label); (None, None) when there is none."""
    stored = _get(CURRENT_PROFILE_USERNAME) or ""
    env, _, label = stored.partition("/")
    return (env or None), (label if LABEL_RE.match(label) else None)


def _stored_env() -> Optional[str]:
    stored = _stored_profile()[0]
    if not stored:
        return None
    if stored in RETIRED_ENVIRONMENTS:
        raise ConfigError(
            f"Your stored environment '{stored}' has been retired and can no longer be used",
            code="unknown_env", hint=f"switch with 'antcde env use <env>' (available: {available()})")
    if stored not in ENVIRONMENTS:
        raise ConfigError(f"Stored environment '{stored}' is unknown", code="unknown_env",
                          hint=f"run 'antcde env use <env>' (available: {available()}), or {ADD_HINT}")
    return stored


def resolve_env(run: RunContext, allow_stored: bool = True) -> Tuple[str, str]:
    """
    The environment for this invocation and where it came from.

    --profile/--as env/label > --env > ANTCDE_PROFILE > ANTCDE_ENV > stored (`antcde env use`).
    No silent fallback to production: without any of them this is a config error.
    """
    explicit_env = parse_profile(run.profile)[0] if run.profile else None
    if explicit_env and run.env and explicit_env != run.env:
        raise UsageError(f"--env {run.env} conflicts with profile {run.profile}")
    if explicit_env:
        return explicit_env, "--profile"
    if run.env:
        return check_env(run.env), "--env"
    var = envvars.get(ANTCDE_PROFILE_VAR).strip()
    if var:
        var_env = parse_profile(var, envvars.source(ANTCDE_PROFILE_VAR))[0]
        if var_env:
            return var_env, envvars.source(ANTCDE_PROFILE_VAR)
    var = envvars.get(ANTCDE_ENV_VAR).strip()
    if var:
        env_var = envvars.source(ANTCDE_ENV_VAR)
        return check_env(var, f"environment in {env_var}"), env_var
    if allow_stored:
        stored = _stored_env()
        if stored:
            return stored, "stored"
    raise ConfigError(
        "No environment selected",
        code="no_environment",
        hint=f"run 'antcde env use <env>', or pass --env / --profile env/label, or set {ANTCDE_ENV_VAR}",
    )


def resolve_label(run: RunContext, env: str) -> Tuple[str, str]:
    """
    The label for env and where it came from.

    --as/--profile > ANTCDE_PROFILE > dev-settings "profile" > current-profile > default.
    A label that names another environment (env/label) does not apply.
    """
    if run.profile:
        p_env, p_label = parse_profile(run.profile)
        if p_env in (None, env):
            return p_label, "--profile"
    var = envvars.get(ANTCDE_PROFILE_VAR).strip()
    if var:
        v_env, v_label = parse_profile(var, envvars.source(ANTCDE_PROFILE_VAR))
        if v_env in (None, env):
            return v_label, envvars.source(ANTCDE_PROFILE_VAR)
    label = _dev_settings_label()
    if label:
        return label, "dev-settings"
    s_env, s_label = _stored_profile()
    if s_env == env and s_label:
        return s_label, "stored"
    return DEFAULT_LABEL, "default"


def resolve(run: RunContext, env: Optional[str] = None) -> Profile:
    """
    The profile for this invocation (or for `env`, for commands spanning
    several environments). With ANTCDE_TOKEN set, that token replaces the
    keyring for the resolved environment, which must then be explicit.
    """
    if env is None:
        env, env_source = resolve_env(run, allow_stored=not envvars.get(ANTCDE_TOKEN_VAR))
    else:
        env_source = "argument"
        check_env(env)
    if envvars.get(ANTCDE_TOKEN_VAR).strip():
        return Profile(env=env, label=ENV_TOKEN_LABEL, writes="guard", env_source=env_source,
                       label_source=envvars.source(ANTCDE_TOKEN_VAR), from_env_token=True)
    label, label_source = resolve_label(run, env)
    meta = load_index().get(profile_name(env, label), {})
    writes = meta.get("writes") if meta.get("writes") in WRITE_POLICIES else "guard"
    return Profile(env=env, label=label, writes=writes, env_source=env_source, label_source=label_source)


# --- Active selection and storage ---

def set_active(env: str, label: str = DEFAULT_LABEL) -> None:
    """Make env/label the active profile."""
    check_env(env)
    check_label(label)
    _set(CURRENT_PROFILE_USERNAME, profile_name(env, label))


def set_active_env(env: str) -> None:
    """Make env active; the stored label survives only if it belongs to env."""
    check_env(env)
    s_env, s_label = _stored_profile()
    _set(CURRENT_PROFILE_USERNAME, profile_name(env, s_label if s_env == env and s_label else DEFAULT_LABEL))


def store_token(env: str, label: str, token: str, *, writes: Optional[str] = None,
                user: Optional[str] = None) -> None:
    check_env(env)
    check_label(label)
    try:
        _set(token_username(env, label), token)
    except AuthError as e:
        raise _token_write_error(profile_name(env, label), len(token), e)
    fields = {"user": user}
    if writes is not None:
        fields["writes"] = writes
    update_index(profile_name(env, label), **fields)


def remove_token(env: str, label: str) -> None:
    _delete(token_username(env, label))
    remove_from_index(profile_name(env, label))
    if label != DEFAULT_LABEL and _get(CURRENT_PROFILE_USERNAME) == profile_name(env, label):
        _set(CURRENT_PROFILE_USERNAME, profile_name(env, DEFAULT_LABEL))


def set_writes(env: str, label: str, writes: str) -> None:
    if writes not in WRITE_POLICIES:
        raise UsageError(f"--writes must be one of {', '.join(WRITE_POLICIES)}")
    update_index(profile_name(env, label), writes=writes)
