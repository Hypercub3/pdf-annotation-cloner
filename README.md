# PDF Annotation Cloner

A **portable Windows GUI & CLI utility** for transferring book customizations — **Outline (bookmarks), Links, Page Labels, Comments/Annotations, and optional Metadata & Viewer Settings** — between different versions of the same PDF book, between identical PDFs, or via portable export/import bundles.

## Features

- **5 Independently Toggleable Categories**:
  - **Outline (Bookmarks)**: Full hierarchy, colors, bold/italic styles, open/closed state, and remapped destinations.
  - **Links**: Internal `GoTo` links (remaps both link bounding box and destination page/coordinates) and external `URI` links.
  - **Page Labels**: Roman (`i, ii`), Arabic (`1, 2`), Alpha (`A, B`), and prefixed numbering schemes remapped across offsets and gaps.
  - **Comments & Annotations**: Lossless PDF object cloning via `pikepdf` preserving highlights (`QuadPoints`), underlines, strikeouts, sticky notes, free text, ink/handwriting (`InkList`), shapes, stamps, custom appearances (`/AP`), popups (`/Popup`), and reply threads (`/IRT`).
  - **Metadata & Viewer Settings**: DocInfo, `/PageLayout`, `/PageMode`, `/ViewerPreferences`, and named destinations.
- **Flexible Page Mapping**:
  - 1:1 identity, global offset (`+N` / `-N`), piecewise range rules (`1-12->1-12, 13-400->15-402`), or **Auto-Match** (visual + text similarity with monotonic sequence alignment).
- **3 Coordinate Alignment Modes**:
  - `Exact 1:1`
  - `Page-Box Proportional` (handles differing page sizes, DPI, `/CropBox` origins, and `/Rotate` 0/90/180/270)
  - `Content-Aware Visual Alignment` (compensates for margin/crop shifts with live side-by-side preview and manual nudge)
- **Portable Export / Import**:
  - `.pdfclone.zip` (lossless native bundle with tiny `donor.pdf` carrying raw annotation/link objects)
  - `.pdfclone.json` (single human-readable JSON file)
  - `.xfdf` (ISO 19444-1 comments/annotations interoperability)
- **Desktop GUI & CLI**:
  - Windows desktop GUI with editable and drag-and-drop source/target file path inputs, live side-by-side alignment preview, and full CLI (`inspect`, `match`, `transfer`, `export`, `import`, `batch`).
- **Unified Side-by-Side Pairing & Batch Queue GUI**:
  - Dedicated **Source** and **Target** boxes aligned row-for-row with synchronized scrolling, internal drag-to-reorder, cross-box drag-to-pair, and blank spacer slots so removing or keeping unmatched files never shifts unrelated pairs.
  - On-demand multi-tier **Auto-Pair** (`Pinned -> Exact -> Normalized -> Fuzzy`) with manual **Link Selected**, **Unlink**, and **Swap S↔T** controls, plus a **Paired Transfer Queue** supporting **Batch** actions (**Add Folders...** loads all discovered files using multi-tier pairing while preserving unpaired files in blank-spacer rows for manual linking, **Load/Save Manifest**, **Apply Mapping to All**, **Cancel**, **Retry Failed**) and per-row inspection.
  - Responsive layout with wrapping toolbars, collapsible **Transfer Settings** bar, interactive column headers with double-click fit-to-content, persisted pane/column widths in `config/settings.json`, and Windows `>260`-character long-path drag-and-drop support.
- **Fully Portable**:
  - Settings are stored in `./config/settings.json` next to the executable (never writes to `%APPDATA%` or the Windows Registry).
  - Safe output by default (`<target>_cloned.pdf`); optional **Overwrite target PDF** mode (GUI checkbox or CLI `--overwrite` / `--in-place`) with toggleable `.bak` backup (`Create .bak backup` in GUI, `--backup` / `--no-backup` in CLI).

---

## Quick Start

### Portable Windows Release (`.zip`)
1. Download and extract [`PDFAnnotationCloner-v1.2.2-win64-portable.zip`](https://github.com/Hypercub3/pdf-annotation-cloner/releases/latest).
2. Double-click `PDFAnnotationCloner.exe` for the desktop GUI, or run `pdf-cloner.exe --help` from a terminal.

### Running from Python Source
```powershell
pip install -e .
python -m pdf_cloner.gui.app
# or double-click PDFAnnotationCloner.exe in the repo root (prefers live Python source via .venv/PATH before dist/), or use run_gui.bat / run_cli.bat
```

## CLI Examples

```powershell
# Inspect a PDF
pdf-cloner inspect source.pdf

# Transfer with automatic page matching and content-aware alignment
pdf-cloner transfer source.pdf target.pdf --auto-match --align content_aware

# Transfer with explicit range rules and dry-run preview
pdf-cloner transfer source.pdf target.pdf --ranges "1-12->1-12, 13-400->15-402" --dry-run

# Export & import portable lossless bundle
pdf-cloner export source.pdf book.pdfclone.zip
pdf-cloner import book.pdfclone.zip target.pdf --offset 2

# Batch transfer matching folders (recursive, multi-tier pairing, with JSON summary report)
pdf-cloner batch --source-dir .\annotated --target-dir .\clean --output-dir .\out --recursive --auto-match --report-json batch_report.json

# Batch transfer using a manifest file and global offset (overwrite targets directly without .bak backups)
pdf-cloner batch --manifest batch_manifest.json --offset 2 --overwrite --no-backup
```

## Running Tests

```powershell
python -m pytest
```

## Building the Portable `.zip` Release

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1
```
Output is written to `dist/PDFAnnotationCloner-v1.2.2-win64-portable.zip`.
