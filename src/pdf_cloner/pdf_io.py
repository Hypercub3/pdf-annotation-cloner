"""Safe PDF opening, password error translation, and atomic saving with backups."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import fitz
import pikepdf


class PdfClonerError(Exception):
    """Base exception for PDF Annotation Cloner."""


class PdfPasswordRequiredError(PdfClonerError):
    """Raised when a PDF requires a password and none was supplied."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"Password required to open PDF: {path}")


class PdfInvalidPasswordError(PdfClonerError):
    """Raised when a supplied PDF password is incorrect."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"Invalid password for PDF: {path}")


def open_pikepdf(path: Path | str, password: str = "") -> pikepdf.Pdf:
    """Open a PDF with ``pikepdf``, translating password errors cleanly."""
    p = Path(path)
    try:
        return pikepdf.open(p, password=password)
    except pikepdf.PasswordError as exc:
        if not password:
            raise PdfPasswordRequiredError(p) from exc
        raise PdfInvalidPasswordError(p) from exc


def open_fitz(path: Path | str, password: str = "") -> fitz.Document:
    """Open a PDF with ``PyMuPDF``, authenticating if encrypted."""
    p = Path(path)
    doc = fitz.open(str(p))
    if doc.needs_pass:
        if not password:
            doc.close()
            raise PdfPasswordRequiredError(p)
        if doc.authenticate(password) == 0:
            doc.close()
            raise PdfInvalidPasswordError(p)
    return doc


def default_output_path(target_path: Path | str) -> Path:
    """Return ``<target_stem>_cloned<target_suffix>`` in the target's directory."""
    p = Path(target_path)
    return p.with_name(f"{p.stem}_cloned{p.suffix}")


def _next_backup_path(target_path: Path) -> Path:
    """Return an unused ``.bak`` path beside ``target_path``."""
    candidate = Path(f"{target_path}.bak")
    if not candidate.exists():
        return candidate
    idx = 1
    while True:
        numbered = Path(f"{target_path}.bak.{idx}")
        if not numbered.exists():
            return numbered
        idx += 1


def safe_save_pdf(
    pdf: pikepdf.Pdf,
    target_path: Path | str,
    output_path: Path | str | None = None,
    *,
    in_place: bool = False,
    create_backup: bool = True,
) -> tuple[Path, Path | None]:
    """Save ``pdf`` safely without corrupting the target file.

    Returns ``(final_output_path, backup_path)``.
    """
    target = Path(target_path).resolve()
    dest = Path(output_path).resolve() if output_path is not None else default_output_path(target)
    same_file = os.path.normcase(str(dest)) == os.path.normcase(str(target))

    if in_place or same_file:
        dest = target
        backup_path: Path | None = None
        if create_backup:
            backup_path = _next_backup_path(target)
            shutil.copy2(target, backup_path)

        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{dest.stem[:40]}_",
            suffix=dest.suffix,
            dir=str(dest.parent),
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            pdf.save(tmp_path)
            pdf.close()
            os.replace(tmp_path, dest)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return dest, backup_path

    dest.parent.mkdir(parents=True, exist_ok=True)
    pdf.save(dest)
    return dest, None
