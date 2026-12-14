"""
The sentinel token must never appear in stdout, stderr or the audit log, for
any command, in normal, --dry-run and error paths.
"""

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.core import audit
from tests.helpers import FakeHttp, FakeResponse
from tests.test_contract import LEAVES
from tests.test_profiles import make_jwt

SENTINEL = make_jwt(jti="tok-SENTINEL-leak")

RESPONSES = {
    "ok": lambda call: FakeResponse(200, []),
    "unauthorized": lambda call: FakeResponse(401, {"message": "Unauthenticated."}),
    "echo": lambda call: FakeResponse(422, {"message": f"bad {call['headers'].get('Authorization')}",
                                            "errors": {"x": [call["headers"].get("Authorization")]}}),
}


@pytest.fixture
def leaky(isolated, fake_keyring, monkeypatch):
    from antcde.api import client as client_mod

    for env in ("alpha", "production", "accept"):
        fake_keyring.add_profile(env, token=SENTINEL, active=env == "alpha")
    http = FakeHttp()
    monkeypatch.setattr(client_mod, "new_session", lambda: http)
    return http


@pytest.mark.parametrize("mode", list(RESPONSES))
@pytest.mark.parametrize("extra", [[], ["--dry-run"], ["--yes"]], ids=["plain", "dry-run", "yes"])
@pytest.mark.parametrize("path", LEAVES, ids=lambda p: " ".join(p))
def test_no_token_in_output_or_audit(path, extra, mode, leaky, tmp_path):
    leaky.routes = {"": RESPONSES[mode]}
    (tmp_path / "dev").mkdir(exist_ok=True)
    (tmp_path / "dev" / "dev-settings.json").write_text(
        '{"environments": {"alpha": {"license": "l", "project": "p", "store": {"app-id": "a"}}}, "title": "T"}')
    (tmp_path / "app-config.json").write_text('{"version": "1.0.0", "tables": [{"name": "t", "columns": []}]}')
    # stdin carries the token too, for `auth token add`: it must never be printed back.
    result = CliRunner().invoke(cli.app, [*path, "--json", *extra], input=SENTINEL + "\n")
    assert SENTINEL not in result.stdout
    assert SENTINEL not in result.stderr
    log = audit.log_path()
    assert not log.exists() or SENTINEL not in log.read_text()
