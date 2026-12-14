"""
Logging configuration for antcde.
"""
import logging
import sys
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.logging import RichHandler

from antcde.core.redact import RedactFilter


class _StdoutHandler(logging.StreamHandler):
    """Writes to whatever sys.stdout is at emit time, so --json mode can route logs to stderr."""

    def __init__(self):
        super().__init__()

    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, value):
        pass


class AntcdeLogger:
    """Centralized logging configuration for antcde."""

    _logger: Optional[logging.Logger] = None
    _console: Optional[Console] = None

    @classmethod
    def get_logger(cls, name: str = "antcde") -> logging.Logger:
        """Get or create the main logger instance."""
        if cls._logger is None:
            cls._setup_logging()
        return logging.getLogger(name)

    @classmethod
    def get_console(cls) -> Console:
        """Get the Rich console for direct output."""
        if cls._console is None:
            cls._console = Console()
        return cls._console

    @classmethod
    def _setup_logging(cls, verbose: bool = False, quiet: bool = False) -> None:
        """Configure logging with appropriate handler."""
        # Determine log level
        if quiet:
            level = logging.WARNING
        elif verbose:
            level = logging.DEBUG
        else:
            level = logging.INFO

        # Configure root logger so all loggers inherit the configuration
        root_logger = logging.getLogger()
        root_logger.setLevel(level)

        # Remove existing handlers from root logger
        for handler in root_logger.handlers[:]:
            root_logger.removeHandler(handler)

        # Use Rich handler for verbose mode, standard stream handler otherwise
        if verbose:
            # Create Rich handler for verbose output
            rich_handler = RichHandler(
                console=Console(stderr=True),
                show_time=True,
                show_level=True,
                show_path=False,
                enable_link_path=False,
            )
            rich_handler.setLevel(level)
            formatter = logging.Formatter(
                "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
            )
            rich_handler.setFormatter(formatter)
            rich_handler.addFilter(RedactFilter())
            root_logger.addHandler(rich_handler)
        else:
            # Use standard stream handler for normal output
            stream_handler = _StdoutHandler()
            stream_handler.setLevel(level)
            formatter = logging.Formatter("%(message)s")
            stream_handler.setFormatter(formatter)
            stream_handler.addFilter(RedactFilter())
            root_logger.addHandler(stream_handler)

        # Also create the named logger for backward compatibility
        cls._logger = logging.getLogger("antcde")

    @classmethod
    def configure(cls, verbose: bool = False, quiet: bool = False, log_file: Optional[Path] = None) -> None:
        """Configure logging with given options."""
        cls._setup_logging(verbose=verbose, quiet=quiet)

        if log_file:
            # Add file handler for persistent logging
            file_handler = logging.FileHandler(log_file)
            file_handler.setLevel(logging.DEBUG)
            file_formatter = logging.Formatter(
                "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
            )
            file_handler.setFormatter(file_formatter)
            file_handler.addFilter(RedactFilter())
            # Add to root logger so it applies to all loggers
            logging.getLogger().addHandler(file_handler)


# Convenience functions
def get_logger(name: str = "antcde") -> logging.Logger:
    """Get the configured logger."""
    return AntcdeLogger.get_logger(name)


def get_console() -> Console:
    """Get the Rich console."""
    return AntcdeLogger.get_console()


def configure_logging(verbose: bool = False, quiet: bool = False, log_file: Optional[Path] = None) -> None:
    """Configure the logging system."""
    AntcdeLogger.configure(verbose=verbose, quiet=quiet, log_file=log_file)
