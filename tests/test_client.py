"""Tests for AntClient: headers, paths, retries, error mapping, write guard, dry-run and audit."""

import json

import pytest
import requests

from antcde.api.client import is_write
from antcde.core import audit
from antcde.core.context import RunContext
from antcde.core.errors import ApiError, AuthError, ConfigError, NetworkError, WriteRefused
from tests.helpers import FakeHttp, FakeResponse, make_client

SENTINEL = "tok-SENTINEL-client"


def client_for(routes=None, run=None, **kwargs):
    http = FakeHttp(routes or {})
    client = make_client(http, token=SENTINEL, run=run or RunContext(command="test"), **kwargs)
    sleeps = []
    client.sleep = sleeps.append
    return client, http, sleeps


def audit_lines():
    path = audit.log_path()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class TestRequestShape:
    def test_headers(self):
        client, http, _ = client_for({"GET licenses": FakeResponse(200, [])})
        client.get("licenses", license_id="lic", project_id="proj", idempotency_key="key")
        headers = http.calls[0]["headers"]
        assert headers["User-Agent"].startswith("antcde/") and "python-requests/" in headers["User-Agent"]
        assert headers["Accept"] == "application/json"
        assert headers["Authorization"] == f"Bearer {SENTINEL}"
        assert headers["X-License-ID"] == "lic" and headers["X-Project-ID"] == "proj"
        assert headers["X-Idempotency-Key"] == "key"
        assert len(headers["X-Request-Id"]) == 36

    def test_no_optional_headers_by_default(self):
        client, http, _ = client_for({"GET users": FakeResponse(200, {})})
        client.get("users")
        assert not {"X-License-ID", "X-Project-ID", "X-Idempotency-Key"} & set(http.calls[0]["headers"])

    @pytest.mark.parametrize("path, url", [
        ("licenses", "https://api.example/api/2.0/licenses"),
        ("/licenses/x/projects", "https://api.example/api/2.0/licenses/x/projects"),
        ("/api/2.0/users", "https://api.example/api/2.0/users"),
        ("/api/broadcasting/auth", "https://api.example/api/broadcasting/auth"),
    ])
    def test_paths(self, path, url):
        client, http, _ = client_for({"": FakeResponse(200, {})}, run=RunContext(yes=True))
        client.request("GET", path)
        assert http.calls[0]["url"] == url

    @pytest.mark.parametrize("path", ["https://evil.example/api/2.0/users", "//evil.example/x",
                                      "http://api.example/api/2.0/users", "\\\\evil\\x", ""])
    def test_other_hosts_are_refused(self, path):
        client, http, _ = client_for()
        with pytest.raises(ConfigError) as exc:
            client.get(path)
        assert exc.value.exit_code == 2
        assert http.calls == []

    def test_query_and_json_body(self):
        client, http, _ = client_for({"POST tables/query": FakeResponse(200, {"rows": {}})})
        client.post("tables/query", json={"tables": []}, params={"a": "1"})
        assert http.calls[0]["json"] == {"tables": []} and http.calls[0]["params"] == {"a": "1"}

    def test_upload_timeout(self):
        client, http, _ = client_for({"": FakeResponse(200, {})}, run=RunContext(yes=True))
        client.get("x")
        import io
        client.post("y", files={"build": ("b.zip", io.BytesIO(b"zip"), "application/zip")})
        assert http.calls[0]["timeout"] == (10, 60) and http.calls[1]["timeout"] == (10, 600)

    def test_request_id_is_new_per_attempt(self):
        client, http, _ = client_for({"GET x": [FakeResponse(429), FakeResponse(200, {})]})
        client.get("x")
        ids = [c["headers"]["X-Request-Id"] for c in http.calls]
        assert len(ids) == 2 and ids[0] != ids[1]


