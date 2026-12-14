"""`antcde help`: the command catalog for humans, scripts and AI."""

from importlib import resources

import typer

from antcde import catalog
from antcde.core.clicompat import get_current_context
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.logging_config import get_console

console = get_console()


def claude_md_snippet() -> str:
    return (resources.files("antcde") / "ai_instructions" / "claude-md-snippet.md").read_text(encoding="utf-8")


@antcde_command(examples=[
    "antcde help --json",
    "antcde help --claude-md >> CLAUDE.md",
])
def help_command(
    claude_md: bool = typer.Option(False, "--claude-md", help="Print the CLAUDE.md section for app repos "
                                                              "(e.g. antcde help --claude-md >> CLAUDE.md)"),
):
    """
    List every command. With --json: the full catalog (parameters, write and
    MCP flags, exit codes, error contract, profile precedence).
    """
    if claude_md:
        snippet = claude_md_snippet()
        emit({"claudeMd": snippet}, human=lambda: typer.echo(snippet, nl=False))
        return
    data = catalog.build(get_current_context().find_root().command)

    def human():
        for command in data["commands"]:
            first = catalog.summary(command["help"])
            mark = " [yellow](writes)[/yellow]" if command["writes"] else ""
            console.print(f"  [cyan]antcde {command['path']}[/cyan]  {first}{mark}")
        console.print("\n  [dim]Details: antcde <command> --help · machine-readable: antcde help --json[/dim]")

    emit(data, human=human)
