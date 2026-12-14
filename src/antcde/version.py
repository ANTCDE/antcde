"""Package version, read from the installed distribution metadata."""

from importlib.metadata import PackageNotFoundError, version as _dist_version

try:
    __version__ = _dist_version("antcde")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"
