"""
Entry point: runs the click tree non-standalone and owns exit codes and errors.

Every way out of a command ends here: an AntcdeError keeps its exit code, click
usage errors become 2, Ctrl-C 130, anything unexpected 1, and stray exit codes
(e.g. pnpm's) are folded into 1. In --json mode stdout always ends up holding
exactly one JSON document: the command's data, the error object, or
{"ok": true} for a command that had nothing else to say.
"""

import contextlib
import functools
import logging
import sys
from typing import Any, Callable, List, Optional, Sequence

from typer.core import TyperGroup

from antcde.core import globals as cli_globals
from antcde.core.clicompat import ABORTS, CLICK_EXCEPTIONS, USAGE_ERRORS
from antcde.core import output
from antcde.core.context import RunContext, activate, can_prompt, reset
from antcde.core.errors import (
    EXIT_AUTH,
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_WRITE_REFUSED,
    AntcdeError,
    Interrupted,
    UsageError,
)

VALID_EXIT_CODES = {EXIT_OK, EXIT_ERROR, EXIT_CONFIG, EXIT_WRITE_REFUSED, EXIT_AUTH, EXIT_INTERRUPTED}

logger = logging.getLogger("antcde")


def wants_json(args: Sequence[str]) -> bool:
    """--json anywhere before a `--` separator. Decides routing before parsing finishes."""
    for arg in args:
        if arg == "--":
            return False
        if arg == "--json":
            return True
    return False


def _show_usage_error(error: Any) -> None:
    try:
        from typer import rich_utils

        rich_utils.rich_format_error(error)
    except Exception:  # pragma: no cover - plain click fallback
        error.show()


def _normalise(code: int) -> int:
    return code if code in VALID_EXIT_CODES else EXIT_ERROR


def run(main: Callable[..., object], args: List[str], prog_name: str = "antcde") -> int:
    """Run one invocation through click's `main` (non-standalone) and return its exit code."""
    json_mode = wants_json(args)
    real_stdout = sys.stdout
    out_token = output.begin(json_mode, real_stdout)
    ctx_token = activate(RunContext(json=json_mode, interactive=can_prompt(json_mode)))
    try:
        redirect = contextlib.redirect_stdout(sys.stderr) if json_mode else contextlib.nullcontext()
        with redirect:
            code = _invoke(main, args, prog_name)
        if json_mode and not output.emitted():
            if code == EXIT_OK:
                output.emit({"ok": True})
            elif code == EXIT_INTERRUPTED:
                output.emit_error(Interrupted("Aborted"))
            else:
                output.emit_error(AntcdeError("command failed; details on stderr", exit_code=code))
        return code
    finally:
        reset(ctx_token)
        output.end(out_token)


def _invoke(main: Callable[..., object], args: List[str], prog_name: str) -> int:
    try:
        rv = main(args=args, prog_name=prog_name, standalone_mode=False)
        # Non-standalone click returns the exit code of a raised Exit, or the
        # callback's return value (None for our commands).
        return _normalise(rv) if isinstance(rv, int) and not isinstance(rv, bool) else EXIT_OK
    except AntcdeError as e:
        output.emit_error(e)
        return _normalise(e.exit_code)
    except USAGE_ERRORS as e:
        if getattr(e, "option_name", None) == "--env":
            # `antcde table seed --env alpha`: --env is a root option; click would suggest an unrelated flag.
            output.emit_error(env_position_error(args))
        elif output.json_mode():
            output.emit_error(UsageError(e.format_message()))
        else:
            _show_usage_error(e)
        return EXIT_CONFIG
    except CLICK_EXCEPTIONS as e:
        if output.json_mode():
            output.emit_error(AntcdeError(e.format_message(), exit_code=_normalise(e.exit_code)))
        else:
            _show_usage_error(e)
        return _normalise(e.exit_code)
    except (*ABORTS, KeyboardInterrupt):
        output.emit_error(Interrupted("Aborted"))
        return EXIT_INTERRUPTED
    except Exception as e:  # noqa: BLE001 - the last line of defence
        logger.debug("unexpected error", exc_info=True)
        output.emit_error(AntcdeError(f"Unexpected error: {e}", code="unexpected"))
        return EXIT_ERROR


def env_position_error(args: Sequence[str]) -> UsageError:
    value = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "--env"), "ENV")
    rest = [a for i, a in enumerate(args) if a != "--env" and (i == 0 or args[i - 1] != "--env")]
    return UsageError(
        "--env goes before the subcommand",
        code="env_position",
        hint=f"antcde --env {value} {' '.join(rest)}  (or --profile {value}/default after the subcommand; "
             "MCP tools take profile)",
    )


class AntcdeGroup(TyperGroup):
    """Root group: installs the global options and routes `main` through `run`."""

    def main(self, args: Optional[Sequence[str]] = None, prog_name: Optional[str] = None,
             complete_var: Optional[str] = None, standalone_mode: bool = True, **extra):
        if extra or complete_var:
            # Shell completion and exotic click options: plain click behaviour.
            return super().main(args=args, prog_name=prog_name, complete_var=complete_var,
                                standalone_mode=standalone_mode, **extra)
        cli_globals.install(self)
        args = list(sys.argv[1:] if args is None else args)
        code = run(functools.partial(TyperGroup.main, self), args, prog_name or "antcde")
        if standalone_mode:
            sys.exit(code)
        return code


def build() -> Any:
    """The click command tree with global options installed."""
    import typer

    from antcde.cli import app

    command = typer.main.get_command(app)
    cli_globals.install(command)
    return command


def main() -> None:
    sys.exit(build().main(prog_name="antcde", standalone_mode=False))