class TestRetries:
    def test_429_honours_retry_after(self):
        client, http, sleeps = client_for({"GET x": [FakeResponse(429, headers={"Retry-After": "7"}),
                                                     FakeResponse(200, {"ok": 1})]})
        assert client.get("x") == {"ok": 1}
        assert sleeps == [7.0]

    def test_429_backoff_then_gives_up(self):
        client, http, sleeps = client_for({"GET x": FakeResponse(429)})
        with pytest.raises(ApiError) as exc:
            client.get("x")
        assert exc.value.code == "rate_limited" and exc.value.status == 429
        assert len(http.calls) == 6
        assert [int(s) for s in sleeps] == [1, 2, 4, 8, 16]

    def test_503_with_retry_after_retries_up_to_three_attempts(self):
        busy = FakeResponse(503, {"message": "database is busy", "code": 1790240000001},
                            headers={"Retry-After": "5"})
        client, http, sleeps = client_for({"GET x": busy})
        with pytest.raises(ApiError) as exc:
            client.get("x")
        assert len(http.calls) == 3 and sleeps == [5.0, 5.0]
        assert exc.value.code == "server_error" and exc.value.api_code == "1790240000001"

    def test_503_without_retry_after_is_maintenance(self):
        client, http, sleeps = client_for({"GET x": FakeResponse(503)})
        with pytest.raises(ApiError) as exc:
            client.get("x")
        assert len(http.calls) == 1 and sleeps == []
        assert exc.value.code == "unavailable" and "maintenance" in exc.value.message

    def test_network_errors_retry_reads(self):
        client, http, _ = client_for({"GET x": [requests.ConnectionError("down"), FakeResponse(200, {"a": 1})]})
        assert client.get("x") == {"a": 1}

    def test_network_errors_do_not_retry_plain_writes(self):
        client, http, _ = client_for({"POST x": requests.Timeout("slow")}, run=RunContext(yes=True))
        with pytest.raises(NetworkError) as exc:
            client.post("x", json={})
        assert len(http.calls) == 1 and "may or may not" in exc.value.hint

    def test_network_errors_retry_idempotent_writes(self):
        client, http, _ = client_for({"POST x": requests.ConnectionError("down")}, run=RunContext(yes=True))
        with pytest.raises(NetworkError):
            client.post("x", json={}, idempotency_key="k")
        assert len(http.calls) == 3

    def test_low_rate_limit_remaining_pauses(self):
        client, _, sleeps = client_for({"GET x": FakeResponse(200, {}, headers={"X-RateLimit-Remaining": "3"})})
        client.get("x")
        assert sleeps == [1.0]


class TestErrors:
    def error(self, response, **kwargs):
        client, http, _ = client_for({"GET x": response}, **kwargs)
        with pytest.raises(Exception) as exc:
            client.get("x")
        return exc.value, http

    def test_401(self):
        err, http = self.error(FakeResponse(401, {"message": "Unauthenticated."}))
        assert isinstance(err, AuthError) and err.exit_code == 4 and err.code == "auth_invalid"
        assert err.hint == "antcde auth token add --env alpha"
        assert err.request_id == http.calls[0]["headers"]["X-Request-Id"]

    def test_401_names_the_label(self):
        err, _ = self.error(FakeResponse(401), label="demo")
        assert err.hint == "antcde auth token add --env alpha --as demo"

    def test_license_membership(self):
        err, _ = self.error(FakeResponse(403, {"code": "AUTH403LICENSE", "message": "Not a member", "requestId": "r"}))
        assert err.exit_code == 4 and err.code == "license_not_member" and err.api_code == "AUTH403LICENSE"

    def test_token_scope(self):
        err, _ = self.error(FakeResponse(403, {"message": "not permitted", "required_scopes": ["api"]}))
        assert err.exit_code == 4 and err.code == "token_scope"
        assert err.details["required_scopes"] == ["api"]

    def test_project_archived(self):
        err, _ = self.error(FakeResponse(403, {"code": "PROJECT_ARCHIVED", "message": "Archived",
                                               "project": {"id": "p"}}))
        assert err.exit_code == 1 and err.code == "project_archived" and err.details["project"] == {"id": "p"}

    @pytest.mark.parametrize("status, code", [(404, "not_found"), (409, "conflict"), (422, "validation"),
                                              (400, "bad_request"), (500, "server_error")])
    def test_other_statuses(self, status, code):
        err, _ = self.error(FakeResponse(status, {"message": "m", "code": 123, "errors": {"f": ["bad"]}}))
        assert isinstance(err, ApiError) and err.exit_code == 1 and err.code == code
        assert err.api_code == "123" and err.details["errors"] == {"f": ["bad"]}

    def test_non_json_error_body(self):
        err, _ = self.error(FakeResponse(502, invalid_json=True))
        assert err.code == "server_error" and "not json" in err.message


