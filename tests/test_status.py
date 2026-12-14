"""Tests for `antcde app status` — read-only store overview per app × environment."""

import json

import pytest
import requests
from typer.testing import CliRunner

from antcde import cli
from antcde.commands import status as status_mod
from antcde.commands.status import (
    CellResult,
    Channel,
    LocalVersions,
    StoreClient,
    Target,
    build_targets,
    collect,
    drift_notes,
    fetch_cell,
)
from tests.helpers import FakeHttp, FakeResponse, make_client

APP_ID = "app-123"
LICENSE = "lic-1"
LICENSE_NAME = "Acme Sandbox"


@pytest.fixture(autouse=True)
def fake_license_lookup(monkeypatch):
    """Never hit ant_connect: license names come from this fake, calls are recorded."""
    calls = []

    def lookup(client):
        calls.append(client.profile.env)
        return [(LICENSE, LICENSE_NAME), ("lic-other", "Other License")]

    monkeypatch.setattr(status_mod, "list_licenses", lookup)
    return calls


# --- Helpers ---

def ok_routes(versions=None, channels=None, installs=7):
    return {
        "/versions": FakeResponse(200, versions if versions is not None else [
            {"version": "1.4.2"}, {"version": "1.4.1"},
        ]),
        "/release-channels": FakeResponse(200, {"data": channels if channels is not None else [
            {"name": "stable", "is_default": True, "active_version": {"id": "v1", "version": "1.4.1"}},
            {"name": "beta", "is_default": False, "active_version": {"id": "v2", "version": "1.4.2"}},
        ]}),
        "/impact-analysis": FakeResponse(200, {"data": {"total_install_count": installs}}),
    }


def make_target(**overrides):
    values = dict(app="form-builder", path=None, env="alpha", license_id=LICENSE,
                  app_id=APP_ID, local=LocalVersions("1.4.2", "1.4.2"))
    values.update(overrides)
    return Target(**values)


