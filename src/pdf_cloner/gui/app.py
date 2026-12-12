"""GUI application entrypoint (supports ``--smoke-test`` for CI/release verification)."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from pdf_cloner.gui.main_window import MainWindow
from pdf_cloner.gui.resources import load_app_icon


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    smoke = "--smoke-test" in args
    qt_args = [sys.argv[0]] + [a for a in args if a != "--smoke-test"]
    files = [
        Path(a)
        for a in args
        if a != "--smoke-test" and not a.startswith("-") and Path(a).is_file()
    ]

    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "PDFAnnotationCloner.DesktopApp"
            )
        except Exception:
            pass

    app = QApplication(qt_args)
    app.setStyle("Fusion")
    app.setApplicationName("PDF Annotation Cloner")
    icon = load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    win = MainWindow()
    if smoke:
        win.close()
        return 0

    if files:
        win.load_source(files[0])
        if len(files) >= 2:
            win.load_target(files[1])

    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
