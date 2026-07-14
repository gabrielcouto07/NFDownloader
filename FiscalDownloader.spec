# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import copy_metadata


datas = []
for package in ("pydantic", "pydantic-settings"):
    try:
        datas += copy_metadata(package)
    except Exception:
        pass

a = Analysis(
    ["scripts/run_desktop.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=["pydantic_settings", "lxml.etree", "pypdf"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "playwright",
        "fastapi",
        "uvicorn",
        "jinja2",
        "cryptography",
        "pytest",
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FiscalDownloader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="FiscalDownloader",
)
