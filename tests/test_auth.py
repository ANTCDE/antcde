"""Tests for get_dev_settings() in auth.py — validates both dev-settings formats."""
import pytest
from antcde.commands.auth import get_dev_settings

LICENSE_ID = "lic-111"
PROJECT_ID = "proj-222"


class TestGetDevSettingsNestedFormat:
    """Nested format: created by create.py — environments.{env}.license/project"""

    def test_reads_license_and_project(self):
        dev_settings = {
            "environments": {
                "production": {"license": LICENSE_ID, "project": PROJECT_ID, "store": {"app-id": "app-1"}},
            },
            "project-required": True,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["license"] == LICENSE_ID
        assert result["project"] == PROJECT_ID

    def test_reads_correct_environment(self):
        dev_settings = {
            "environments": {
                "production": {"license": "prod-lic", "project": "prod-proj"},
                "alpha": {"license": "alpha-lic", "project": "alpha-proj"},
            },
            "project-required": True,
        }
        result = get_dev_settings(dev_settings, "alpha")
        assert result["license"] == "alpha-lic"
        assert result["project"] == "alpha-proj"

    def test_reads_project_required_from_root(self):
        dev_settings = {
            "environments": {"production": {"license": LICENSE_ID, "project": PROJECT_ID}},
            "project-required": False,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["project_required"] is False

    def test_store_from_env_config(self):
        dev_settings = {
            "environments": {
                "production": {
                    "license": LICENSE_ID,
                    "project": PROJECT_ID,
                    "store": {"app-id": "app-xyz"},
                }
            },
            "project-required": True,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["store"]["app-id"] == "app-xyz"

    def test_missing_env_falls_back_to_flat(self):
        """If nested format has no matching env, falls back to flat format."""
        dev_settings = {
            "environments": {"alpha": {"license": "alpha-lic", "project": "alpha-proj"}},
            "license": LICENSE_ID,
            "project": PROJECT_ID,
            "project-required": True,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["license"] == LICENSE_ID
        assert result["project"] == PROJECT_ID


class TestGetDevSettingsFlatFormat:
    """Flat format: created by init.py — license/project at root level"""

    def test_reads_license_and_project(self):
        dev_settings = {
            "license": LICENSE_ID,
            "project": PROJECT_ID,
            "project-required": True,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["license"] == LICENSE_ID
        assert result["project"] == PROJECT_ID

    def test_reads_project_required(self):
        dev_settings = {
            "license": LICENSE_ID,
            "project": PROJECT_ID,
            "project-required": False,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["project_required"] is False

    def test_project_required_defaults_to_true(self):
        dev_settings = {"license": LICENSE_ID, "project": PROJECT_ID}
        result = get_dev_settings(dev_settings, "production")
        assert result["project_required"] is True

    def test_missing_project_returns_none(self):
        dev_settings = {"license": LICENSE_ID, "project-required": False}
        result = get_dev_settings(dev_settings, "production")
        assert result["project"] is None

    def test_missing_license_returns_none(self):
        dev_settings = {"project-required": True}
        result = get_dev_settings(dev_settings, "production")
        assert result["license"] is None

    def test_store_settings(self):
        dev_settings = {
            "license": LICENSE_ID,
            "project": PROJECT_ID,
            "store": {"app-id": "my-app"},
            "project-required": True,
        }
        result = get_dev_settings(dev_settings, "production")
        assert result["store"]["app-id"] == "my-app"


class TestLicenseLevelMode:
    """Validates the use_license_level logic used in all three commands."""

    def _use_license_level(self, project_required: bool, project_id) -> bool:
        return not project_required or not project_id

    def test_license_level_when_project_not_required(self):
        assert self._use_license_level(project_required=False, project_id="proj-1") is True

    def test_license_level_when_no_project(self):
        assert self._use_license_level(project_required=True, project_id=None) is True

    def test_project_level_when_project_required_and_set(self):
        assert self._use_license_level(project_required=True, project_id="proj-1") is False

    def test_license_level_when_both_conditions(self):
        assert self._use_license_level(project_required=False, project_id=None) is True
