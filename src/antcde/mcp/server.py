"""
antcde as an MCP server (stdio), on the official SDK's low-level Server.

One tool per catalog command with mcp=True; the schema comes from the
command's parameters plus `profile`, `dry_run`, `yes` (write tools only) and
`cwd`. Every call runs `python -m antcde --json ...` (or the antcde binary
itself in a PyInstaller build) in its own process:
no state is shared between parallel calls or identities, the JSON contract is
the CLI's, and the token never leaves the antcde process.

Register with Claude Code:  claude mcp add antcde -- antcde mcp serve
"""

import io
import json
import os
import subprocess
import sys
from importlib import resources
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import anyio
from mcp import types
from mcp.server.lowlevel import Server

from antcde import catalog
from antcde.version import __version__

DEFAULT_TIMEOUT = 120
LONG_TIMEOUT = 900
# Global state or interactive by nature: never tools (also marked mcp=False on the commands).
EXCLUDED = {"auth token add", "auth token rm", "auth profile use", "auth profile set", "env use",
            "app serve", "mcp serve", "mcp desktop-config"}

FALLBACK_INSTRUCTIONS = (
    "antcde is the authenticated layer between you and ANT. Use these tools instead of raw HTTP calls; "
    "tokens stay in antcde. Try writes with dry_run first and set yes only when the user wants the write."
)

Runner = Callable[[List[str], Optional[str], float], Awaitable[Tuple[int, str, str]]]


def instructions() -> str:
    try:
        text = (resources.files("antcde") / "ai_instructions" / "antcde.md").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return FALLBACK_INSTRUCTIONS
    rules = text.split(catalog.MD_START.split(" (")[0])[0].strip()
    return rules.removesuffix("## Commands").strip() or FALLBACK_INSTRUCTIONS


def tool_name(path: str) -> str:
    return path.replace(" ", "_").replace("-", "_")


def _param_schema(param: Dict[str, Any]) -> Dict[str, Any]:
    base = {"string": "string", "path": "string", "choice": "string", "integer": "integer",
            "number": "number", "boolean": "boolean"}[param["type"]]
    schema: Dict[str, Any] = {"type": base}
    if param.get("choices"):
        schema["enum"] = param["choices"]
    if param["multiple"]:
        schema = {"type": "array", "items": schema}
    if param.get("help"):
        schema["description"] = param["help"]
    if param["default"] is not None and not param["multiple"]:
        schema["default"] = param["default"]
    return schema


def description(command: Dict[str, Any]) -> str:
    text = command["help"] or command["path"]
    if command.get("examples"):
        text += "\n\nCLI examples (as a tool: the same parameters by name):\n" + "\n".join(
            f"  {e}" for e in command["examples"])
    return text


def tool_for(command: Dict[str, Any]) -> types.Tool:
    properties: Dict[str, Any] = {}
    required = []
    for param in command["params"]:
        properties[param["name"]] = _param_schema(param)
        if param["required"]:
            required.append(param["name"])
    properties["profile"] = {"type": "string", "description": "Profile env/label (or a label); default: the server's"}
    properties["dry_run"] = {"type": "boolean", "description": "Do reads, show planned writes without sending them"}
    if command["writes"]:
        properties["yes"] = {"type": "boolean", "description": "Confirm the write; only when the user wants it"}
    properties["cwd"] = {"type": "string", "description": "Absolute directory to run in. Required for app and table "
                         "tools when the server does not run in the app directory (always so in Claude Desktop)"}
    destructive = command["destructive"] or command["path"].split()[-1] in ("rm", "delete")
    return types.Tool(
        name=tool_name(command["path"]),
        title=f"antcde {command['path']}",
        description=description(command),
        inputSchema={"type": "object", "properties": properties, "required": required, "additionalProperties": False},
        annotations=types.ToolAnnotations(
            title=f"antcde {command['path']}",
            readOnlyHint=not command["writes"],
            destructiveHint=destructive if command["writes"] else None,
            openWorldHint=True,
        ),
    )


