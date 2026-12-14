"""Tests for `antcde app link` — linking local apps to store apps via dev-settings.json."""

import json
from urllib.parse import urlparse

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.commands import link as link_mod
from antcde.commands.link import (
    Decision,
    DecisionError,
    EnvDecisions,
    LocalApp,
    StoreApp,
    _UNSET,
    apply_changes,
    build_store_index,
    detect_format,
    flag_double_claims,
    load_decisions,
    load_local_app,
    local_keys,
    match_app,
    norm,
    parse_decisions,
    plan_changes,
    render_json,
    write_json_preserving,
)
from antcde.commands.status import StoreClient
from tests.helpers import FakeResponse, make_client

SANDBOX = "lic-sandbox"
GROUP = "lic-group"
TRAINING = "lic-training"
PROJECT = "proj-pva"


# --- Helpers ---

def make_app(root, name, *, app_config=None, dev_settings=None, pkg_name=None, raw_settings=None):
    app = root / "apps" / name
    app.mkdir(parents=True)
    (app / "package.json").write_text(json.dumps({"name": pkg_name or name, "version": "1.0.0"}), encoding="utf-8")
    if app_config is not False:
        (app / "app-config.json").write_text(json.dumps(app_config or {"version": "1.0.0", "tables": []}), encoding="utf-8")
    if dev_settings is not None or raw_settings is not None:
        (app / "dev").mkdir()
        text = raw_settings if raw_settings is not None else json.dumps(dev_settings, indent=4)
        (app / "dev" / "dev-settings.json").write_bytes(text.encode("utf-8"))
    return {"name": name, "path": app, "source": "apps"}


def settings(env="production", license=SANDBOX, project=PROJECT, app_id="", **top):
    data = {"environments": {env: {"license": license, "project": project, "store": {"app-id": app_id}}}}
    data.update({"title": "X", "icon": "mdi-x", "color": "#000000", "project-required": True})
    data.update(top)
    return data


def store_app(app_id, title, license=SANDBOX, **kw):
    return StoreApp(id=app_id, title=title, license=license, **kw)


def index_of(*apps):
    return {a.id: a for a in apps}


@pytest.fixture(autouse=True)
def _naming_convention(monkeypatch):
    """The test apps follow an organisation's own prefixes (ca_widget, acme-…), set like a user would."""
    monkeypatch.setenv("ANTCDE_APP_PREFIXES", "ca_, ca-,acme-")


def local(tmp_path, name="ca_widget", **kw):
    return load_local_app(make_app(tmp_path, name, **kw))


ENV_DEC = EnvDecisions(default_license=SANDBOX, default_project=PROJECT)


# --- norm / local_keys ---

class TestNorm:
    @pytest.mark.parametrize("value,expected", [
        ("ca_otl-manager", "otlmanager"),
        ("@acme/app-tasks", "tasks"),
        ("@acme/acme-wkb-library", "wkblibrary"),
        ("acme-sales-catalog", "salescatalog"),
        ("Meeting Notes (Intern)", "meetingnotesintern"),
        (None, ""),
    ])
    def test_norm(self, value, expected):
        assert norm(value) == expected

    def test_only_generic_prefixes_without_the_variable(self, monkeypatch):
        monkeypatch.delenv("ANTCDE_APP_PREFIXES")
        assert norm("@acme/app-tasks") == "tasks"
        assert norm("ca_otl-manager") == "caotlmanager"

    def test_local_keys_cover_all_sources(self, tmp_path):
        app = local(tmp_path, "ca_widget", pkg_name="@acme/app-gadget",
                    app_config={"title": "Wonder Tool", "store": {"title": "Store Name"}},
                    dev_settings=settings(title="Settings Title"))
        assert local_keys(app) == {"widget", "gadget", "wondertool", "storename", "settingstitle"}


# --- decision file ---

