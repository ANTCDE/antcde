"""Tests for build-artifact resolution in the deploy flow."""

import json

import pytest

from antcde.commands.deploy import resolve_build_zip
from antcde.core.errors import ConfigError


def make_app(tmp_path, *, app_config=None, dev_settings=None, zips=()):
    """Build a minimal app directory on disk."""
    app = tmp_path / "app"
    (app / "dist").mkdir(parents=True)
    for name in zips:
        (app / "dist" / name).write_bytes(b"PK\x05\x06" + b"\0" * 18)
    if app_config is not None:
        (app / "app-config.json").write_text(json.dumps(app_config), encoding="utf-8")
    if dev_settings is not None:
        (app / "dev").mkdir()
        (app / "dev" / "dev-settings.json").write_text(
            json.dumps(dev_settings), encoding="utf-8"
        )
    return app


class TestResolveBuildZip:
    def test_prefers_store_build_from_app_config(self, tmp_path):
        """The store.build contract from the old publish.ts wins over discovery."""
        app = make_app(
            tmp_path,
            app_config={"version": "1.0.0", "store": {"build": "./dist/collab-gis-viewer.zip"}},
            zips=["collab-gis-viewer.zip", "other.zip"],
        )
        assert resolve_build_zip(app).name == "collab-gis-viewer.zip"

    def test_dev_settings_build_used_when_app_config_has_none(self, tmp_path):
        app = make_app(
            tmp_path,
            app_config={"version": "1.0.0", "tables": []},
            dev_settings={"build": "./dist/chosen.zip"},
            zips=["chosen.zip", "ignored.zip"],
        )
        assert resolve_build_zip(app).name == "chosen.zip"

    def test_autodiscovers_single_zip(self, tmp_path):
        """Most apps declare no build path; a lone zip in dist/ is unambiguous."""
        app = make_app(
            tmp_path,
            app_config={"version": "1.0.0", "tables": []},
            zips=["collab-app-form-builder.zip"],
        )
        assert resolve_build_zip(app).name == "collab-app-form-builder.zip"

    def test_store_block_without_build_key_falls_through(self, tmp_path):
        """A store block carrying only ids must not block discovery."""
        app = make_app(
            tmp_path,
            app_config={"store": {"id": {"alpha": "abc"}}},
            zips=["only.zip"],
        )
        assert resolve_build_zip(app).name == "only.zip"

    def test_ambiguous_zips_raise(self, tmp_path):
        app = make_app(tmp_path, zips=["a.zip", "b.zip"])
        with pytest.raises(ConfigError):
            resolve_build_zip(app)

    def test_declared_but_missing_raises(self, tmp_path):
        app = make_app(tmp_path, app_config={"store": {"build": "./dist/nope.zip"}})
        with pytest.raises(ConfigError):
            resolve_build_zip(app)

    def test_no_zip_raises(self, tmp_path):
        app = make_app(tmp_path, app_config={"version": "1.0.0", "tables": []})
        with pytest.raises(ConfigError):
            resolve_build_zip(app)

    def test_missing_dist_raises(self, tmp_path):
        app = tmp_path / "bare"
        app.mkdir()
        with pytest.raises(ConfigError):
            resolve_build_zip(app)

    def test_malformed_app_config_falls_through_to_discovery(self, tmp_path):
        """Invalid JSON is reported by structural validation, not here."""
        app = make_app(tmp_path, zips=["only.zip"])
        (app / "app-config.json").write_text("{not json", encoding="utf-8")
        assert resolve_build_zip(app).name == "only.zip"


# --- the deploy command ---

import hashlib
import io
import zipfile as zipmod

from typer.testing import CliRunner

from antcde import cli
from antcde.commands import deploy as deploy_mod
from antcde.commands.deploy import changelog_has_entry
from tests.helpers import FakeResponse

CAT_1 = "11111111-1111-4111-8111-111111111111"
CAT_2 = "22222222-2222-4222-8222-222222222222"
APP_ID = "aaaaaaaa-0000-4000-8000-000000000001"


def dev_settings(app_id="", **extra):
    settings = {
        "environments": {"alpha": {"license": "lic-1", "project": "p-1", "store": {"app-id": app_id}}},
        "title": "Widget", "icon": "mdi-widget", "color": "#123456", "project-required": True,
        "categories": [CAT_1],
    }
    settings.update(extra)
    return settings


