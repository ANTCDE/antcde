import pytest

from tests.helpers import FakeKeyring


@pytest.fixture(autouse=True)
def _never_the_real_keyring(monkeypatch, tmp_path):
    """Every test runs against an empty fake keyring and a private state dir, and never sleeps."""
    import time

    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # Only production is built in; the suite also exercises two added environments.
    from antcde.auth import environments

    monkeypatch.setattr(environments, "BUILTIN", dict(environments.BUILTIN))
    for name in ("alpha", "accept"):
        url = f"https://api.{name}.antcde.io"
        monkeypatch.setitem(environments.ENVIRONMENTS, name, {"base_url": url, "app_store_url": url})
    for name in ("ENV", "PROFILE", "TOKEN", "NONINTERACTIVE"):
        monkeypatch.delenv("ANTCDE_" + name, raising=False)
    return FakeKeyring().install(monkeypatch)


@pytest.fixture(autouse=True)
def _plain_help_output(monkeypatch):
    """
    Tests read --help and human output as plain text. typer decides at import
    time to force colour and boxes when GITHUB_ACTIONS, FORCE_COLOR or
    PY_COLORS is set (as on GitHub Actions), so its flag is reset here too.
    The product's own behaviour is unchanged.
    """
    from typer import rich_utils

    for var in ("GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", None, raising=False)


@pytest.fixture
def fake_keyring(_never_the_real_keyring):
    return _never_the_real_keyring


@pytest.fixture
def isolated(tmp_path, monkeypatch, fake_keyring):
    """
    A run with no credentials, no network, no subprocesses and no prompts:
    empty fake keyring, empty cwd. Network calls, child
    processes and prompts are recorded in the returned dict.
    """
    import importlib
    import requests
    import subprocess
    import typer

    calls = {"network": [], "subprocess": [], "prompt": []}

    def no_network(self, method, url, *args, **kwargs):
        calls["network"].append((method, url))
        raise requests.ConnectionError("network disabled in tests")

    def no_subprocess(*args, **kwargs):
        calls["subprocess"].append(args)
        raise FileNotFoundError("subprocess disabled in tests")

    def no_prompt(*args, **kwargs):
        calls["prompt"].append(args)
        raise AssertionError("prompted")

    monkeypatch.setattr(requests.Session, "request", no_network)
    monkeypatch.setattr(subprocess, "run", no_subprocess)
    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    # typer's prompt helpers, and click's where it is installed (typer >= 0.27 vendors its own)
    modules = [typer]
    for name in ("click", "typer._click.termui"):
        try:
            modules.append(importlib.import_module(name))
        except ImportError:
            pass
    for module in modules:
        monkeypatch.setattr(module, "prompt", no_prompt, raising=False)
        monkeypatch.setattr(module, "confirm", no_prompt, raising=False)
    for var in ("ANTCDE_APPS_ROOT", "ANTCDE_APP_DIRS", "ANTCDE_APP_PREFIXES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return calls


@pytest.fixture
def api(monkeypatch, fake_keyring):
    """
    An active alpha/default profile whose requests go to a FakeHttp (returned;
    add routes with api.routes[...] = ...). Writes are audited to the tmp state dir.
    """
    from antcde.api import client as client_mod
    from tests.helpers import FakeHttp

    fake_keyring.add_profile("alpha", token="tok-alpha", active=True)
    http = FakeHttp()
    monkeypatch.setattr(client_mod, "new_session", lambda: http)
    return http
