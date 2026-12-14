"""Portability: state paths per OS, the MCP runner in a frozen build, pnpm, keyring write errors."""

import subprocess
import sys
from pathlib import Path

import anyio
import pytest

from antcde.auth import profiles
from antcde.commands import app_finder
from antcde.core import audit, paths
from antcde.core.errors import AuthError
from antcde.mcp import server


class TestPaths:
    def test_xdg_state_home_wins(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        assert paths.state_dir() == tmp_path / "antcde"
        assert audit.log_path() == tmp_path / "antcde" / "audit.jsonl"

    def test_platformdirs_without_xdg(self, monkeypatch):
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
        monkeypatch.setattr(paths.platformdirs, "user_state_dir",
                            lambda name, appauthor: f"/platform/{name}/{appauthor}")
        assert paths.state_dir() == Path("/platform/antcde/False")

    def test_config_dir(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        assert paths.config_dir() == tmp_path / "antcde"


class TestFrozenRunner:
    def test_source_install_runs_the_module(self, monkeypatch):
        monkeypatch.delattr(sys, "frozen", raising=False)
        assert server.self_command() == [sys.executable, "-m", "antcde"]

    def test_frozen_build_runs_itself_with_a_fresh_runtime(self, monkeypatch):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", "/opt/antcde/antcde")
        seen = {}

        async def fake_run_process(argv, **kwargs):
            seen["argv"], seen["env"] = argv, kwargs["env"]

            class Done:
                returncode, stdout, stderr = 0, b'{"version": "1"}', b""

            return Done()

        def fake_subprocess_run(argv, **kwargs):  # the Windows path
            seen["argv"], seen["env"] = argv, kwargs["env"]
            return subprocess.CompletedProcess(argv, 0, b'{"version": "1"}', b"")

        monkeypatch.setattr(server.anyio, "run_process", fake_run_process)
        monkeypatch.setattr(server.subprocess, "run", fake_subprocess_run)
        code, stdout, _ = anyio.run(server.run_antcde, ["--json", "version"], None, 10)
        assert code == 0 and seen["argv"] == ["/opt/antcde/antcde", "--json", "version"]
        assert seen["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert seen["env"]["ANTCDE_NONINTERACTIVE"] == "1"


class TestPnpm:
    def test_resolved_path_finds_pnpm_cmd(self, monkeypatch):
        monkeypatch.setattr(app_finder.shutil, "which", lambda name: r"C:\Users\jo\AppData\Roaming\npm\pnpm.CMD")
        assert app_finder.pnpm("build") == [r"C:\Users\jo\AppData\Roaming\npm\pnpm.CMD", "build"]

    def test_unresolved_keeps_the_name(self, monkeypatch):
        monkeypatch.setattr(app_finder.shutil, "which", lambda name: None)
        assert app_finder.pnpm("install") == ["pnpm", "install"]


class TestKeyringWrite:
    def test_failure_names_the_profile_not_the_token(self, fake_keyring):
        fake_keyring.broken = True
        with pytest.raises(AuthError) as caught:
            profiles.store_token("alpha", "default", "secret-token-value")
        error = caught.value
        assert error.code == "keyring_write_failed" and "alpha/default" in error.message
        assert "secret-token-value" not in str(error.to_dict())
        assert error.details["tokenLength"] == len("secret-token-value")

    def test_windows_hint_explains_the_credential_limit(self, fake_keyring, monkeypatch):
        fake_keyring.broken = True
        monkeypatch.setattr(profiles.sys, "platform", "win32")
        with pytest.raises(AuthError) as caught:
            profiles.store_token("alpha", "default", "x" * 1300)
        assert "2560 bytes" in caught.value.hint and "2600 bytes" in caught.value.hint
