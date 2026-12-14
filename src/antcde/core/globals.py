"""
Global options on every command.

`--json`, `--yes/-y`, `--dry-run`, `--as` and `--profile` are added to every
click command in the tree (root, groups and leaves), so they work both before
and after the subcommand: `antcde --json app status` == `antcde app status --json`.
They are not passed to the callbacks; their values are collected per
invocation and turned into the RunContext right before a callback runs.
"""

import functools
from typing import Any, Dict, Iterator, Tuple

from antcde.core import output
from antcde.core.clicompat import UsageError, get_current_context, is_group, option
from antcde.core.context import RunContext, activate, can_prompt
from antcde.core.meta import meta_of

META_KEY = "antcde.globals"
GLOBAL_FLAGS = ("--json", "--yes", "-y", "--force", "--dry-run", "--as", "--profile")


def _store(ctx: Any) -> Dict[str, object]:
    return ctx.find_root().meta.setdefault(META_KEY, {})


def _flag(name: str):
    def callback(ctx, param, value):
        if value:
            _store(ctx)[name] = True

    return callback


def _profile(ctx, param, value):
    if value is None:
        return
    store = _store(ctx)
    previous = store.get("profile")
    if previous is not None and previous != value:
        raise UsageError(f"conflicting profiles '{previous}' and '{value}' (--as/--profile)")
    store["profile"] = value


def set_global(ctx: Any, name: str, value) -> None:
    """Record a value from a regular option (the root --env) for the RunContext."""
    _store(ctx)[name] = value


def global_params():
    return [
        option(["--json", "antcde_json"], is_flag=True, expose_value=False, is_eager=True,
                     callback=_flag("json"),
                     help="Machine-readable output: exactly one JSON document on stdout."),
        option(["--yes", "-y", "antcde_yes"], is_flag=True, expose_value=False,
                     callback=_flag("yes"), help="Confirm writes and prompts without asking."),
        option(["--force", "antcde_force"], is_flag=True, expose_value=False, hidden=True,
                     callback=_flag("yes"), help="Deprecated alias of --yes."),
        option(["--dry-run", "antcde_dry_run"], is_flag=True, expose_value=False,
                     callback=_flag("dry_run"),
                     help="Do reads, show planned writes without sending them."),
        option(["--as", "antcde_as"], metavar="LABEL", expose_value=False, callback=_profile,
                     help="Profile label in the active environment, or env/label."),
        option(["--profile", "antcde_profile"], metavar="ENV/LABEL", expose_value=False,
                     callback=_profile, help="Profile to use, e.g. production/demo-planner."),
    ]


def iter_commands(cmd: Any, path: Tuple[str, ...] = ()) -> Iterator[Tuple[Tuple[str, ...], Any]]:
    """Every command in the tree with its path below the root, depth-first."""
    yield path, cmd
    if is_group(cmd):
        for name in sorted(cmd.commands):
            yield from iter_commands(cmd.commands[name], path + (name,))


def iter_leaves(cmd: Any):
    for path, sub in iter_commands(cmd):
        if not is_group(sub):
            yield path, sub


def examples_text(examples) -> str:
    return "Examples:\n\n" + "\n\n".join(f"  {e}" for e in examples)


def build_context(ctx: Any) -> RunContext:
    store = ctx.find_root().meta.get(META_KEY, {})
    json_mode = bool(store.get("json")) or output.json_mode()
    return RunContext(
        command=" ".join(ctx.command_path.split()[1:]),
        json=json_mode,
        yes=bool(store.get("yes")),
        dry_run=bool(store.get("dry_run")),
        profile=store.get("profile"),
        env=store.get("env"),
        interactive=can_prompt(json_mode),
    )


def _wrap_callback(cmd: Any) -> None:
    original = cmd.callback
    if original is None:
        return

    @functools.wraps(original)
    def run(*args, **kwargs):
        activate(build_context(get_current_context()))
        return original(*args, **kwargs)

    cmd.callback = run


def install(root: Any) -> None:
    """Add the global options to every command and wrap the callbacks. Idempotent."""
    if getattr(root, "_antcde_globals", False):
        return
    for path, cmd in iter_commands(root):
        taken = {opt for param in cmd.params for opt in getattr(param, "opts", []) + getattr(param, "secondary_opts", [])}
        clash = taken.intersection(GLOBAL_FLAGS)
        if clash:
            raise RuntimeError(f"'{' '.join(path) or 'antcde'}' declares global option(s) {sorted(clash)} itself")
        cmd.params.extend(global_params())
        examples = meta_of(cmd.callback).examples
        if examples and not getattr(cmd, "epilog", None):
            cmd.epilog = examples_text(examples)
        _wrap_callback(cmd)
    root._antcde_globals = True