def make_app(root, name, *, dev_settings, version="1.4.2", app_config_version=None):
    """Create an app directory with package.json, app-config.json and dev-settings."""
    app = root / "apps" / name
    (app / "dev").mkdir(parents=True)
    (app / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    (app / "app-config.json").write_text(
        json.dumps({"version": app_config_version or version, "tables": []}), encoding="utf-8"
    )
    if dev_settings is not None:
        text = dev_settings if isinstance(dev_settings, str) else json.dumps(dev_settings)
        (app / "dev" / "dev-settings.json").write_text(text, encoding="utf-8")
    return {"name": name, "path": app, "source": "apps"}


def env_settings(**envs):
    return {"environments": envs, "title": "X"}


def deployed(app_id=APP_ID, license_id=LICENSE):
    return {"license": license_id, "project": "p", "store": {"app-id": app_id}}


# --- build_targets ---

class TestBuildTargets:
    def test_one_target_per_configured_env_with_all(self, tmp_path):
        app = make_app(tmp_path, "a", dev_settings=env_settings(alpha=deployed(), accept=deployed("app-2")))
        targets = build_targets([app], ["production", "alpha", "accept"], explicit_env=False)
        assert [(t.env, t.app_id) for t in targets] == [("alpha", APP_ID), ("accept", "app-2")]
        assert all(t.skip_reason is None for t in targets)

    def test_unconfigured_env_shown_only_when_explicit(self, tmp_path):
        app = make_app(tmp_path, "a", dev_settings=env_settings(alpha=deployed()))
        assert build_targets([app], ["accept"], explicit_env=False) == []
        [target] = build_targets([app], ["accept"], explicit_env=True)
        assert target.skip_reason == "not configured"

    def test_empty_app_id_is_not_deployed(self, tmp_path):
        """`antcde init` writes "app-id": "" until the first deploy."""
        app = make_app(tmp_path, "a", dev_settings=env_settings(alpha=deployed(app_id="")))
        [target] = build_targets([app], ["alpha"], explicit_env=True)
        assert target.skip_reason == "not deployed"

    def test_missing_license(self, tmp_path):
        app = make_app(tmp_path, "a", dev_settings=env_settings(alpha={"store": {"app-id": APP_ID}}))
        [target] = build_targets([app], ["alpha"], explicit_env=True)
        assert target.skip_reason == "no license"

    def test_flat_legacy_format_is_skipped(self, tmp_path):
        app = make_app(tmp_path, "a", dev_settings={"license": LICENSE, "store": {"app-id": APP_ID}})
        [target] = build_targets([app], ["production", "alpha"], explicit_env=False)
        assert target.skip_reason.startswith("legacy dev-settings")

    def test_invalid_json(self, tmp_path):
        app = make_app(tmp_path, "a", dev_settings="{not json")
        [target] = build_targets([app], ["alpha"], explicit_env=True)
        assert target.skip_reason == "invalid dev-settings.json"

    def test_reads_local_versions(self, tmp_path):
        app = make_app(tmp_path, "a", dev_settings=env_settings(alpha=deployed()),
                       version="2.0.1", app_config_version="2.0.0")
        [target] = build_targets([app], ["alpha"], explicit_env=True)
        assert target.local == LocalVersions("2.0.1", "2.0.0")


# --- fetch_cell ---

class TestFetchCell:
    def fetch(self, routes, **kwargs):
        http = FakeHttp(routes)
        result = fetch_cell(StoreClient(make_client(http)), make_target(**kwargs))
        return result, http

    def test_happy_path(self):
        result, http = self.fetch(ok_routes())
        assert result.latest == "1.4.2"
        assert result.channels == [Channel("stable", "1.4.1", True), Channel("beta", "1.4.2", False)]
        assert result.installs == 7
        assert result.errors == {}
        assert http.suffixes() == ["versions", "release-channels", "impact-analysis"]

    def test_sends_auth_and_license_headers(self):
        _, http = self.fetch(ok_routes())
        call = http.calls[0]
        assert call["url"] == f"https://api.example/api/2.0/store/apps/{APP_ID}/versions"
        assert call["headers"]["Authorization"] == "Bearer tok"
        assert call["headers"]["X-License-ID"] == LICENSE
        assert call["headers"]["User-Agent"].startswith("antcde/")

    def test_versions_in_data_envelope_and_unsorted(self):
        routes = ok_routes()
        routes["/versions"] = FakeResponse(200, {"data": [{"version": "1.4.10"}, {"version": "1.4.9"}, {"version": "1.5.0"}]})
        result, _ = self.fetch(routes)
        assert result.latest == "1.5.0"

    def test_no_versions(self):
        result, _ = self.fetch(ok_routes(versions=[]))
        assert result.latest is None
        assert "store" not in result.errors

    def test_channel_without_active_version_and_empty_list(self):
        result, _ = self.fetch(ok_routes(channels=[{"name": "beta", "active_version": None}]))
        assert result.channels == [Channel("beta", None, False)]
        result, _ = self.fetch(ok_routes(channels=[]))
        assert result.channels == []

    def test_forbidden_on_channels_keeps_other_fields(self):
        routes = ok_routes()
        routes["/release-channels"] = FakeResponse(403)
        result, http = self.fetch(routes)
        assert result.errors == {"channels": "no access"}
        assert result.latest == "1.4.2"
        assert result.installs == 7
        assert result.env_problem is None

    def test_not_found_on_versions_stops(self):
        routes = ok_routes()
        routes["/versions"] = FakeResponse(404)
        result, http = self.fetch(routes)
        assert result.errors == {"store": "not on store (stale app-id?)"}
        assert http.suffixes() == ["versions"]

    def test_unauthorized_stops_and_flags_env(self):
        routes = ok_routes()
        routes["/versions"] = FakeResponse(401)
        result, http = self.fetch(routes)
        assert result.errors == {"store": "token expired"}
        assert "antcde auth token add --env alpha" in result.env_problem
        assert len(http.calls) == 1

    def test_timeout_stops_and_flags_env(self):
        routes = ok_routes()
        routes["/versions"] = requests.Timeout("slow")
        result, http = self.fetch(routes)
        assert result.errors == {"store": "unreachable"}
        assert "unreachable" in result.env_problem
        assert len(http.calls) == 3  # a GET is retried on network errors

    def test_server_error_and_invalid_json_are_field_scoped(self):
        routes = ok_routes()
        routes["/release-channels"] = FakeResponse(500)
        routes["/impact-analysis"] = FakeResponse(200, invalid_json=True)
        result, _ = self.fetch(routes)
        assert result.errors == {"channels": "error 500", "installs": "invalid response"}
        assert result.latest == "1.4.2"

    def test_unexpected_shape_is_invalid_response(self):
        routes = ok_routes()
        routes["/impact-analysis"] = FakeResponse(200, {"data": {}})
        result, _ = self.fetch(routes)
        assert result.errors == {"installs": "invalid response"}

    def test_no_installs_skips_impact_analysis(self):
        http = FakeHttp(ok_routes())
        result = fetch_cell(StoreClient(make_client(http)), make_target(), installs=False)
        assert "impact-analysis" not in http.suffixes()
        assert result.installs is None


# --- collect ---

class TestCollect:
    def test_missing_token_makes_no_calls(self):
        [result] = collect([make_target()], {"alpha": None})
        assert result.errors == {"store": "no token"}
        assert "antcde auth token add --env alpha" in result.env_problem

    def test_skipped_target_makes_no_calls_but_keeps_local_notes(self):
        http = FakeHttp(ok_routes())
        target = make_target(skip_reason="not deployed", local=LocalVersions("1.0.1", "1.0.0"))
        [result] = collect([target], {"alpha": make_client(http)})
        assert http.calls == []
        assert result.notes == ["pkg/app-config mismatch"]

    def test_license_names_fetched_once_per_env(self, fake_license_lookup):
        targets = [make_target(app=f"app-{i}", app_id=f"id-{i}") for i in range(5)]
        targets += [make_target(app="acc", env="accept"), make_target(app="nolic", license_id=None, skip_reason="no license")]
        results = collect(targets, {"alpha": make_client(FakeHttp(ok_routes())),
                                    "accept": make_client(FakeHttp(ok_routes()), env="accept")})
        assert sorted(fake_license_lookup) == ["accept", "alpha"]
        assert {r.license_name for r in results if r.target.license_id} == {LICENSE_NAME}
        assert results[-1].license_name is None

    def test_no_lookup_without_token(self, fake_license_lookup):
        [result] = collect([make_target()], {"alpha": None})
        assert fake_license_lookup == [] and result.license_name is None

    def test_failed_lookup_falls_back(self):
        def boom(client):
            raise RuntimeError("api down")
        [result] = collect([make_target()], {"alpha": make_client(FakeHttp(ok_routes()))}, license_lookup=boom)
        assert result.license_name is None
        assert result.latest == "1.4.2"

    def test_preserves_target_order(self):
        targets = [make_target(app=f"app-{i}", app_id=f"id-{i}") for i in range(12)]
        results = collect(targets, {"alpha": make_client(FakeHttp(ok_routes()))})
        assert [r.target.app for r in results] == [t.app for t in targets]


# --- drift_notes ---

def result_with(local="1.4.2", app_config=None, latest="1.4.2", channels=None):
    target = make_target(local=LocalVersions(local, app_config or local))
    return CellResult(target=target, latest=latest, channels=channels)


class TestDriftNotes:
    def test_in_sync(self):
        assert drift_notes(result_with(channels=[Channel("stable", "1.4.2")])) == []

    def test_local_ahead(self):
        assert drift_notes(result_with(local="1.4.3")) == ["local ahead"]

    def test_store_ahead_compares_numerically(self):
        assert drift_notes(result_with(local="1.4.9", latest="1.4.10")) == ["store ahead"]

    def test_unreleased_when_latest_not_on_any_channel(self):
        assert drift_notes(result_with(channels=[Channel("stable", "1.4.1")])) == ["unreleased"]
        assert drift_notes(result_with(channels=[Channel("stable", None)])) == ["unreleased"]
        assert drift_notes(result_with(channels=[])) == ["unreleased"]

    def test_unknown_channels_are_not_unreleased(self):
        """channels=None means the call failed or was skipped — no claim either way."""
        assert drift_notes(result_with(channels=None)) == []

    def test_mismatch(self):
        assert drift_notes(result_with(local="1.4.2", app_config="1.4.1")) == [
            "pkg/app-config mismatch", "store ahead",
        ]

    def test_app_config_version_wins_over_package(self):
        """Apps that leave package.json at 0.0.0 must not read as 'store ahead'."""
        result = result_with(local="0.0.0", app_config="0.8.0", latest="0.8.0",
                             channels=[Channel("stable", "0.8.0")])
        assert drift_notes(result) == ["pkg/app-config mismatch"]

    def test_falls_back_to_package_without_app_config(self):
        target = make_target(local=LocalVersions("1.4.3", None))
        assert drift_notes(CellResult(target=target, latest="1.4.2")) == ["local ahead"]

    def test_non_semver_does_not_crash(self):
        assert drift_notes(result_with(local="dev", latest="1.0", channels=[Channel("x", "beta")])) == []


# --- CLI end-to-end ---

@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A multi-app checkout with two deployed apps and one undeployed."""
    make_app(tmp_path, "form-builder", version="1.4.3",
             dev_settings=env_settings(alpha=deployed(), accept=deployed("app-acc")))
    make_app(tmp_path, "notices", dev_settings=env_settings(alpha=deployed(app_id="")))
    (tmp_path / "apps" / "not-an-app").mkdir()
    (tmp_path / "apps" / "not-an-app" / "package.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("ANTCDE_APPS_ROOT", str(tmp_path))
    monkeypatch.setenv("ANTCDE_APP_DIRS", "apps")
    monkeypatch.setattr(status_mod, "get_current_environment", lambda: "alpha")

    http = FakeHttp(ok_routes())
    monkeypatch.setattr(status_mod, "resolve_clients", lambda envs: {
        env: (None if env == "accept" else make_client(http, env=env)) for env in envs})
    return http


def invoke(*args):
    return CliRunner().invoke(cli.app, ["app", "status", *args], env={"COLUMNS": "200"})


class TestStatusCommand:
    def test_license_column(self, checkout):
        result = invoke("--env", "all")
        assert result.exit_code == 0, result.output
        header = next(line for line in result.output.splitlines() if "App" in line and "Local" in line)
        assert "License" in header and header.index("License") < header.index("Local")
        assert LICENSE_NAME in result.output

    def test_license_column_falls_back_to_short_id(self, checkout, monkeypatch):
        def boom(client):
            raise RuntimeError("api down")
        monkeypatch.setattr(status_mod, "list_licenses", boom)
        result = invoke("--env", "alpha")
        assert result.exit_code == 0, result.output
        assert "lic-1…" in result.output and LICENSE_NAME not in result.output

    def test_table_for_all_envs(self, checkout):
        result = invoke("--env", "all")
        assert result.exit_code == 0, result.output
        out = result.output
        assert "form-builder" in out and "notices" in out
        assert "stable* 1.4.1 · beta 1.4.2" in out
        assert "local ahead" in out
        assert "not deployed" in out
        assert "no token" in out
        assert "accept: no token → antcde auth token add --env accept" in out
        assert "1 directory without dev/dev-settings.json skipped" in out

    def test_default_env_hides_env_column(self, checkout):
        result = invoke()
        assert result.exit_code == 0, result.output
        assert "Env" not in result.output
        assert "accept" not in result.output

    def test_json_output(self, checkout):
        result = invoke("form", "--env", "all", "--json", "--no-installs")
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        rows = {r["env"]: r for r in data["results"]}
        assert set(rows) == {"alpha", "accept"}
        assert rows["alpha"]["latest"] == "1.4.2"
        assert rows["alpha"]["installs"] is None
        assert rows["alpha"]["license_id"] == LICENSE
        assert rows["alpha"]["license_name"] == LICENSE_NAME
        assert rows["alpha"]["local"] == {"package": "1.4.3", "app_config": "1.4.3", "effective": "1.4.3"}
        assert rows["accept"]["errors"] == {"store": "no token"}
        assert "accept" in data["problems"]
        assert "impact-analysis" not in checkout.suffixes()

    def test_query_without_match_exits_2_with_code(self, checkout):
        result = invoke("zzz-nothing", "--json")
        assert result.exit_code == 2
        error = json.loads(result.stdout)
        assert error["code"] == "app_not_found" and "cwd" in error["hint"]

    def test_unknown_env_exits_2(self, checkout):
        result = invoke("--env", "staging", "--json")
        assert result.exit_code == 2
        error = json.loads(result.stdout)
        assert error["code"] == "unknown_env" and "Unknown environment" in error["error"]
