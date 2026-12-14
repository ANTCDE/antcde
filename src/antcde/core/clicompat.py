"""
The click implementation typer runs on.

typer up to 0.26 builds its commands on click; from 0.27 it vendors its own
copy (typer._click) and no longer depends on click, which may still be
installed for other packages. Parameters, contexts and exceptions must come
from the implementation the command tree uses (mixing them fails at parse
time), so antcde takes them from here and never imports click directly.
"""

import importlib
from typing import Any, Iterable, Tuple

from typer.core import TyperOption

try:  # typer >= 0.27
    from typer._click.globals import get_current_context
except ImportError:  # typer on click
    from click import get_current_context


def _classes(name: str) -> Tuple[type, ...]:
    """Every exception class of this name across typer, its vendored click and click itself."""
    found = []
    for module in ("typer.exceptions", "typer._click.exceptions", "click.exceptions"):
        try:
            cls = getattr(importlib.import_module(module), name, None)
        except ImportError:
            continue
        if isinstance(cls, type) and cls not in found:
            found.append(cls)
    return tuple(found)


USAGE_ERRORS = _classes("UsageError")
CLICK_EXCEPTIONS = _classes("ClickException")
ABORTS = _classes("Abort")
UsageError = USAGE_ERRORS[0]


def option(decls: Iterable[str], **kwargs: Any) -> TyperOption:
    """An option of the same kind typer builds for the command tree."""
    return TyperOption(param_decls=list(decls), **kwargs)


def is_group(cmd: Any) -> bool:
    return isinstance(getattr(cmd, "commands", None), dict)


def is_argument(param: Any) -> bool:
    return getattr(param, "param_type_name", None) == "argument"


def is_option(param: Any) -> bool:
    return getattr(param, "param_type_name", None) == "option"
