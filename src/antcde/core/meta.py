"""
Command metadata for the catalog (help --json, MCP tools, antcde.md).

    @antcde_command(writes=True, long_running=True,
                  examples=["antcde app deploy --dry-run --json", "antcde app deploy --yes --json"])
    def deploy(...): ...

Examples are complete command lines (2-3 per command). They end up in
--help (epilog), `antcde help --json`, the MCP tool descriptions and antcde.md.
"""

from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple

ATTR = "__antcde_meta__"


@dataclass(frozen=True)
class CommandMeta:
    writes: bool = False  # may change data in ANT (the write guard asks for --yes)
    mcp: bool = True  # exposed as an MCP tool
    long_running: bool = False  # minutes rather than seconds (build, deploy, import)
    destructive: bool = False  # deletes data
    alias_of: Optional[str] = None  # a deprecated command forwarding to this path
    examples: Tuple[str, ...] = ()  # complete command lines, e.g. "antcde app status --json"


DEFAULT = CommandMeta()


def antcde_command(*, writes: bool = False, mcp: bool = True, long_running: bool = False,
                 destructive: bool = False, alias_of: Optional[str] = None,
                 examples: Sequence[str] = ()) -> Callable:
    meta = CommandMeta(writes=writes, mcp=mcp, long_running=long_running, destructive=destructive,
                       alias_of=alias_of, examples=tuple(examples))

    def decorate(fn: Callable) -> Callable:
        setattr(fn, ATTR, meta)
        return fn

    return decorate


def meta_of(callback: Optional[Callable]) -> CommandMeta:
    """Metadata of a command callback, following functools.wraps chains."""
    fn = callback
    while fn is not None:
        meta = getattr(fn, ATTR, None)
        if meta is not None:
            return meta
        fn = getattr(fn, "__wrapped__", None)
    return DEFAULT
