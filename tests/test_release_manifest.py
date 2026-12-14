"""scripts/release_manifest.py: the CI release checks, archives and latest.json."""

import importlib.util
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release_manifest.py"
spec = importlib.util.spec_from_file_location("release_manifest", SCRIPT)
rm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rm)

CHANGELOG = """# Changelog

### v0.3.0

- Next

### v0.2.0 (2026-10-27)

- First release
"""


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0.2.0"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    return tmp_path


class TestCheck:
    def test_matching_tag(self, repo):
        assert rm.check("v0.2.0", repo / "pyproject.toml", repo / "CHANGELOG.md") == "0.2.0"

    def test_mismatched_tag(self, repo):
        with pytest.raises(SystemExit, match="does not match"):
            rm.check("v0.2.1", repo / "pyproject.toml", repo / "CHANGELOG.md")

    def test_changelog_section_required(self, repo):
        (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
        with pytest.raises(SystemExit, match="### v0.2.0"):
            rm.check("v0.2.0", repo / "pyproject.toml", repo / "CHANGELOG.md")

    def test_section_text(self, repo):
        assert rm.changelog_section("0.2.0", repo / "CHANGELOG.md") == "- First release"
        assert rm.changelog_section("0.3.0", repo / "CHANGELOG.md") == "- Next"

    def test_repo_changelog_describes_the_current_version(self):
        assert rm.changelog_section(rm.project_version()), "add a ### v<version> section to CHANGELOG.md"


def build_dir(tmp_path):
    source = tmp_path / "pyi" / "antcde"
    (source / "_internal").mkdir(parents=True)
    (source / "antcde").write_text("binary", encoding="utf-8")
    (source / "_internal" / "lib.so").write_text("lib", encoding="utf-8")
    return source


def test_archives_have_antcde_at_the_top(tmp_path):
    source = build_dir(tmp_path)
    tgz = rm.archive(source, tmp_path / "out" / "antcde-0.2.0-linux-x86_64.tar.gz")
    with tarfile.open(tgz) as tf:
        assert {"antcde/antcde", "antcde/_internal/lib.so"} <= set(tf.getnames())
    zipped = rm.archive(source, tmp_path / "out" / "antcde-0.2.0-windows-x64.zip")
    with zipfile.ZipFile(zipped) as zf:
        assert {"antcde/antcde", "antcde/_internal/lib.so"} <= set(zf.namelist())


def test_manifest(tmp_path):
    dist = tmp_path / "dist" / "0.2.0"
    dist.mkdir(parents=True)
    for name in ("antcde-0.2.0-linux-x86_64.tar.gz", "antcde-0.2.0-windows-x64.zip",
                 "antcde-0.2.0-py3-none-any.whl", "install.sh", "CHANGELOG.md"):
        (dist / name).write_text(name, encoding="utf-8")
    data = rm.manifest(dist, "0.2.0")
    assert set(data["assets"]) == {"linux-x86_64", "windows-x64"}
    assert data["assets"]["linux-x86_64"]["sha256"] == rm.sha256(dist / "antcde-0.2.0-linux-x86_64.tar.gz")
    assert data["wheel"]["file"] == "antcde-0.2.0-py3-none-any.whl"
    assert json.loads((dist / "latest.json").read_text(encoding="utf-8")) == data
    sums = (dist / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert len(sums) == 5 and all("  " in line for line in sums)
    rm.manifest(dist, "0.2.0")  # idempotent: generated files are not listed in themselves
    assert len((dist / "SHA256SUMS").read_text(encoding="utf-8").splitlines()) == 5
