"""
Error types with a fixed exit code and a machine-readable code.

Every failure that reaches the entry point is one of these (or is mapped to
one), so the exit code and the `--json` error object are always the same for
the same situation:

    0 ok · 1 error · 2 config/usage · 3 write refused · 4 auth · 130 interrupted
"""

from typing import Any, Dict, Optional

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_WRITE_REFUSED = 3
EXIT_AUTH = 4
EXIT_INTERRUPTED = 130

EXIT_CODES = {
    EXIT_OK: "ok",
    EXIT_ERROR: "error (API, network, unexpected)",
    EXIT_CONFIG: "config or usage (bad flags, missing dev-settings, no profile, choice needed when non-interactive)",
    EXIT_WRITE_REFUSED: "write refused (no --yes and the profile does not allow writes)",
    EXIT_AUTH: "auth (no token, token rejected, keyring unreadable)",
    EXIT_INTERRUPTED: "interrupted (Ctrl-C)",
}


class AntcdeError(Exception):
    """Base error. Subclasses set the default code and exit code."""

    code = "error"
    exit_code = EXIT_ERROR

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        exit_code: Optional[int] = None,
        hint: Optional[str] = None,
        status: Optional[int] = None,
        request_id: Optional[str] = None,
        api_code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if exit_code is not None:
            self.exit_code = exit_code
        self.hint = hint
        self.status = status
        self.request_id = request_id
        self.api_code = api_code
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        """The flat `--json` error object; optional fields only when set."""
        out: Dict[str, Any] = {"error": self.message, "code": self.code, "exitCode": self.exit_code}
        for key, value in (
            ("status", self.status),
            ("requestId", self.request_id),
            ("apiCode", self.api_code),
            ("hint", self.hint),
            ("details", self.details),
        ):
            if value is not None:
                out[key] = value
        return out


class ConfigError(AntcdeError):
    """Configuration or usage problem the user can fix locally (exit 2)."""

    code = "config"
    exit_code = EXIT_CONFIG


class UsageError(ConfigError):
    code = "usage"


class ChoiceRequired(ConfigError):
    """A prompt was needed but the run is non-interactive; details carry the choices."""

    code = "choice_required"


class WriteRefused(AntcdeError):
    """A write without --yes on a profile that does not allow writes (exit 3)."""

    code = "write_refused"
    exit_code = EXIT_WRITE_REFUSED


class AuthError(AntcdeError):
    """No usable credentials, or the API rejected them (exit 4)."""

    code = "auth"
    exit_code = EXIT_AUTH


class ApiError(AntcdeError):
    """The ANT API answered with an error (exit 1)."""

    code = "api_error"


class NetworkError(AntcdeError):
    code = "network"


class Interrupted(AntcdeError):
    code = "interrupted"
    exit_code = EXIT_INTERRUPTED
