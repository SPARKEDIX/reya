# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the REYA desktop app.

Fixes the black CMD window: ``console=False`` builds a windowed (GUI) binary,
so the app starts with only the REYA window — no terminal behind it.

Note on lazy loading: main.py now imports action modules dynamically on first
use (faster startup). PyInstaller can't see those dynamic imports, so every
action/core/agent/memory/config module is listed in ``hiddenimports`` to make
sure it gets bundled into the .exe.
"""
from pathlib import Path

ROOT = Path(SPECPATH)

# --- Every module that main.py loads lazily must be declared explicitly -----
_hidden = set()
for pkg in ("actions", "core", "agent", "memory", "config"):
    d = ROOT / pkg
    if not d.is_dir():
        continue
    for py in sorted(d.rglob("*.py")):
        if py.name == "__init__.py":
            _hidden.add(pkg)
        else:
            rel = py.with_suffix("").relative_to(ROOT)
            _hidden.add(".".join(rel.parts))

hiddenimports = sorted(_hidden) + ["or_client"]

# --- Data files the app reads at runtime (relative to BASE_DIR) ------------
datas = [
    (str(ROOT / "core" / "prompt.txt"), "core"),
    (str(ROOT / "config" / "app_index.json"), "config"),
    (str(ROOT / "config" / "app_alias.json"), "config"),
    (str(ROOT / "assets" / "reya.ico"), "assets"),
    (str(ROOT / "assets" / "reya-logo.svg"), "assets"),
    (str(ROOT / "assets" / "reya-logo-1024.png"), "assets"),
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "tests", "PySide6", "tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Reya",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # <-- no CMD window on launch
    icon=str(ROOT / "assets" / "reya.ico"),  # REYA logo (Stitch-designed)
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
    upx=False,
    name="Reya",
)
