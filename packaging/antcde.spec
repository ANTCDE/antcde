# PyInstaller spec for the antcde binary.
#
#   pyinstaller packaging/antcde.spec --noconfirm            # onedir: dist/antcde/antcde[.exe]
#   ANTCDE_ONEFILE=1 pyinstaller packaging/antcde.spec ...     # onefile, only for comparison
#
# Onedir is the release format: the MCP server starts one antcde process per
# tool call, and a onefile build unpacks itself again on every start.
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ONEFILE = os.environ.get("ANTCDE_ONEFILE") == "1"

datas = (
    collect_data_files("antcde")       # ai_instructions/*.md via importlib.resources
    + copy_metadata("antcde")          # `antcde version` reads the package version
    + copy_metadata("keyring")              # keyring finds its backends through entry points
    + collect_data_files("faker")
)
hiddenimports = (
    ["typer._click.exceptions",             # core/clicompat imports it by name
     "anyio._backends._asyncio"]            # anyio loads its backend by name
    + collect_submodules("faker.providers")  # faker loads providers by name
)

a = Analysis(
    [os.path.join(SPECPATH, "antcde_main.py")],
    datas=datas,
    hiddenimports=hiddenimports,
    # keyrings.alt may sit in a developer venv; its PlaintextKeyring must never ship.
    excludes=["keyrings.alt", "tkinter"],
    noarchive=False,
)
leaked = [name for name, *_ in a.pure if name.startswith("keyrings.alt")]
if leaked:
    raise SystemExit(f"keyrings.alt must not be bundled: {leaked}")

pyz = PYZ(a.pure)

if ONEFILE:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="antcde", console=True, upx=False)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="antcde", console=True, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="antcde", upx=False)
