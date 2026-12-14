"""Tests for `antcde api` and the context commands (auth whoami, license ls, project ls|show)."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.auth.profiles import SERVICE_NAME, token_username
from antcde.api.client import UPLOAD_TIMEOUT
from tests.helpers import FakeResponse
from tests.test_multipart import parse
from tests.test_profiles import make_jwt


def invoke(*args, input=None):
    return CliRunner().invoke(cli.app, list(args), input=input)


def sent(http, method=None):
    return [c for c in http.calls if method is None or c["method"] == method]


class TestApi:
    def test_get_emits_the_body(self, api):
        api.routes["GET licenses"] = FakeResponse(200, [{"id": "l1"}], headers={"Content-Type": "application/json"})
        result = invoke("api", "GET", "licenses", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == [{"id": "l1"}]
        human = invoke("api", "get", "/licenses")
        assert json.loads(human.stdout) == [{"id": "l1"}]

    def test_query_license_project_and_include(self, api):
        api.routes["GET store/apps"] = FakeResponse(200, {"data": []}, headers={
            "Content-Type": "application/json", "X-RateLimit-Remaining": "150", "Set-Cookie": "nope"})
        result = invoke("api", "GET", "store/apps", "--query", "store_mode=owned", "--query", "tag=a",
                        "--query", "tag=b", "--license", "lic", "--project", "proj", "--include", "--json")
        assert result.exit_code == 0, result.output
        call = api.calls[0]
        assert call["params"] == {"store_mode": "owned", "tag": ["a", "b"]}
        assert call["headers"]["X-License-ID"] == "lic" and call["headers"]["X-Project-ID"] == "proj"
        doc = json.loads(result.stdout)
        assert doc["status"] == 200 and doc["requestId"] == call["headers"]["X-Request-Id"]
        assert doc["headers"] == {"Content-Type": "application/json", "X-RateLimit-Remaining": "150"}
        assert doc["body"] == {"data": []}

    def test_write_needs_yes(self, api):
        api.routes["POST tables"] = FakeResponse(201, {"id": "t"})
        result = invoke("api", "POST", "tables", "--body", '{"name": "x"}', "--json")
        assert result.exit_code == 3 and sent(api) == []
        assert json.loads(result.stdout)["code"] == "write_refused"
        result = invoke("api", "POST", "tables", "--body", '{"name": "x"}', "--yes", "--json")
        assert result.exit_code == 0 and sent(api, "POST")[0]["json"] == {"name": "x"}

    def test_read_post_needs_no_yes(self, api):
        api.routes["POST tables/query"] = FakeResponse(200, {"rows": {}})
        assert invoke("api", "POST", "tables/query", "--body", "{}").exit_code == 0

    def test_body_from_file_and_stdin(self, api, tmp_path):
        api.routes["PUT x"] = FakeResponse(200, {})
        body = tmp_path / "b.json"
        body.write_text('{"from": "file"}')
        assert invoke("api", "PUT", "x", "--body", f"@{body}", "--yes").exit_code == 0
        assert invoke("api", "PUT", "x", "--body", "-", "--yes", input='{"from": "stdin"}').exit_code == 0
        assert [c["json"] for c in sent(api)] == [{"from": "file"}, {"from": "stdin"}]

    def test_dry_run(self, api):
        result = invoke("api", "DELETE", "columns/c1", "--dry-run", "--json")
        assert result.exit_code == 0 and sent(api) == []
        planned = json.loads(result.stdout)["planned"]
        assert planned[0]["method"] == "DELETE" and planned[0]["headers"]["Authorization"] == "Bearer ***"

    def test_dev_context(self, api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps(
            {"environments": {"alpha": {"license": "lic-d", "project": "proj-d"}}}))
        api.routes["GET tables"] = FakeResponse(200, [])
        assert invoke("api", "GET", "tables", "--dev-context").exit_code == 0
        headers = api.calls[0]["headers"]
        assert headers["X-License-ID"] == "lic-d" and headers["X-Project-ID"] == "proj-d"

    @pytest.mark.parametrize("args, code", [
        (["GET", "https://evil.example/api/2.0/users"], 2),
        (["FETCH", "users"], 2),
        (["POST", "x", "--body", "{not json", "--yes"], 2),
    ])
    def test_usage_errors(self, api, args, code):
        result = invoke("api", *args, "--json")
        assert result.exit_code == code and sent(api) == []

    def test_http_error_contract(self, api):
        api.routes["GET nope"] = FakeResponse(404, {"message": "No query results", "code": 0, "requestId": "x"})
        result = invoke("api", "GET", "nope", "--json")
        assert result.exit_code == 1
        doc = json.loads(result.stdout)
        assert doc["status"] == 404 and doc["code"] == "not_found"
        assert doc["requestId"] == api.calls[0]["headers"]["X-Request-Id"]

    def test_binary_needs_output(self, api, tmp_path):
        api.routes["GET files/f/download"] = FakeResponse(200, headers={"Content-Type": "application/pdf"},
                                                          content=b"%PDF-1.7 binary")
        result = invoke("api", "GET", "files/f/download", "--json")
        assert result.exit_code == 2 and json.loads(result.stdout)["code"] == "binary_response"
        target = tmp_path / "out.pdf"
        result = invoke("api", "GET", "files/f/download", "--output", str(target), "--json")
        assert result.exit_code == 0 and target.read_bytes() == b"%PDF-1.7 binary"
        assert json.loads(result.stdout)["bytes"] == 15

    def test_empty_response(self, api):
        api.routes["DELETE x"] = FakeResponse(204)
        result = invoke("api", "DELETE", "x", "--yes", "--json")
        assert json.loads(result.stdout) == {"status": 204}


ASSETS = "licenses/lic/reseller/starter-kits/kit/seed/assets"


class TestApiMultipart:
    @pytest.fixture
    def pdf(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "kaart.pdf").write_bytes(b"%PDF-1.7 secret contents")
        (tmp_path / "b.csv").write_bytes(b"a,b\n")
        return tmp_path / "kaart.pdf"

    def test_form_and_files_are_sent_as_multipart(self, api, pdf):
        api.routes[f"POST {ASSETS}"] = FakeResponse(201, {"uploaded": 2}, headers={"Content-Type": "application/json"})
        result = invoke("api", "POST", ASSETS, "--form", "folder=kaartdata", "--file", "files[]=@kaart.pdf",
                        "--file", "files[]=b.csv", "--license", "lic", "--yes", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {"uploaded": 2}
        call = sent(api, "POST")[0]
        assert call["json"] is None and call["files"] is None
        assert call["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
        assert call["headers"]["X-License-ID"] == "lic"
        assert call["timeout"][1] == UPLOAD_TIMEOUT
        parts = parse(call["data"], call["headers"]["Content-Type"])
        assert [(p[0], p[1], p[3]) for p in parts] == [
            ("folder", None, b"kaartdata"), ("files[]", "kaart.pdf", b"%PDF-1.7 secret contents"),
            ("files[]", "b.csv", b"a,b\n")]

    def test_upload_needs_yes(self, api, pdf):
        result = invoke("api", "POST", ASSETS, "--file", "files[]=@kaart.pdf", "--json")
        assert result.exit_code == 3 and sent(api) == []
        assert json.loads(result.stdout)["code"] == "write_refused"

    def test_dry_run_shows_names_sizes_and_types_only(self, api, pdf):
        result = invoke("api", "POST", ASSETS, "--form", "folder=kaartdata", "--file", "files[]=@kaart.pdf",
                        "--dry-run", "--json")
        assert result.exit_code == 0, result.output
        assert sent(api) == [] and "secret contents" not in result.stdout
        planned = json.loads(result.stdout)["planned"][0]
        assert planned["headers"]["Authorization"] == "Bearer ***"
        assert planned["headers"]["Content-Type"].startswith("multipart/form-data")
        body = planned["body"]
        assert body["fields"] == [{"name": "folder", "value": "kaartdata"}]
        assert body["files"] == [{"field": "files[]", "filename": "kaart.pdf", "path": "kaart.pdf", "bytes": 24,
                                  "contentType": "application/pdf"}]

    def test_retry_resends_the_whole_body(self, api, pdf):
        api.routes[f"POST {ASSETS}"] = [FakeResponse(429, headers={"Retry-After": "0"}), FakeResponse(201, {})]
        assert invoke("api", "POST", ASSETS, "--file", "files[]=@kaart.pdf", "--yes").exit_code == 0
        first, second = sent(api, "POST")
        assert first["data"] == second["data"] and b"secret contents" in second["data"]

    @pytest.mark.parametrize("args, code", [
        (["POST", ASSETS, "--body", "{}", "--file", "files[]=@kaart.pdf"], "usage"),
        (["POST", ASSETS, "--body", "{}", "--form", "a=b"], "usage"),
        (["GET", ASSETS, "--file", "files[]=@kaart.pdf"], "usage"),
        (["POST", ASSETS, "--file", "kaart.pdf"], "usage"),
        (["POST", ASSETS, "--file", "files[]=@"], "usage"),
        (["POST", ASSETS, "--form", "novalue"], "usage"),
        (["POST", ASSETS, "--file", "files[]=@missing.pdf"], "file_not_found"),
        (["POST", ASSETS, "--file", "files[]=@."], "usage"),
    ])
    def test_usage_errors(self, api, pdf, args, code):
        result = invoke("api", *args, "--yes", "--json")
        assert result.exit_code == 2 and sent(api) == []
        assert json.loads(result.stdout)["code"] == code

    def test_mcp_tool_takes_lists(self):
        from antcde import catalog
        from antcde.mcp import server

        command = next(c for c in catalog.build()["commands"] if c["path"] == "api")
        schema = server.tool_for(command).inputSchema["properties"]
        assert schema["form"]["type"] == schema["files"]["type"] == "array"
        argv = server.argv_for(command, {"method": "POST", "path": ASSETS, "form": ["folder=x"],
                                         "files": ["files[]=@a.pdf", "files[]=@b.pdf"], "dry_run": True}, None)
        assert argv[argv.index("--form"):] == ["--form", "folder=x", "--file", "files[]=@a.pdf",
                                               "--file", "files[]=@b.pdf", "--", "POST", ASSETS]


LICENSES = [
    {"id": "l1", "name": "Sandbox", "user_is_admin": True, "user_roles": [{"id": "r1", "name": "Admin"}]},
    {"id": "l2", "name": "Customer", "user_is_admin": False, "user_roles": [{"id": "r2", "name": "Viewer"}]},
]


class TestWhoami:
    def test_client_side_whoami(self, api, fake_keyring):
        token = make_jwt(exp=4102444800, jti="jti-1")
        fake_keyring.store[(SERVICE_NAME, token_username("alpha", "default"))] = token
        api.routes["GET users"] = FakeResponse(200, {"id": "u1", "name": "Dev User", "email": "dev@example.com"})
        api.routes["GET licenses"] = FakeResponse(200, LICENSES)
        api.routes["GET tokens"] = FakeResponse(200, [
            {"id": "other", "name": "laptop"},
            {"id": "jti-1", "name": "antcde@wsl", "last_used_at": "2026-10-25T10:00:00Z", "scopes": []}])

        result = invoke("auth", "whoami", "--json")

        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["user"] == {"id": "u1", "name": "Dev User", "email": "dev@example.com"}
        assert doc["profile"] == "alpha/default" and doc["writes"] == "guard"
        assert doc["licenses"] == [{"id": "l1", "name": "Sandbox", "admin": True, "roles": ["Admin"]},
                                   {"id": "l2", "name": "Customer", "admin": False, "roles": ["Viewer"]}]
        assert doc["token"]["name"] == "antcde@wsl" and doc["token"]["id"] == "jti-1"
        assert doc["token"]["expires"].startswith("2100") and not doc["token"]["expired"]
        users_call = next(c for c in api.calls if c["path"].endswith("/users"))
        assert "X-License-ID" not in users_call["headers"]
        assert token not in result.stdout + result.stderr

    def test_tokens_lookup_is_best_effort(self, api, fake_keyring):
        fake_keyring.store[(SERVICE_NAME, token_username("alpha", "default"))] = make_jwt(jti="jti-1")
        api.routes["GET users"] = FakeResponse(200, {"id": "u1", "name": "Dev"})
        api.routes["GET licenses"] = FakeResponse(200, [])
        api.routes["GET tokens"] = FakeResponse(403, {"message": "forbidden"})
        result = invoke("auth", "whoami", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["token"]["name"] is None

    def test_rejected_token(self, api):
        api.routes["GET users"] = FakeResponse(401, {"message": "Unauthenticated."})
        result = invoke("auth", "whoami", "--json")
        assert result.exit_code == 4
        assert json.loads(result.stdout)["hint"] == "antcde auth token add --env alpha"


class TestLicenseProject:
    def test_license_ls(self, api):
        api.routes["GET licenses"] = FakeResponse(200, LICENSES)
        doc = json.loads(invoke("license", "ls", "--json").stdout)
        assert [l["name"] for l in doc["licenses"]] == ["Sandbox", "Customer"]
        assert "Sandbox" in invoke("license", "ls").stdout

    def test_project_ls_filters(self, api):
        api.routes["GET licenses"] = FakeResponse(200, LICENSES)
        api.routes["GET licenses/l1/projects"] = FakeResponse(200, [
            {"id": "p1", "name": "Demo Bridge"}, {"id": "p2", "name": "Old", "is_archive": True}])
        api.routes["GET licenses/l2/projects"] = FakeResponse(200, {"data": [{"id": "p3", "name": "Customer HQ"}]})

        doc = json.loads(invoke("project", "ls", "--json").stdout)
        assert [p["id"] for p in doc["projects"]] == ["p1", "p3"]
        doc = json.loads(invoke("project", "ls", "--archived", "--license", "l1", "--json").stdout)
        assert [p["id"] for p in doc["projects"]] == ["p1", "p2"] and doc["projects"][1]["archived"]
        doc = json.loads(invoke("project", "ls", "--name", "bridge", "--json").stdout)
        assert [p["id"] for p in doc["projects"]] == ["p1"]

    def test_project_ls_dev_context(self, api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps({"license": "l2"}))
        api.routes["GET licenses/l2/projects"] = FakeResponse(200, [{"id": "p3", "name": "HQ"}])
        doc = json.loads(invoke("project", "ls", "--dev-context", "--json").stdout)
        assert [p["id"] for p in doc["projects"]] == ["p3"]

    def test_project_show(self, api):
        api.routes["GET projects/p1"] = FakeResponse(200, {"id": "p1", "name": "Demo", "slug": "demo",
                                                           "user_is_admin": True})
        doc = json.loads(invoke("project", "show", "p1", "--json").stdout)
        assert doc == {"id": "p1", "name": "Demo", "user_is_admin": True}
