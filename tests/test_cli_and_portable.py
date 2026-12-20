"""Tests for CLI commands, encrypted PDFs, in-place .bak safety, and portable settings."""

from __future__ import annotations

import json
from pathlib import Path

import pikepdf
from typer.testing import CliRunner

from pdf_cloner.cli import app
from pdf_cloner.portable import PortableSettings

runner = CliRunner()


def test_cli_inspect_match_transfer_export_import(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    out = tmp_path / "cli_out.pdf"
    map_file = tmp_path / "map.json"
    bundle = tmp_path / "cli.pdfclone.zip"

    res_ins = runner.invoke(app, ["inspect", str(src)])
    assert res_ins.exit_code == 0
    assert "Annotations" in res_ins.stdout

    res_match = runner.invoke(app, ["match", str(src), str(tgt), "-o", str(map_file)])
    assert res_match.exit_code == 0
    assert map_file.is_file()

    res_dry = runner.invoke(
        app, ["transfer", str(src), str(tgt), "-o", str(out), "--offset", "1", "--dry-run"]
    )
    assert res_dry.exit_code == 0
    assert not out.exists()

    res_tx = runner.invoke(
        app, ["transfer", str(src), str(tgt), "-o", str(out), "--offset", "1"]
    )
    assert res_tx.exit_code == 0
    assert out.is_file()

    res_exp = runner.invoke(app, ["export", str(src), str(bundle)])
    assert res_exp.exit_code == 0
    assert bundle.is_file()

    out_imp = tmp_path / "cli_imp.pdf"
    res_imp = runner.invoke(
        app, ["import", str(bundle), str(tgt), "-o", str(out_imp), "--offset", "1"]
    )
    assert res_imp.exit_code == 0
    assert out_imp.is_file()


def test_cli_in_place_creates_bak_and_encrypted_pdf(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    enc_src = tmp_path / "enc_src.pdf"
    with pikepdf.open(src) as pdf:
        pdf.save(
            enc_src,
            encryption=pikepdf.Encryption(owner="ownerpw", user="userpw", R=4),
        )

    res = runner.invoke(
        app,
        [
            "transfer",
            str(enc_src),
            str(tgt),
            "--in-place",
            "--offset",
            "1",
            "--source-password",
            "userpw",
        ],
    )
    assert res.exit_code == 0
    assert Path(f"{tgt}.bak").is_file()


def test_cli_batch_manifest(sample_book_pair: tuple[Path, Path], tmp_path: Path) -> None:
    src, tgt = sample_book_pair
    out = tmp_path / "batch_out.pdf"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps([{"source": str(src), "target": str(tgt), "output": str(out)}]),
        encoding="utf-8",
    )
    res = runner.invoke(app, ["batch", "--manifest", str(manifest), "--auto-match"])
    assert res.exit_code == 0
    assert out.is_file()


def test_portable_settings_isolation(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PDF_CLONER_HOME", str(tmp_path))
    s = PortableSettings(
        alignment_mode="content_aware",
        in_place=True,
        create_backup=False,
        last_manifest_dir="C:/manifests",
        default_batch_mapping_mode="auto_match",
        queue_splitter_sizes=[240, 520],
    )
    assert s.save() is True
    cfg = tmp_path / "config" / "settings.json"
    assert cfg.is_file()
    loaded = PortableSettings.load()
    assert loaded.alignment_mode == "content_aware"
    assert loaded.in_place is True
    assert loaded.create_backup is False
    assert loaded.last_manifest_dir == "C:/manifests"
    assert loaded.default_batch_mapping_mode == "auto_match"
    assert loaded.queue_splitter_sizes == [240, 520]


def test_cli_batch_folder_recursive_offset_and_report_json(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt = sample_book_pair
    src_dir = tmp_path / "src" / "Sub"
    tgt_dir = tmp_path / "tgt" / "Sub"
    out_dir = tmp_path / "out"
    src_dir.mkdir(parents=True)
    tgt_dir.mkdir(parents=True)
    (src_dir / "Book.pdf").write_bytes(src.read_bytes())
    (tgt_dir / "Book.pdf").write_bytes(tgt.read_bytes())
    report_json = tmp_path / "report.json"

    res = runner.invoke(
        app,
        [
            "batch",
            "--source-dir",
            str(tmp_path / "src"),
            "--target-dir",
            str(tmp_path / "tgt"),
            "--output-dir",
            str(out_dir),
            "--recursive",
            "--offset",
            "1",
            "--report-json",
            str(report_json),
        ],
    )
    assert res.exit_code == 0
    assert (out_dir / "Sub" / "Book_cloned.pdf").is_file()
    assert report_json.is_file()
    data = json.loads(report_json.read_text(encoding="utf-8"))
    assert len(data) == 1
    assert data[0]["ok"] is True


def test_cli_overwrite_no_backup_leaves_no_extra_files(
    sample_book_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    src, tgt_orig = sample_book_pair
    tgt = tmp_path / "TargetDirect.pdf"
    tgt.write_bytes(tgt_orig.read_bytes())

    res = runner.invoke(
        app,
        ["transfer", str(src), str(tgt), "--overwrite", "--no-backup", "--offset", "1"],
    )
    assert res.exit_code == 0
    assert tgt.is_file()
    assert not Path(f"{tgt}.bak").exists()
    assert not (tmp_path / "TargetDirect_cloned.pdf").exists()
    with pikepdf.open(tgt) as pdf:
        with pdf.open_outline() as outline:
            assert len(outline.root) == 2

    # Batch overwrite with --no-backup
    tgt_batch = tmp_path / "TargetBatch.pdf"
    tgt_batch.write_bytes(tgt_orig.read_bytes())
    manifest = tmp_path / "overwrite_manifest.json"
    manifest.write_text(
        json.dumps([{"source": str(src), "target": str(tgt_batch)}]),
        encoding="utf-8",
    )
    res_batch = runner.invoke(
        app,
        ["batch", "--manifest", str(manifest), "--overwrite", "--no-backup", "--offset", "1"],
    )
    assert res_batch.exit_code == 0
    assert not Path(f"{tgt_batch}.bak").exists()
    assert not (tmp_path / "TargetBatch_cloned.pdf").exists()
    with pikepdf.open(tgt_batch) as pdf:
        with pdf.open_outline() as outline:
            assert len(outline.root) == 2
