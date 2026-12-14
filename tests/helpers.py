"""Shared test helpers."""

import contextlib
import json

from antcde.core.context import RunContext, activate, reset


@contextlib.contextmanager
def run_as(**fields):
    """Run the body under a RunContext, as the entry point would for global flags."""
    token = activate(RunContext(**fields))
    try:
        yield
    finally:
        reset(token)


class FakeKeyring:
    """Dict-backed stand-in for the keyring module's get/set/delete_password."""

    def __init__(self):
        self.store = {}
        self.broken = False

    def get_password(self, service, username):
        if self.broken:
            raise RuntimeError("keyring backend unavailable")
        return self.store.get((service, username))

    def set_password(self, service, username, value):
        if self.broken:
            raise RuntimeError("keyring backend unavailable")
        self.store[(service, username)] = value

    def delete_password(self, service, username):
        if self.broken:
            raise RuntimeError("keyring backend unavailable")
        self.store.pop((service, username), None)

    # --- the antcde layout (auth/profiles.py) ---

    def add_profile(self, env, label="default", token="tok", *, writes="guard", user=None, active=False):
        """A stored profile: its token, its index entry and, with active=True, current-profile."""
        from antcde.auth import profiles

        self.store[(profiles.SERVICE_NAME, profiles.token_username(env, label))] = token
        key = (profiles.SERVICE_NAME, profiles.INDEX_USERNAME)
        index = json.loads(self.store.get(key) or '{"version": 2, "profiles": {}}')
        index["profiles"][f"{env}/{label}"] = {"writes": writes, "added": "2026-10-01T00:00:00+00:00", "user": user}
        self.store[key] = json.dumps(index)
        if active:
            self.set_active(env, label)

    def set_active(self, env, label="default"):
        from antcde.auth import profiles

        self.store[(profiles.SERVICE_NAME, profiles.CURRENT_PROFILE_USERNAME)] = f"{env}/{label}"

    def active_profile(self):
        from antcde.auth import profiles

        return self.store.get((profiles.SERVICE_NAME, profiles.CURRENT_PROFILE_USERNAME))

    def install(self, monkeypatch):
        import keyring

        monkeypatch.setattr(keyring, "get_password", self.get_password)
        monkeypatch.setattr(keyring, "set_password", self.set_password)
        monkeypatch.setattr(keyring, "delete_password", self.delete_password)
        monkeypatch.setattr(keyring, "get_keyring", lambda: self)
        return self


class FakeResponse:
    """Enough of requests.Response for AntClient."""

    def __init__(self, status_code=200, payload=None, invalid_json=False, headers=None, content=None):
        from requests.structures import CaseInsensitiveDict

        self.status_code = status_code
        self._payload = payload
        self._invalid = invalid_json
        self.headers = CaseInsensitiveDict(headers or {})
        if content is not None:
            self.content = content
        elif invalid_json:
            self.content = b"<html>not json</html>"
        else:
            self.content = b"" if payload is None else json.dumps(payload).encode()
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        if self._invalid or not self.content:
            raise ValueError("not json")
        return self._payload


class FakeHttp:
    """
    Stands in for requests.Session. Routes match on the URL path suffix, or
    on "METHOD suffix"; a value may be a FakeResponse, an exception to raise,
    a list (consumed in order) or a callable(call) -> FakeResponse. Unmatched
    requests get a 404.
    """

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []

    def request(self, method, url, params=None, json=None, data=None, files=None, headers=None, timeout=None):
        from urllib.parse import urlparse

        call = {"method": method, "url": url, "path": urlparse(url).path, "params": params, "json": json,
                "data": data, "files": files, "headers": dict(headers or {}), "timeout": timeout}
        if hasattr(data, "read"):  # a streamed body (MultipartBody): record what would go over the wire
            call["data"] = data.read()
        if files:
            call["files"] = {k: (v[0], v[1].read(), v[2]) if isinstance(v, tuple) else v for k, v in files.items()}
        self.calls.append(call)
        for key, outcome in self.routes.items():
            want_method, _, suffix = key.rpartition(" ")
            if want_method and want_method != method:
                continue
            if call["path"].endswith(suffix):
                if isinstance(outcome, list):
                    outcome = outcome.pop(0) if len(outcome) > 1 else outcome[0]
                if callable(outcome) and not isinstance(outcome, FakeResponse):
                    outcome = outcome(call)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        return FakeResponse(404, {"message": "not found"})

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def suffixes(self):
        return [call["path"].rsplit("/", 1)[-1] for call in self.calls]


def make_client(http, env="alpha", label="default", writes="guard", token="tok", run=None):
    """An AntClient on a FakeHttp, for a profile that needs no keyring."""
    from antcde.api.client import AntClient
    from antcde.auth.profiles import Profile

    client = AntClient(Profile(env=env, label=label, writes=writes), token, "https://api.example", http=http, run=run)
    client.sleep = lambda seconds: None
    return client
