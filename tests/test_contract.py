"""
Contract tests over every command in the real CLI tree.

Each leaf runs with --json, no TTY, no credentials, no network and no child
processes. Whatever it fails on, it must: never prompt, exit with a known
code, and print exactly one JSON document on stdout (the error object when
the exit code is not 0).
"""

import json

import pytest
from typer.testing import CliRunner

from antcde import catalog, cli, entry
from antcde.auth import profiles
from antcde.core.globals import iter_leaves
from tests.helpers import FakeResponse

KNOWN_EXIT_CODES = {0, 1, 2, 3, 4}
LEAVES = [path for path, _ in iter_leaves(entry.build())]


def test_tree_has_the_expected_commands():
    assert ("version",) in LEAVES
    assert ("app", "deploy") in LEAVES
    assert len(LEAVES) > 15


@pytest.mark.parametrize("path", LEAVES, ids=lambda p: " ".join(p))
def test_json_contract(path, isolated):
    result = CliRunner().invoke(cli.app, [*path, "--json"])

    assert not isolated["prompt"], f"prompted: {isolated['prompt']}"
    assert not isolated["network"], f"network: {isolated['network']}"
    assert result.exit_code in KNOWN_EXIT_CODES, result.output
    doc = json.loads(result.stdout)  # raises on zero or several documents
    if result.exit_code:
        assert doc["exitCode"] == result.exit_code
        assert doc["code"] and doc["error"]
        # The reason is in the JSON (MCP does not pass stderr on), never the generic fallback.
        assert doc["code"] != "error", doc


@pytest.mark.parametrize("path", LEAVES, ids=lambda p: " ".join(p))
def test_global_options_everywhere(path):
    command = entry.build()
    for name in path:
        command = command.commands[name]
    opts = {opt for param in command.params for opt in getattr(param, "opts", [])}
    assert {"--json", "--yes", "-y", "--dry-run", "--as", "--profile", "--force"} <= opts


# --- every write refuses without --yes (exit 3) and sends nothing ---

WRITE_RECIPES = {
    "api": ["POST", "tables", "--body", "{}"],
    "app deploy": [],
    "auth profile set": ["alpha/demo", "--writes", "allow"],
    "auth profile use": ["alpha/demo"],
    "auth token rm": ["alpha/demo"],
    "table seed": [],
    "table seed-custom": [],
    "table sync": [],
}


def _app_dir(root):
    (root / "dev" / "seeds").mkdir(parents=True)
    (root / "dev" / "dev-settings.json").write_text(json.dumps({
        "environments": {"alpha": {"license": "lic", "project": "proj", "store": {"app-id": "app-1"}}},
        "title": "T", "icon": "mdi-x", "color": "#000000", "project-required": True, "categories": []}))
    (root / "app-config.json").write_text(json.dumps({"version": "1.0.0", "tables": [
        {"name": "my_table", "columns": [{"name": "c", "type": "text", "required": True},
                                         {"name": "not_in_ant_yet", "type": "text"}]}]}))
    (root / "package.json").write_text(json.dumps({"version": "1.0.0", "scripts": {"build": "x"}}))
    (root / "index.html").write_text("<html></html>")
    (root / "dev" / "seeds" / "my_table.seed.json").write_text(json.dumps([{"c": "v"}]))


def test_every_write_command_has_a_recipe():
    writes = {c["path"] for c in catalog.build()["commands"] if c["writes"]}
    assert writes == set(WRITE_RECIPES)


@pytest.mark.parametrize("path", sorted(WRITE_RECIPES))
def test_write_without_yes_exits_3(path, api, isolated, tmp_path):
    _app_dir(tmp_path)
    profiles.store_token("alpha", "demo", "tok-demo")
    api.routes.update({
        "GET projects/proj/tables": FakeResponse(200, [{"id": "t1", "name": "my_table"}]),
        "GET tables/t1/columns": FakeResponse(200, [{"id": "c1", "name": "c", "type": "text"}]),
        "POST tables/query": FakeResponse(200, {"rows": {"records": []}}),
    })
    result = CliRunner().invoke(cli.app, [*path.split(), *WRITE_RECIPES[path], "--json"])
    assert result.exit_code == 3, result.output
    assert json.loads(result.stdout)["code"] == "write_refused"
    assert [c for c in api.calls if c["method"] not in ("GET",) and not c["path"].endswith("tables/query")] == []
    assert profiles.has_token("alpha", "demo")