@pytest.fixture
def app(tmp_path, monkeypatch, api):
    """An app in cwd whose `pnpm build` is simulated; returns a small handle."""
    root = tmp_path / "widget"
    (root / "dev").mkdir(parents=True)
    (root / "index.html").write_text("<html></html>")
    state = {"version": "1.0.0", "changelog": None, "builds": 0, "settings": dev_settings()}

    def write():
        (root / "package.json").write_text(json.dumps({"version": state["version"], "scripts": {"build": "x"}}))
        (root / "app-config.json").write_text(json.dumps({"version": state["version"], "tables": []}))
        (root / "dev" / "dev-settings.json").write_text(json.dumps(state["settings"], indent=4))

    def build(app_path):
        state["builds"] += 1
        version = json.loads((app_path / "app-config.json").read_text())["version"]
        (app_path / "dist").mkdir(exist_ok=True)
        with zipmod.ZipFile(app_path / "dist" / "widget.zip", "w") as zf:
            zf.writestr("index.html", "<html></html>")
            zf.writestr("app-config.json", json.dumps({"version": version, "tables": []}))
            zf.writestr("build-number.txt", str(state["builds"]))
            if state["changelog"]:
                zf.writestr("CHANGELOG.md", state["changelog"])

    monkeypatch.setattr(deploy_mod, "_build_app", build)
    monkeypatch.chdir(root)
    api.routes["POST store/apps"] = FakeResponse(201, {"data": {"id": APP_ID, "title": "Widget"}})
    api.routes["GET store/app-categories"] = FakeResponse(200, {"data": [
        {"id": CAT_1, "name": "Data Management"}, {"id": CAT_2, "name": "Planning"}]})
    api.routes[f"POST store/apps/{APP_ID}/versions"] = lambda call: FakeResponse(201, {"data": {
        "id": APP_ID, "versions": [{"id": "ver-1", "version": state["version"]}]}})

    class Handle:
        path = root

        def settings(self):
            return json.loads((root / "dev" / "dev-settings.json").read_text())

    handle = Handle()
    handle.state = state
    handle.write = write
    write()
    return handle


def deploy(*args):
    return CliRunner().invoke(cli.app, ["app", "deploy", *args])


def posts(http):
    return [c for c in http.calls if c["method"] == "POST"]


class TestDeployNewApp:
    def test_creates_app_then_uploads_multipart(self, app, api):
        result = deploy("--yes", "--release-notes", "First release", "--json")
        assert result.exit_code == 0, result.output
        create, upload = posts(api)
        assert create["json"] == {"title": "Widget", "icon": "mdi-widget", "color": "#123456",
                                  "category_ids": [CAT_1], "supported_scopes": ["project"]}
        assert create["headers"]["X-License-ID"] == "lic-1"
        assert upload["path"].endswith(f"/store/apps/{APP_ID}/versions")
        name, content, ctype = upload["files"]["build"]
        assert name == "widget.zip" and ctype == "application/zip" and content.startswith(b"PK")
        assert upload["data"] == {"release_notes": "First release"}
        assert upload["headers"]["X-Idempotency-Key"] == f"antcde-{APP_ID}-{hashlib.sha256(content).hexdigest()[:40]}"
        assert upload["timeout"] == (10, 600)
        assert app.settings()["environments"]["alpha"]["store"]["app-id"] == APP_ID
        doc = json.loads(result.stdout)
        assert doc == {**doc, "appId": APP_ID, "version": "1.0.0", "versionId": "ver-1", "environment": "alpha",
                       "profile": "alpha/default", "created": True, "released": False}

    def test_category_flag_and_license_scope(self, app, api):
        app.state["settings"] = dev_settings(categories=[], **{"project-required": False, "tagline": "Hi"})
        app.write()
        result = deploy("--yes", "--release-notes", "x", "--category", CAT_2)
        assert result.exit_code == 0, result.output
        create = posts(api)[0]["json"]
        assert create["category_ids"] == [CAT_2] and create["supported_scopes"] == ["license"]
        assert create["tagline"] == "Hi"

    def test_missing_categories_lists_choices(self, app, api):
        app.state["settings"] = dev_settings(categories=[])
        app.write()
        result = deploy("--yes", "--release-notes", "x", "--json")
        assert result.exit_code == 2
        doc = json.loads(result.stdout)
        assert doc["details"]["choices"] == [{"value": CAT_1, "label": "Data Management"},
                                             {"value": CAT_2, "label": "Planning"}]
        assert "--category" in doc["hint"] and posts(api) == []
        cats = next(c for c in api.calls if c["path"].endswith("app-categories"))
        assert cats["params"] == {"assignable": 1}

    def test_invalid_category(self, app):
        assert deploy("--yes", "--release-notes", "x", "--category", "nope").exit_code == 2


