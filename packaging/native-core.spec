# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import re

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

root = Path(SPEC).resolve().parents[1]
version_source = (root / "src" / "watchtracker" / "__init__.py").read_text(encoding="utf-8")
version = re.search(r'^__version__ = "([^"]+)"$', version_source, re.MULTILINE).group(1)

static_root = root / "src" / "watchtracker" / "static"
datas = [
    (
        str(path),
        str(Path("watchtracker/static") / path.relative_to(static_root).parent),
    )
    for path in static_root.rglob("*")
    if path.is_file() and not path.match("*-inspector.js")
]
datas += [
    (str(root / "src" / "watchtracker" / "migrations"), "watchtracker/migrations"),
    (
        str(root / "src" / "watchtracker" / "distribution_manifest.json"),
        "watchtracker",
    ),
]
datas += copy_metadata("personal-media-tracker")

hiddenimports = (
    collect_submodules("keyring.backends")
    + collect_submodules("pwdlib")
    + collect_submodules("argon2")
    + [
        "watchtracker.app",
        "watchtracker.launcher",
    ]
)

excludes = [
    # Native macOS host provides the window/WebView; keep Python core headless.
    "AppKit",
    "Cocoa",
    "Foundation",
    "PyObjCTools",
    "PyQt6",
    "PySide6",
    "Quartz",
    "WebKit",
    "objc",
    "tkinter",
    "webview",
    # Standard build exclusions.
    "joblib",
    "numpy",
    "pandas",
    "pgvector",
    "pip_audit",
    "polars",
    "pytest",
    "recsys",
    "scipy",
    "sentence_transformers",
    "sklearn",
    "streamlit",
    "tensorflow",
    "torch",
]

a = Analysis(
    [str(root / "scripts" / "native_core_entry.py")],
    pathex=[str(root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)
a.datas = [item for item in a.datas if Path(item[0]).name != "direct_url.json"]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pmt-core",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)
collection = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="pmt-core",
)