class TestDecisions:
    def test_valid_file(self, tmp_path):
        path = tmp_path / "map.json"
        path.write_text(json.dumps({"production": {
            "defaults": {"license": SANDBOX, "project": PROJECT},
            "apps": {
                "ca_a": {"app_id": "id-1", "license": GROUP, "override": ["license"], "comment": "x"},
                "ca_b": {"app_id": None},
                "ca_c": {"needs_decision": "license?"},
            },
        }}), encoding="utf-8")
        dec = load_decisions(path)["production"]
        assert dec.default_license == SANDBOX and dec.default_project == PROJECT
        assert dec.apps["ca_a"].app_id == "id-1" and dec.apps["ca_a"].override == {"license"}
        assert dec.apps["ca_b"].app_id is None and dec.apps["ca_b"].license is _UNSET
        assert dec.apps["ca_c"].needs_decision == "license?"

    @pytest.mark.parametrize("data,message", [
        ([], "top level"),
        ({"staging": {}}, "unknown environment"),
        ({"production": {"apps": {"x": {"appid": "1"}}}}, "unknown key"),
        ({"production": {"apps": {"x": {"override": ["project"]}}}}, "can be overridden"),
        ({"production": {"defaults": {"tenant": "x"}}}, "defaults"),
        ({"production": {"apps": {"x": {"app_id": 5}}}}, "expected a string"),
    ])
    def test_invalid(self, data, message):
        with pytest.raises(DecisionError, match=message):
            parse_decisions(data)

    def test_invalid_json(self, tmp_path):
        path = tmp_path / "map.json"
        path.write_text("{nope", encoding="utf-8")
        with pytest.raises(DecisionError, match="not valid JSON"):
            load_decisions(path)


# --- matching ---