class TestPreflight:
    def test_missing_icon_is_an_error(self, app, api):
        app.state["settings"] = dev_settings(icon="")
        app.write()
        result = deploy("--yes", "--release-notes", "x", "--json")
        assert result.exit_code == 2 and json.loads(result.stdout)["code"] == "preflight"
        assert app.state["builds"] == 0 and posts(api) == []

    def test_release_notes_required_before_upload(self, app, api):
        result = deploy("--yes", "--json")
        assert result.exit_code == 2
        assert "release notes missing" in json.dumps(json.loads(result.stdout)["details"])
        assert posts(api) == []

    def test_changelog_entry_replaces_release_notes(self, app, api):
        app.state["changelog"] = "# Changelog\n\n### v1.0.0\n\n#### Features\n- first\n\n### v0.9.0\n- old\n"
        result = deploy("--yes")
        assert result.exit_code == 0, result.output
        assert posts(api)[-1]["data"] is None

    def test_notes_file(self, app, api, tmp_path):
        notes = tmp_path / "notes.md"
        notes.write_text("From a file\n")
        assert deploy("--yes", "--release-notes-file", str(notes)).exit_code == 0
        assert posts(api)[-1]["data"] == {"release_notes": "From a file"}

    def test_uuid_columns_are_valid(self, app, api):
        (app.path / "app-config.json").write_text(json.dumps({"version": "1.0.0", "tables": [
            {"name": "t", "columns": [{"name": "ref", "type": "uuid"}]}]}))
        assert deploy("--yes", "--release-notes", "x").exit_code == 0

    def test_without_yes_nothing_is_built(self, app, api):
        result = deploy("--release-notes", "x", "--json")
        assert result.exit_code == 3
        assert app.state["builds"] == 0 and posts(api) == []


class TestExistingApp:
    def test_only_uploads_with_a_stable_key_per_build(self, app, api):
        app.state["settings"] = dev_settings(app_id=APP_ID)
        app.write()
        assert deploy("--yes", "--release-notes", "x").exit_code == 0
        assert deploy("--yes", "--release-notes", "x").exit_code == 0
        uploads = posts(api)
        assert all(u["path"].endswith("/versions") for u in uploads) and len(uploads) == 2
        keys = [u["headers"]["X-Idempotency-Key"] for u in uploads]
        # every simulated build differs (build-number.txt), so each gets its own key
        assert keys[0] != keys[1] and all(k.startswith(f"antcde-{APP_ID}-") for k in keys)

    def test_conflict_without_flag_is_version_exists(self, app, api):
        app.state["settings"] = dev_settings(app_id=APP_ID)
        app.write()
        api.routes[f"POST store/apps/{APP_ID}/versions"] = FakeResponse(422, {
            "message": "The given data was invalid.",
            "errors": {"build": ["Version 1.0.0 already exists for this app. Bump the `version` property."]}})
        result = deploy("--yes", "--release-notes", "x", "--json")
        assert result.exit_code == 1
        doc = json.loads(result.stdout)
        assert doc["code"] == "version_exists" and doc["status"] == 422 and "--bump-on-conflict" in doc["hint"]

    def test_bump_on_conflict_rebuilds_and_retries(self, app, api):
        app.state["settings"] = dev_settings(app_id=APP_ID)
        app.write()
        conflict = FakeResponse(400, {"message": "Version 1.0.0 already exists for this app."})

        def respond(call):
            app.state["version"] = json.loads((app.path / "app-config.json").read_text())["version"]
            if app.state["version"] == "1.0.0":
                return conflict
            return FakeResponse(201, {"data": {"versions": [{"id": "ver-2", "version": app.state["version"]}]}})

        api.routes[f"POST store/apps/{APP_ID}/versions"] = respond
        result = deploy("--yes", "--release-notes", "x", "--bump-on-conflict", "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["version"] == "1.0.1" and doc["versionId"] == "ver-2" and app.state["builds"] == 2
        assert json.loads((app.path / "package.json").read_text())["version"] == "1.0.1"


class TestDryRun:
    def test_builds_and_validates_but_sends_nothing(self, app, api):
        result = deploy("--dry-run", "--release-notes", "x", "--json")
        assert result.exit_code == 0, result.output
        assert posts(api) == [] and app.state["builds"] == 1
        doc = json.loads(result.stdout)
        assert doc["dryRun"] and doc["appId"] is None
        create, upload = doc["planned"]
        assert create["url"].endswith("/store/apps") and create["body"]["category_ids"] == [CAT_1]
        assert upload["body"]["build"]["name"] == "widget.zip" and len(upload["body"]["build"]["sha256"]) == 64
        assert upload["headers"]["Authorization"] == "Bearer ***"
        assert app.settings()["environments"]["alpha"]["store"]["app-id"] == ""


class TestChangelog:
    @pytest.mark.parametrize("text, version, expected", [
        ("### v1.2.0\n- a\n", "1.2.0", True),
        ("## [1.2.0] - 2026-01-01\n- a\n", "1.2.0", True),
        ("### v1.2\n- a\n", "1.2.0", True),
        ("### v1.2.0\n\n### v1.1.0\n- old\n", "1.2.0", False),
        ("### v1.1.0\n- a\n", "1.2.0", False),
        ("### v1.2.0\n- a\n### v1.2.0\n- b\n", "1.2.0", False),
        ("Release v1.2.0 was great", "1.2.0", False),
    ])
    def test_entry(self, text, version, expected):
        assert changelog_has_entry(text, version) is expected


class TestConnect:
    def test_connect_command_and_hidden_alias(self):
        result = CliRunner().invoke(cli.app, ["app", "--help"])
        assert " connect " in result.stdout and " publish " not in result.stdout and " update " not in result.stdout
        assert " reconnect " not in CliRunner().invoke(cli.app, ["app", "sync", "--help"]).stdout
