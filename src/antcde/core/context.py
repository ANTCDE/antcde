"""
Per-invocation run context.

Everything that used to live in module globals (the `--env` override, the
one-shot default warning) is resolved per call and carried here, so two
invocations in one process (tests, the MCP server) never see each other's
state.
"""

import os
import sys
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Optional

from antcde.core import envvars

NONINTERACTIVE_VAR = "ANTCDE_NONINTERACTIVE"


@dataclass(frozen=True)
class RunContext:
    command: str = ""
    json: bool = False
    yes: bool = False
    dry_run: bool = False
    profile: Optional[str] = None  # raw --profile/--as value, resolved in auth.profiles
    env: Optional[str] = None  # global --env
    interactive: bool = False

    def with_(self, **changes) -> "RunContext":
        return replace(self, **changes)


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def can_prompt(json_mode: bool) -> bool:
    """Prompts only on a TTY, never in --json mode or under ANTCDE_NONINTERACTIVE."""
    if json_mode or envvars.get(NONINTERACTIVE_VAR):
        return False
    return _stdin_is_tty()


_current: ContextVar[Optional[RunContext]] = ContextVar("antcde_run_context", default=None)


def current() -> RunContext:
    """The active run context; outside an invocation a default one for direct calls."""
    ctx = _current.get()
    if ctx is None:
        return RunContext(interactive=can_prompt(False))
    return ctx


def activate(ctx: RunContext):
    """Make ctx current; returns a token for `reset`."""
    return _current.set(ctx)


def reset(token) -> None:
    _current.reset(token)
