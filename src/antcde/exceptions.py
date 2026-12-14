"""
Legacy exception names, kept for the existing commands.

They are thin subclasses of the core error types (antcde.core.errors),
so raising one yields the right exit code and `--json` error object. New code
raises the core types directly.
"""
from typing import Optional

from antcde.core import errors


class LegacyError(errors.AntcdeError):
    """Base exception for antcde errors."""

    def __init__(self, message: str, exit_code: Optional[int] = None, **kwargs) -> None:
        super().__init__(message, exit_code=exit_code, **kwargs)


class APIError(LegacyError, errors.ApiError):
    """Exception raised for API-related errors."""

    def __init__(self, message: str, status_code: Optional[int] = None, **kwargs) -> None:
        kwargs.setdefault("status", status_code)
        super().__init__(message, **kwargs)
        self.status_code = status_code


class AuthenticationError(APIError, errors.AuthError):
    """Exception raised for authentication failures (no token, token rejected)."""

    code = "auth"
    exit_code = errors.EXIT_AUTH

    def __init__(self, message: str = "Authentication failed. Run 'antcde auth token add' to store an API token.",
                 **kwargs) -> None:
        super().__init__(message, **kwargs)


class ConfigError(LegacyError, errors.ConfigError):
    """Exception raised for configuration-related errors."""

    def __init__(self, message: str, config_path: Optional[str] = None, **kwargs) -> None:
        super().__init__(message, **kwargs)
        self.config_path = config_path


class ValidationError(LegacyError, errors.ConfigError):
    """Exception raised for input validation errors."""

    code = "validation"

    def __init__(self, message: str, field: Optional[str] = None, **kwargs) -> None:
        super().__init__(message, **kwargs)
        self.field = field


class FileNotFoundError(LegacyError, errors.ConfigError):
    """Exception raised when required files are not found."""

    code = "file_not_found"

    def __init__(self, message: str, file_path: str, **kwargs) -> None:
        super().__init__(message, **kwargs)
        self.file_path = file_path


class NetworkError(LegacyError, errors.NetworkError):
    """Exception raised for network-related errors."""

    def __init__(self, message: str, url: Optional[str] = None, **kwargs) -> None:
        super().__init__(message, **kwargs)
        self.url = url


class ProjectError(LegacyError):
    """Exception raised for project-related errors."""

    def __init__(self, message: str, project_id: Optional[str] = None, **kwargs) -> None:
        super().__init__(message, **kwargs)
        self.project_id = project_id
