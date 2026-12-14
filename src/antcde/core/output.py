"""
Output routing.

In `--json` mode stdout carries exactly one JSON document: the command's data
on success, the flat error object on failure. Everything meant for humans
(rich output, logs, echo, subprocess output) goes to stderr; the entry point
redirects sys.stdout to stderr for the whole invocation and `emit` writes to
the real stdout it saved first.

Without `--json` the output is as it always was; `emit` then renders the
human form.
"""

import dataclasses
import json
import sys
from contextvars import ContextVar
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional, TextIO, Union

from antcde.core.errors import AntcdeError


@dataclasses.dataclass
class _Invocation:
    json: bool
    stdout: TextIO
    emitted: bool = False


_state: ContextVar[Optional[_Invocation]] = ContextVar("antcde_output", default=None)


def begin(json_mode: bool, stdout: TextIO):
    return _state.set(_Invocation(json=json_mode, stdout=stdout))


def end(token) -> None:
    _state.reset(token)


def json_mode() -> bool:
    inv = _state.get()
    return bool(inv and inv.json)


def emitted() -> bool:
    inv = _state.get()
    return bool(inv and inv.emitted)


def _default(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def dumps(data: Any, indent: Optional[int] = 2) -> str:
    return json.dumps(data, default=_default, ensure_ascii=False, indent=indent)


def _write_json(inv: _Invocation, data: Any) -> None:
    if inv.emitted:
        raise RuntimeError("a command may emit only one JSON document")
    inv.stdout.write(dumps(data) + "\n")
    inv.stdout.flush()
    inv.emitted = True


def emit(data: Any, human: Union[None, str, Callable[[], None]] = None) -> None:
    """The command's result: JSON in --json mode, else `human` (text or a render callable)."""
    inv = _state.get()
    if inv is not None and inv.json:
        _write_json(inv, data)
        return
    if callable(human):
        human()
    elif human is not None:
        from antcde.logging_config import get_console

        get_console().print(human)


def emit_error(err: AntcdeError) -> None:
    """Report err: the error object on stdout in --json mode, else a readable block on stderr."""
    inv = _state.get()
    if inv is not None and inv.json:
        if not inv.emitted:
            _write_json(inv, err.to_dict())
        return
    from rich.console import Console
    from rich.markup import escape

    console = Console(file=sys.stderr, highlight=False, soft_wrap=True)
    console.print(f"[red]Error:[/red] {escape(err.message)}")
    details = err.details or {}
    for key in ("choices", "candidates"):
        items = details.get(key)
        if isinstance(items, list) and items:
            console.print(f"  {key}:")
            for item in items:
                label = item.get("label") or item.get("name") if isinstance(item, dict) else item
                value = item.get("value") or item.get("id") if isinstance(item, dict) else None
                console.print(f"    - {escape(str(label))}" + (f"  [dim]{escape(str(value))}[/dim]" if value and value != label else ""))
    errors = details.get("errors")
    if isinstance(errors, dict):
        for field, messages in errors.items():
            text = "; ".join(str(m) for m in messages) if isinstance(messages, list) else str(messages)
            console.print(f"  {escape(str(field))}: {escape(text)}")
    elif isinstance(errors, list):
        for message in errors[:20]:
            console.print(f"  - {escape(str(message))}")
        if len(errors) > 20:
            console.print(f"  … and {len(errors) - 20} more")
    if err.hint:
        console.print(f"  [dim]hint:[/dim] {escape(err.hint)}")
    if err.request_id:
        console.print(f"  [dim]requestId: {escape(str(err.request_id))}[/dim]")


def subprocess_stdout() -> Optional[int]:
    """stdout for child processes: their output must not reach stdout in --json mode."""
    return 2 if json_mode() else None
