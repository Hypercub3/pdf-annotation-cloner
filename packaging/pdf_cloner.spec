# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller multi-EXE portable --onedir spec for PDF Annotation Cloner."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = str(ROOT / "src")
ASSETS_DIR = ROOT / "src" / "pdf_cloner" / "assets"
ICON_PATH = ASSETS_DIR / "app_icon.ico"

hidden_imports = [
    "pikepdf",
    "pikepdf._core",
    "fitz",
    "pymupdf",
    "cv2",
    "numpy",
    "typer",
    "rich",
]
hidden_imports += collect_submodules("pdf_cloner")

datas = [
    (str(ASSETS_DIR), "pdf_cloner/assets"),
]
datas += collect_data_files("pikepdf")

gui_a = Analysis(
    [str(ROOT / "src" / "pdf_cloner" / "gui" / "app.py")],
    pathex=[SRC],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)

cli_a = Analysis(
    [str(ROOT / "src" / "pdf_cloner" / "cli.py")],
    pathex=[SRC],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)

MERGE(
    (gui_a, "PDFAnnotationCloner", "PDFAnnotationCloner"),
    (cli_a, "pdf-cloner", "pdf-cloner"),
)

gui_pyz = PYZ(gui_a.pure)
cli_pyz = PYZ(cli_a.pure)

gui_exe = EXE(
    gui_pyz,
    gui_a.scripts,
    [],
    exclude_binaries=True,
    name="PDFAnnotationCloner",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ICON_PATH),
)

cli_exe = EXE(
    cli_pyz,
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name="pdf-cloner",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=str(ICON_PATH),
)

coll = COLLECT(
    gui_exe,
    gui_a.binaries,
    gui_a.datas,
    cli_exe,
    cli_a.binaries,
    cli_a.datas,
    strip=False,
    upx=False,
    name="PDFAnnotationCloner",
)
