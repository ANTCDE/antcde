"""
Release helpers for CI (.github/workflows/release.yml); plain Python, any OS.

    python scripts/release_manifest.py check --tag v0.2.0
    python scripts/release_manifest.py archive pyi-dist/antcde dist/antcde-0.2.0-linux-x86_64.tar.gz
    python scripts/release_manifest.py manifest dist/0.2.0 --version 0.2.0
    python scripts/release_manifest.py notes --version 0.2.0 > notes.md

`manifest` writes SHA256SUMS and latest.json next to the files:

    {"version": "0.2.0", "tag": "v0.2.0",
     "assets": {"linux-x86_64": {"file": "antcde-0.2.0-linux-x86_64.tar.gz", "sha256": "…"}, …},
     "wheel": {"file": "antcde-0.2.0-py3-none-any.whl", "sha256": "…"}}

The installers (install/install.sh, install/install.ps1) read latest.json.
"""

import argparse
import hashlib
import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ("macos-arm64", "macos-x86_64", "windows-x64", "linux-x86_64")
GENERATED = ("SHA256SUMS", "latest.json")


def project_version(pyproject: Path = ROOT / "pyproject.toml") -> str:
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M)
    if not match:
        raise SystemExit(f"no version in {pyproject}")
    return match.group(1)


def changelog_section(version: str, changelog: Path = ROOT / "CHANGELOG.md") -> Optional[str]:
    """The text under `### v<version>` up to the next `### ` heading, or None."""
    text = changelog.read_text(encoding="utf-8") if changelog.exists() else ""
    match = re.search(rf"^### v{re.escape(version)}\b[^\n]*\n(.*?)(?=^### |\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else None


def check(tag: str, pyproject: Path = ROOT / "pyproject.toml", changelog: Path = ROOT / "CHANGELOG.md") -> str:
    """The tag must be v<project.version> and CHANGELOG.md must describe that version."""
    version = project_version(pyproject)
    if tag != f"v{version}":
        raise SystemExit(f"tag {tag} does not match project.version {version} (expected v{version})")
    if not changelog_section(version, changelog):
        raise SystemExit(f"CHANGELOG.md has no '### v{version}' section")
    return version


def archive(source: Path, target: Path) -> Path:
    """Pack a onedir build as <target> (.zip or .tar.gz) with the folder `antcde/` at the top."""
    target.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in source.rglob("*") if p.is_file() or p.is_symlink())
    if target.name.endswith(".zip"):
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in files:
                zf.write(path, f"antcde/{path.relative_to(source).as_posix()}")
    else:
        with tarfile.open(target, "w:gz") as tf:
            tf.add(source, arcname="antcde")
    return target


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest(directory: Path, version: str) -> Dict[str, object]:
    files = sorted(p for p in directory.iterdir() if p.is_file() and p.name not in GENERATED)
    sums = {p.name: sha256(p) for p in files}
    (directory / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sums.items()), encoding="utf-8")
    pattern = re.compile(rf"^antcde-{re.escape(version)}-(?P<platform>[a-z0-9_-]+)\.(?:tar\.gz|zip)$")
    assets = {}
    for name, digest in sums.items():
        match = pattern.match(name)
        if match:
            assets[match.group("platform")] = {"file": name, "sha256": digest}
    data: Dict[str, object] = {"version": version, "tag": f"v{version}", "assets": assets}
    wheel = next((n for n in sums if n.endswith(".whl")), None)
    if wheel:
        data["wheel"] = {"file": wheel, "sha256": sums[wheel]}
    (directory / "latest.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="release_manifest.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("--tag", required=True)
    p = sub.add_parser("archive")
    p.add_argument("source", type=Path)
    p.add_argument("target", type=Path)
    p = sub.add_parser("manifest")
    p.add_argument("directory", type=Path)
    p.add_argument("--version", required=True)
    p.add_argument("--require-all", action="store_true", help=f"fail unless all of {', '.join(PLATFORMS)} are there")
    p = sub.add_parser("notes")
    p.add_argument("--version", required=True)
    p = sub.add_parser("version")
    args = parser.parse_args(argv)

    if args.cmd == "check":
        print(check(args.tag))
    elif args.cmd == "archive":
        print(archive(args.source, args.target))
    elif args.cmd == "manifest":
        data = manifest(args.directory, args.version)
        missing = [p for p in PLATFORMS if p not in data["assets"]]
        if args.require_all and missing:
            raise SystemExit(f"missing platforms: {', '.join(missing)}")
        print(json.dumps(data, indent=2))
    elif args.cmd == "notes":
        section = changelog_section(args.version)
        if section is None:
            raise SystemExit(f"CHANGELOG.md has no '### v{args.version}' section")
        print(section)
    elif args.cmd == "version":
        print(project_version())
    return 0


if __name__ == "__main__":
    sys.exit(main())