class TestMatchApp:
    def test_verified(self, tmp_path):
        app = local(tmp_path, dev_settings=settings(app_id="id-1"))
        m = match_app(app, "production", index_of(store_app("id-1", "Whatever")), None)
        assert m.level == "verified" and m.app.id == "id-1"

    def test_stale(self, tmp_path):
        app = local(tmp_path, dev_settings=settings(app_id="id-gone"))
        assert match_app(app, "production", index_of(store_app("id-1", "Widget")), None).level == "stale"

    def test_exact(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        m = match_app(app, "production", index_of(store_app("id-1", "Widget"), store_app("id-2", "Other")), None)
        assert m.level == "exact" and m.app.id == "id-1"

    def test_ambiguous_resolved_by_dev_settings_license(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings(license=GROUP))
        idx = index_of(store_app("id-1", "Widget"), store_app("id-2", "Widget", license=GROUP))
        m = match_app(app, "production", idx, None)
        assert m.level == "exact" and m.app.id == "id-2"

    def test_ambiguous_without_license(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        idx = index_of(store_app("id-1", "Widget"), store_app("id-2", "Widget", license=GROUP))
        m = match_app(app, "production", idx, None)
        assert m.level == "ambiguous" and len(m.candidates) == 2

    def test_fuzzy(self, tmp_path):
        app = local(tmp_path, "ca_meeting-notes")
        m = match_app(app, "production", index_of(store_app("id-1", "Meeting Notes (Intern)")), None)
        assert m.level == "fuzzy" and m.candidates[0].id == "id-1"

    def test_none(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        assert match_app(app, "production", index_of(store_app("id-1", "Completely Different")), None).level == "none"

    def test_decided_uuid_beats_fuzzy(self, tmp_path):
        app = local(tmp_path, "ca_meeting-notes")
        idx = index_of(store_app("id-1", "Meeting Notes (Intern)", license=GROUP))
        m = match_app(app, "production", idx, Decision(app_id="id-1"))
        assert m.level == "decided" and m.app.license == GROUP

    def test_decided_null(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        m = match_app(app, "production", index_of(store_app("id-1", "Widget")), Decision(app_id=None))
        assert m.level == "decided" and m.app is None

    def test_decided_unknown_uuid_is_error(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        assert match_app(app, "production", {}, Decision(app_id="id-x")).level == "error"

    def test_double_claim(self, tmp_path):
        a = local(tmp_path, "ca_widget")
        b = local(tmp_path, "ca_widget-two", app_config={"title": "Widget"})
        idx = index_of(store_app("id-1", "Widget"))
        matches = {x.name: match_app(x, "production", idx, None) for x in (a, b)}
        flag_double_claims(matches)
        assert {m.level for m in matches.values()} == {"ambiguous"}
        assert "claimed by" in matches["ca_widget"].note


# --- planning ---

class TestPlanChanges:
    def plan(self, app, idx, decision=None, env_dec=ENV_DEC):
        m = match_app(app, "production", idx, decision)
        return plan_changes(app, "production", m, decision, env_dec)

    def test_create_with_store_link(self, tmp_path):
        app = local(tmp_path, "ca_widget", app_config={"store": {"title": "Widget!", "icon": "mdi-w", "project_required": False}})
        row = self.plan(app, index_of(store_app("id-1", "Widget!", license=GROUP, color="#123456")))
        assert row.action == "create"
        s = row.new_settings
        assert list(s) == ["environments", "title", "icon", "color", "project-required", "categories"]
        assert s["categories"] == []
        assert list(s["environments"]["production"]) == ["license", "project", "store"]
        assert s["environments"]["production"] == {"license": GROUP, "project": "", "store": {"app-id": "id-1"}}
        assert (s["title"], s["icon"], s["color"], s["project-required"]) == ("Widget!", "mdi-w", "#123456", False)
        assert "project empty" in row.notes

    def test_create_without_match_uses_defaults(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        row = self.plan(app, {})
        s = row.new_settings
        assert s["environments"]["production"] == {"license": SANDBOX, "project": PROJECT, "store": {"app-id": ""}}
        assert (s["title"], s["icon"], s["color"], s["project-required"]) == ("widget", "mdi-plus", "#06D6A0", True)

    def test_fill_only_empty_fields(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings(project="proj-other", initialize_git=False))
        row = self.plan(app, index_of(store_app("id-1", "Widget")))
        assert row.action == "fill"
        entry = row.new_settings["environments"]["production"]
        assert entry == {"license": SANDBOX, "project": "proj-other", "store": {"app-id": "id-1"}}
        assert row.new_settings["initialize_git"] is False
        assert row.changes == ["app-id ← id-1…"]

    def test_sandbox_project_rule(self, tmp_path):
        sandbox = local(tmp_path, "ca_a", dev_settings=settings(project="", app_id="id-1"))
        group = local(tmp_path, "ca_b", dev_settings=settings(license=GROUP, project="", app_id="id-2"))
        idx = index_of(store_app("id-1", "A"), store_app("id-2", "B", license=GROUP))
        assert self.plan(sandbox, idx).new_settings["environments"]["production"]["project"] == PROJECT
        row = self.plan(group, idx)
        assert row.action == "keep" and "project empty" in row.notes

    def test_license_mismatch_without_override_needs_decision(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings())
        row = self.plan(app, index_of(store_app("id-1", "Widget", license=TRAINING)))
        assert row.action == "needs decision"
        assert "add \"override\"" in row.notes[0]
        assert row.new_settings is None

    def test_license_override_reports_change_and_warns_about_project(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings())
        decision = Decision(app_id="id-1", license=TRAINING, override={"license"})
        row = self.plan(app, index_of(store_app("id-1", "Widget", license=TRAINING)), decision)
        assert row.action == "change"
        assert row.overrides == [("license", SANDBOX, TRAINING)]
        entry = row.new_settings["environments"]["production"]
        assert entry["license"] == TRAINING and entry["store"]["app-id"] == "id-1"
        assert entry["project"] == PROJECT
        assert any("antcde app sync reconnect" in n for n in row.notes)

    def test_existing_app_id_never_replaced(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings(app_id="id-1"))
        idx = index_of(store_app("id-1", "Widget"), store_app("id-2", "Other"))
        row = self.plan(app, idx, Decision(app_id="id-2"))
        assert row.action == "needs decision" and row.new_settings is None

    def test_fuzzy_without_decision_touches_nothing(self, tmp_path):
        app = local(tmp_path, "ca_meeting-notes")
        row = self.plan(app, index_of(store_app("id-1", "Meeting Notes (Intern)")))
        assert row.action == "needs decision" and row.new_settings is None
        assert "Meeting Notes (Intern)" in row.notes[0]

    def test_needs_decision_from_file(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings(license=""))
        row = self.plan(app, {}, Decision(needs_decision="which license?"))
        assert row.action == "needs decision" and row.notes == ["which license?"]

    def test_decided_null_keeps_existing(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings())
        row = self.plan(app, index_of(store_app("id-1", "Widget")), Decision(app_id=None))
        assert row.action == "keep"

    def test_other_envs_untouched(self, tmp_path):
        data = settings()
        data["environments"]["accept"] = {"license": "lic-acc", "project": "p", "store": {"app-id": ""}}
        app = local(tmp_path, "ca_widget", dev_settings=data)
        row = self.plan(app, index_of(store_app("id-1", "Widget")))
        assert row.new_settings["environments"]["accept"] == data["environments"]["accept"]

    def test_stale_is_skipped(self, tmp_path):
        app = local(tmp_path, "ca_widget", dev_settings=settings(app_id="id-gone"))
        row = self.plan(app, {})
        assert row.action == "skip" and row.new_settings is None

    def test_legacy_and_invalid_settings(self, tmp_path):
        legacy = local(tmp_path, "ca_a", dev_settings={"license": SANDBOX})
        broken = local(tmp_path, "ca_b", raw_settings="{nope")
        assert self.plan(legacy, {}).action == "skip"
        assert self.plan(broken, {}).action == "error"


# --- formatting ---

class TestFormatting:
    @pytest.mark.parametrize("newline,indent,trailing", [
        ("\r\n", 2, False), ("\n", 4, True), ("\n", 2, True), ("\r\n", 4, True),
    ])
    def test_round_trip(self, newline, indent, trailing):
        data = {"environments": {"production": {"license": "x", "store": {"app-id": ""}}}, "title": "é"}
        text = json.dumps(data, indent=indent, ensure_ascii=False).replace("\n", newline) + (newline if trailing else "")
        assert render_json(json.loads(text), detect_format(text)) == text

    def test_ascii_escapes_preserved(self):
        text = json.dumps({"title": "Embodied CO₂"}, indent=4)
        assert "\\u" in text
        assert render_json(json.loads(text), detect_format(text)) == text

    def test_write_preserving_and_new_file(self, tmp_path):
        existing = tmp_path / "a" / "dev-settings.json"
        existing.parent.mkdir()
        original = '{\r\n  "title": "A"\r\n}'
        existing.write_bytes(original.encode())
        write_json_preserving(existing, {"title": "A", "icon": "mdi-a"}, original)
        assert existing.read_bytes() == b'{\r\n  "title": "A",\r\n  "icon": "mdi-a"\r\n}'

        new = tmp_path / "b" / "dev" / "dev-settings.json"
        write_json_preserving(new, {"title": "B"}, None)
        assert new.read_bytes() == b'{\n    "title": "B"\n}\n'
        assert not list(new.parent.glob(".dev-settings.*"))


# --- store index ---

class FakeStoreHttp:
    """Answers GET /store/apps?store_mode=owned&publisher=<lic> from a dict of license → apps."""

    def __init__(self, owned, statuses=None):
        self.owned = owned
        self.statuses = statuses or {}
        self.calls = []

    def request(self, method, url, params=None, headers=None, **kwargs):
        assert urlparse(url).path.endswith("/api/2.0/store/apps")
        lic = params["publisher"]
        self.calls.append((lic, headers.get("X-License-ID"), [params.get("store_mode")]))
        if lic in self.statuses:
            return FakeResponse(self.statuses[lic])
        return FakeResponse(200, {"data": [
            {"id": a[0], "title": a[1], "license": {"id": lic}, "icon": "mdi-s", "color": "#111111"}
            for a in self.owned.get(lic, [])
        ]})


class TestStoreIndex:
    def test_builds_index_and_reports_errors(self):
        http = FakeStoreHttp({SANDBOX: [("id-1", "Widget")], GROUP: [("id-2", "Tasks (Intern)")]},
                             statuses={TRAINING: 403})
        client = StoreClient(make_client(http))
        index, errors = build_store_index(client, [(SANDBOX, "Sandbox"), (GROUP, "Group"), (TRAINING, "Training")])
        assert set(index) == {"id-1", "id-2"}
        assert index["id-2"].license == GROUP and index["id-2"].icon == "mdi-s"
        assert errors == ["Training: forbidden 403"]
        assert all(lic == hdr and mode == ["owned"] for lic, hdr, mode in http.calls)


# --- CLI end-to-end ---

@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """Checkout with: exact match (no settings), verified, override case, fuzzy, no match, worker."""
    make_app(tmp_path, "ca_widget")
    make_app(tmp_path, "ca_verified", dev_settings=settings(app_id="id-ver"))
    make_app(tmp_path, "ca_geo", raw_settings=json.dumps(settings(), indent=2).replace("\n", "\r\n"))
    make_app(tmp_path, "ca_meeting-notes", dev_settings=settings(license=GROUP, project="proj-g"))
    make_app(tmp_path, "ca_lonely")
    make_app(tmp_path, "ca_worker", app_config=False)

    monkeypatch.setenv("ANTCDE_APPS_ROOT", str(tmp_path))
    monkeypatch.setenv("ANTCDE_APP_DIRS", "apps")
    monkeypatch.setattr(link_mod, "get_current_environment", lambda: "production")
    monkeypatch.setattr(link_mod, "resolve_clients", lambda envs: {
        e: (make_client(http, env=e) if e == "production" else None) for e in envs})
    monkeypatch.setattr(link_mod, "list_licenses", lambda client: [
        (SANDBOX, "Sandbox"), (GROUP, "Group"), (TRAINING, "Training")])
    http = FakeStoreHttp({
        SANDBOX: [("id-widget", "Widget"), ("id-ver", "Verified")],
        GROUP: [("id-mn", "Meeting Notes (Intern)")],
        TRAINING: [("id-geo", "Geo")],
    })

    decisions = tmp_path / "map.json"
    decisions.write_text(json.dumps({"production": {
        "defaults": {"license": SANDBOX, "project": PROJECT},
        "apps": {
            "ca_geo": {"app_id": "id-geo", "license": TRAINING, "override": ["license"]},
            "ca_meeting-notes": {"app_id": "id-mn"},
        },
    }}), encoding="utf-8")
    return tmp_path, decisions


def invoke(*args):
    return CliRunner().invoke(cli.app, ["app", "link", *args], env={"COLUMNS": "250"})


def snapshot(root):
    return {p: p.read_bytes() for p in sorted(root.glob("apps/*/dev/dev-settings.json"))}


class TestLinkCommand:
    def test_dry_run_writes_nothing(self, checkout):
        root, decisions = checkout
        before = snapshot(root)
        result = invoke("--map", str(decisions))
        assert result.exit_code == 0, result.output
        assert snapshot(root) == before
        assert "Dry run: nothing written" in result.output
        assert "skipped (no app-config.json): ca_worker" in result.output
        assert "Overrides" in result.output
        assert "ca_geo [production] license: Sandbox (lic-sand) → Training (lic-trai)" in result.output
        assert "2 create, 1 fill, 1 change, 1 keep" in result.output

    def test_without_map_fuzzy_needs_decision(self, checkout):
        root, _ = checkout
        result = invoke()
        assert result.exit_code == 0, result.output
        assert "needs decision" in result.output and "Meeting Notes (Intern)" in result.output

    def test_write_then_idempotent(self, checkout):
        root, decisions = checkout
        result = invoke("--map", str(decisions), "--write")
        assert result.exit_code == 0, result.output
        assert "4 files written" in result.output

        widget = json.loads((root / "apps/ca_widget/dev/dev-settings.json").read_text())
        assert widget["environments"]["production"] == {"license": SANDBOX, "project": PROJECT, "store": {"app-id": "id-widget"}}
        lonely = json.loads((root / "apps/ca_lonely/dev/dev-settings.json").read_text())
        assert lonely["environments"]["production"]["store"]["app-id"] == ""
        mn = json.loads((root / "apps/ca_meeting-notes/dev/dev-settings.json").read_text())
        assert mn["environments"]["production"] == {"license": GROUP, "project": "proj-g", "store": {"app-id": "id-mn"}}

        geo_raw = (root / "apps/ca_geo/dev/dev-settings.json").read_bytes()
        assert b"\r\n" in geo_raw and b'\r\n  "environments"' in geo_raw
        geo = json.loads(geo_raw)
        assert geo["environments"]["production"]["license"] == TRAINING
        assert geo["environments"]["production"]["store"]["app-id"] == "id-geo"

        after = snapshot(root)
        again = invoke("--map", str(decisions), "--write")
        assert again.exit_code == 0, again.output
        assert "0 files written" in again.output
        assert snapshot(root) == after

    def test_env_without_token(self, checkout):
        result = invoke("--env", "alpha")
        assert result.exit_code == 0, result.output
        assert "alpha: no token" in result.output

    def test_invalid_map_exits_2(self, checkout):
        root, _ = checkout
        bad = root / "bad.json"
        bad.write_text("{nope", encoding="utf-8")
        result = invoke("--map", str(bad), "--json")
        assert result.exit_code == 2
        error = json.loads(result.stdout)
        assert error["code"] == "bad_map" and "not valid JSON" in error["error"]

    def test_unknown_folder_in_map_warns(self, checkout):
        root, decisions = checkout
        data = json.loads(decisions.read_text())
        data["production"]["apps"]["ca_ghost"] = {"app_id": None}
        decisions.write_text(json.dumps(data))
        result = invoke("--map", str(decisions))
        assert "unknown folder(s): ca_ghost" in result.output

    def test_apply_merges_multiple_envs(self, tmp_path):
        app = local(tmp_path, "ca_widget")
        rows = []
        for env in ("production", "accept"):
            m = match_app(app, env, {}, None)
            rows.append(plan_changes(app, env, m, None, ENV_DEC))
        assert apply_changes(rows) == 1
        data = json.loads(app.settings_path.read_text())
        assert set(data["environments"]) == {"production", "accept"}
