# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

root = Path(SPECPATH)
zdata, zbinaries, zimports = collect_all("zstandard")

a = Analysis(
    [str(root / "integrated.py")],
    pathex=[str(root)],
    binaries=zbinaries,
    datas=[
        (str(root / "web" / filename), "web")
        for filename in ("index.html", "dashboard.css", "dashboard.js")
    ] + [(str(root / "prices.json"), "."),
         (str(root / "LICENSE"), "licenses/ustc-token-monitor"),
         (str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses/python")] + zdata
      + copy_metadata("zstandard") + copy_metadata("pyinstaller"),
    hiddenimports=zimports + ["zstandard.backend_c"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="LLMUsageDashboard",
    console=False, upx=False, icon=str(root / "packaging" / "app.ico"),
    version=str(root / "packaging" / "version.txt"),
)
app = COLLECT(exe, a.binaries, a.datas, name="LLMUsageDashboard", upx=False)
