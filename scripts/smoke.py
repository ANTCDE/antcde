"""
Smoke test for a built antcde binary (CI, after PyInstaller).

    python scripts/smoke.py dist/antcde/antcde [--version 0.2.0] [--timings]

Checks, without credentials or network:
1. `antcde version --json` reports the expected version (package metadata bundled)
2. `antcde help --json` is the full catalog; `antcde help --claude-md` reads package data
3. `antcde mcp serve` over stdio: initialize (instructions from the bundled antcde.md),
   list_tools, and call_tool("version"), which starts the binary again as a child
Needs the `mcp` package in the Python that runs this script.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import List


def run(binary: str, args: List[str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTCDE_")}
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=120, env=env)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")
    print(f"ok   {message}")


async def mcp_session(binary: str, version: str, timings: bool) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=binary, args=["mcp", "serve"], cwd=tempfile.gettempdir())
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            check("antcde auth whoami" in (init.instructions or ""), "mcp initialize: instructions from antcde.md")
            tools = [t.name for t in (await session.list_tools()).tools]
            check("version" in tools and "app_deploy" in tools, f"mcp list_tools: {len(tools)} tools")
            started = time.perf_counter()
            result = await session.call_tool("version", {})
            elapsed = time.perf_counter() - started
            data = json.loads(result.content[0].text)
            check(not result.isError and data.get("version") == version,
                  f"mcp call_tool version (child process): {data}")
            if timings:
                print(f"time call_tool version: {elapsed:.2f} s")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("binary")
    parser.add_argument("--version", help="expected version (default: what the binary reports)")
    parser.add_argument("--timings", action="store_true", help="print start-up and tool-call times")
    args = parser.parse_args()
    binary = os.path.abspath(args.binary)

    started = time.perf_counter()
    result = run(binary, ["version", "--json"])
    elapsed = time.perf_counter() - started
    check(result.returncode == 0, f"antcde version exits 0 ({result.stderr.strip()[-300:]})")
    version = json.loads(result.stdout)["version"]
    check(version == (args.version or version) and "unknown" not in version, f"antcde version = {version}")
    if args.timings:
        print(f"time antcde version: {elapsed:.2f} s")

    result = run(binary, ["help", "--json"])
    catalog = json.loads(result.stdout)
    check(result.returncode == 0 and len(catalog["commands"]) > 20, f"antcde help --json: {len(catalog['commands'])} commands")
    result = run(binary, ["help", "--claude-md"])
    check(result.returncode == 0 and "antcde" in result.stdout, "antcde help --claude-md (package data)")

    import anyio

    anyio.run(mcp_session, binary, version, args.timings)
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