class TestWriteGuard:
    def test_write_without_yes_is_refused_and_not_sent(self):
        client, http, _ = client_for({"POST tables": FakeResponse(201, {})})
        with pytest.raises(WriteRefused) as exc:
            client.post("tables", json={"name": "x"})
        assert exc.value.exit_code == 3 and http.calls == []
        assert audit_lines()[-1]["outcome"] == "refused"

    @pytest.mark.parametrize("run, writes", [(RunContext(yes=True), "guard"), (RunContext(), "allow")])
    def test_yes_or_allow_profile_sends(self, run, writes):
        client, http, _ = client_for({"POST tables": FakeResponse(201, {"id": "t"})}, run=run, writes=writes)
        assert client.post("tables", json={}) == {"id": "t"}

    @pytest.mark.parametrize("method, path, expected", [
        ("POST", "tables/query", False),
        ("POST", "files/abc/download-url", False),
        ("POST", "tables/t/records/check-duplicates", False),
        ("POST", "labels/filter-targets", False),
        ("POST", "tasks/t/queries/execute", False),
        ("POST", "/api/broadcasting/auth", False),
        ("POST", "tables", True),
        ("PUT", "tables/x", True),
        ("PATCH", "x", True),
        ("DELETE", "columns/c", True),
        ("GET", "tables/x/restore/3", False),
    ])
    def test_write_detection(self, method, path, expected):
        assert is_write(method, path) is expected

    def test_read_post_needs_no_yes(self):
        client, http, _ = client_for({"POST tables/query": FakeResponse(200, {"rows": {}})})
        client.post("tables/query", json={})
        assert len(http.calls) == 1

    def test_dry_run_sends_reads_and_plans_writes(self):
        client, http, _ = client_for({"GET a": FakeResponse(200, {"x": 1})}, run=RunContext(dry_run=True))
        assert client.get("a") == {"x": 1}
        response = client.request("POST", "tables", json={"name": "t"}, license_id="lic")
        assert response.dry_run and len(http.calls) == 1
        [planned] = client.planned
        assert planned["method"] == "POST" and planned["url"] == "https://api.example/api/2.0/tables"
        assert planned["headers"]["Authorization"] == "Bearer ***"
        assert planned["headers"]["X-License-ID"] == "lic"
        assert planned["body"] == {"name": "t"}
        assert SENTINEL not in json.dumps(client.planned)
        assert audit_lines()[-1]["outcome"] == "dry-run"

    def test_dry_run_binary_body_is_summarised(self):
        client, _, _ = client_for(run=RunContext(dry_run=True))
        client.request("POST", "x", data=b"abc")
        assert client.planned[0]["body"]["bytes"] == 3 and len(client.planned[0]["body"]["sha256"]) == 64


class TestAudit:
    def test_one_line_per_attempt_without_secrets(self):
        client, http, _ = client_for({"GET x": [FakeResponse(429), FakeResponse(200, {"secret": "body"})]})
        client.get("x", params={"q": "1"}, license_id="lic")
        lines = audit_lines()
        assert [line["status"] for line in lines] == [429, 200]
        line = lines[-1]
        assert set(line) == {"ts", "pid", "command", "profile", "method", "path", "query", "status",
                             "requestId", "durationMs", "write", "outcome"}
        assert line["command"] == "test" and line["profile"] == "alpha/default" and line["path"] == "x"
        assert line["query"] == {"q": "1"} and line["outcome"] == "ok" and line["write"] is False
        assert line["requestId"] == http.calls[-1]["headers"]["X-Request-Id"]
        raw = audit.log_path().read_text()
        assert SENTINEL not in raw and "body" not in raw and "Bearer" not in raw

    def test_rotation(self, monkeypatch):
        monkeypatch.setattr(audit, "MAX_BYTES", 200)
        client, _, _ = client_for({"GET x": FakeResponse(200, {})})
        for _ in range(5):
            client.get("x")
        assert audit.log_path().with_name("audit.jsonl.1").exists()
        assert audit.log_path().stat().st_size < 400

    def test_unwritable_state_dir_does_not_break_requests(self, monkeypatch, tmp_path):
        blocker = tmp_path / "blocked"
        blocker.write_text("a file, not a dir")
        monkeypatch.setenv("XDG_STATE_HOME", str(blocker))
        client, _, _ = client_for({"GET x": FakeResponse(200, {"a": 1})})
        assert client.get("x") == {"a": 1}


@pytest.mark.parametrize("response", [
    FakeResponse(401),
    FakeResponse(500, {"message": f"echo {SENTINEL}"}),
    FakeResponse(422, {"message": "bad", "errors": {"token": [f"got Bearer {SENTINEL}"]}}),
])
def test_errors_never_contain_the_token(response):
    client, _, _ = client_for({"GET x": response})
    with pytest.raises(Exception) as exc:
        client.get("x")
    assert SENTINEL not in json.dumps(exc.value.to_dict())