def tool_commands(data: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    data = data or catalog.build()
    return {tool_name(c["path"]): c for c in data["commands"] if c["mcp"] and c["path"] not in EXCLUDED}


def argv_for(command: Dict[str, Any], arguments: Dict[str, Any], server_profile: Optional[str]) -> List[str]:
    """The antcde command line for a tool call (without the interpreter)."""
    argv = ["--json"]
    profile = arguments.get("profile") or server_profile
    if profile:
        argv += ["--profile" if "/" in profile else "--as", profile]
    if arguments.get("yes") and command["writes"]:
        argv.append("--yes")
    if arguments.get("dry_run"):
        argv.append("--dry-run")
    argv += command["path"].split()
    positional, options = [], []
    for param in command["params"]:
        if param["name"] not in arguments or arguments[param["name"]] is None:
            continue
        value = arguments[param["name"]]
        if param["kind"] == "argument":
            positional += [str(v) for v in value] if isinstance(value, list) else [str(value)]
            continue
        flag = next((f for f in param["flags"] if f.startswith("--")), param["flags"][0])
        if param["type"] == "boolean":
            if value:
                options.append(flag)
            elif param.get("negation"):
                options.append(next(f for f in param["negation"] if f.startswith("--")))
        elif param["multiple"]:
            for item in value:
                options += [flag, str(item)]
        else:
            options += [flag, str(value)]
    # Options first, then `--` so a positional value can never be read as a flag.
    return argv + options + (["--"] + positional if positional else [])


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def self_command() -> List[str]:
    """How to start antcde itself: the binary in a frozen build, else this interpreter with -m."""
    return [sys.executable] if is_frozen() else [sys.executable, "-m", "antcde"]


async def run_antcde(argv: List[str], cwd: Optional[str], timeout: float) -> Tuple[int, str, str]:
    """Run one antcde invocation in its own process; returns (exit code, stdout, stderr)."""
    env = {**os.environ, "ANTCDE_NONINTERACTIVE": "1"}
    if is_frozen():
        # A PyInstaller child of a PyInstaller process must not reuse the parent's unpacked runtime.
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    command = [*self_command(), *argv]
    try:
        if sys.platform == "win32":
            # The asyncio child-process path hangs on Windows next to the stdio server's pipe reader;
            # a blocking run in a worker thread does not.
            result = await anyio.to_thread.run_sync(lambda: subprocess.run(
                command, input=b"", capture_output=True, cwd=cwd, env=env, timeout=timeout, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW))
        else:
            with anyio.fail_after(timeout):
                result = await anyio.run_process(command, input=b"", cwd=cwd, env=env, check=False)
    except (TimeoutError, subprocess.TimeoutExpired):
        return 1, json.dumps({"error": f"antcde did not finish within {int(timeout)} s", "code": "timeout",
                              "exitCode": 1}), ""
    return result.returncode, result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")


def _result(code: int, stdout: str, stderr: str) -> types.CallToolResult:
    try:
        data = json.loads(stdout)
    except ValueError:
        data = {"error": "antcde returned no JSON", "code": "invalid_output", "exitCode": code,
                "details": {"stdout": stdout[-2000:], "stderr": stderr[-2000:]}}
    structured = data if isinstance(data, dict) else {"result": data}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(data, indent=2, ensure_ascii=False))],
        structuredContent=structured,
        isError=code != 0,
    )


def create_server(profile: Optional[str] = None, runner: Optional[Runner] = None,
                  data: Optional[Dict[str, Any]] = None) -> Server:
    commands = tool_commands(data)
    run = runner or run_antcde
    server: Server = Server("antcde", version=__version__, instructions=instructions())

    @server.list_tools()
    async def list_tools() -> List[types.Tool]:
        return [tool_for(c) for c in commands.values()]

    @server.call_tool()
    async def call_tool(name: str, arguments: Dict[str, Any]) -> types.CallToolResult:
        command = commands.get(name)
        if command is None:
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"Unknown tool {name}")],
                                        isError=True)
        cwd = arguments.get("cwd")
        if cwd and not os.path.isdir(cwd):
            error = {"error": f"cwd does not exist: {cwd}", "code": "config", "exitCode": 2}
            return _result(2, json.dumps(error), "")
        timeout = LONG_TIMEOUT if command["long_running"] else DEFAULT_TIMEOUT
        code, stdout, stderr = await run(argv_for(command, arguments, profile), cwd, timeout)
        return _result(code, stdout, stderr)

    return server


async def serve_stdio(profile: Optional[str], stdout_buffer) -> None:
    from mcp.server.stdio import stdio_server

    server = create_server(profile)
    stdout = anyio.wrap_file(io.TextIOWrapper(stdout_buffer, encoding="utf-8", write_through=True))
    async with stdio_server(stdout=stdout) as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())
