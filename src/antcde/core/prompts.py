"""
Prompts that degrade into errors instead of hanging.

A prompt is shown only on a TTY without --json (see context.can_prompt).
Otherwise each helper raises a ConfigError/WriteRefused that names the flag
to pass instead, and for choices lists the options in `details`, so an AI or
script can retry with the right flag.
"""

import sys
from typing import Any, Optional, Sequence, Tuple

import typer

from antcde.core.context import activate, current
from antcde.core.errors import ChoiceRequired, ConfigError, WriteRefused


def confirm(message: str, *, default: bool = False, write: bool = True, flag: str = "--yes") -> bool:
    """
    Ask for confirmation. --yes answers yes without asking.

    Non-interactive without --yes: a write is refused (exit 3), anything else
    is a config error (exit 2). Confirming a write interactively counts as
    --yes for the rest of the command.
    """
    ctx = current()
    if ctx.yes:
        return True
    if ctx.interactive:
        answer = typer.confirm(message, default=default)
        if answer and write:
            # The user confirmed the write: the API client's write guard accepts it now.
            activate(ctx.with_(yes=True))
        return answer
    error = WriteRefused if write else ConfigError
    raise error(
        f"{message.strip().rstrip('?')}: confirmation needed",
        hint=(f"pass {flag} to confirm (non-interactive run); try --dry-run first to see what would change"
              if write else f"pass {flag} to confirm (non-interactive run)"),
    )


def choose(
    message: str,
    options: Sequence[Tuple[Any, str]],
    *,
    flag: str,
    what: str = "option",
) -> Any:
    """Pick one of (value, label); numbered prompt on a TTY, ChoiceRequired otherwise."""
    if not options:
        raise ConfigError(f"No {what}s to choose from")
    ctx = current()
    if not ctx.interactive:
        raise ChoiceRequired(
            f"{message}: choose a {what}",
            hint=f"pass {flag}",
            details={"flag": flag, "choices": [{"value": _plain(v), "label": label} for v, label in options]},
        )
    for i, (_, label) in enumerate(options, 1):
        typer.echo(f"{i}. {label}", err=True)
    choice = typer.prompt(message, type=int)
    if not 1 <= choice <= len(options):
        raise ConfigError(f"Invalid choice {choice}: pick 1-{len(options)}")
    return options[choice - 1][0]


def _plain(value: Any) -> Any:
    """A JSON-safe stand-in for a choice value (model objects become their id)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return getattr(value, "id", None) or str(value)


def text(message: str, *, flag: str, default: Optional[str] = None) -> str:
    """Free-text input; on a non-interactive run the flag is required."""
    ctx = current()
    if not ctx.interactive:
        if default is not None:
            return default
        raise ConfigError(f"{message}: value needed", code="input_required", hint=f"pass {flag}")
    return typer.prompt(message, default=default)


def secret(message: str) -> str:
    """
    Hidden input on a TTY; otherwise one line from stdin (`echo $T | antcde ...`).
    The value is never echoed or logged.
    """
    ctx = current()
    if ctx.interactive:
        return typer.prompt(message, hide_input=True)
    line = sys.stdin.readline() if sys.stdin is not None else ""
    return line.strip()
