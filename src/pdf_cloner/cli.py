"""Typer + Rich CLI for PDF Annotation Cloner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from pdf_cloner import __version__
from pdf_cloner.engine import TransferEngine, load_mapping_file, save_mapping_file
from pdf_cloner.matcher import build_offset_mapping, parse_range_rules
from pdf_cloner.models import (
    AlignmentMode,
    MergePolicy,
    PageMapping,
    TransferCategory,
    TransferOptions,
    TransferReport,
    UnmappedPolicy,
)
from pdf_cloner.pdf_io import open_pikepdf

app = typer.Typer(
    name="pdf-cloner",
    help="Transfer outlines, links, page labels, comments/annotations, and metadata between PDFs.",
    no_args_is_help=True,
)
console = Console()


def _parse_categories(raw: str | None) -> set[TransferCategory]:
    if not raw:
        return {
            TransferCategory.OUTLINE,
            TransferCategory.LINKS,
            TransferCategory.PAGE_LABELS,
            TransferCategory.ANNOTATIONS,
        }
    if raw.strip().lower() == "all":
        return set(TransferCategory)
    cats: set[TransferCategory] = set()
    for part in raw.split(","):
        key = part.strip().lower()
        if key:
            cats.add(TransferCategory(key))
    return cats


def _parse_merge_policies(items: list[str] | None) -> dict[TransferCategory, MergePolicy]:
    policies = {
        TransferCategory.OUTLINE: MergePolicy.REPLACE,
        TransferCategory.LINKS: MergePolicy.MERGE,
        TransferCategory.PAGE_LABELS: MergePolicy.REPLACE,
        TransferCategory.ANNOTATIONS: MergePolicy.MERGE,
        TransferCategory.METADATA: MergePolicy.MERGE,
    }
    for item in items or []:
        if "=" not in item:
            raise typer.BadParameter(f"Expected category=policy, got '{item}'")
        k, v = item.split("=", 1)
        policies[TransferCategory(k.strip().lower())] = MergePolicy(v.strip().lower())
    return policies


def _print_report(report: TransferReport) -> None:
    title = "Dry-Run Transfer Report" if report.dry_run else "Transfer Report"
    table = Table(title=title)
    table.add_column("Category", style="cyan")
    table.add_column("Added", justify="right")
    table.add_column("Replaced", justify="right")
    table.add_column("Merged", justify="right")
    table.add_column("Dup Skipped", justify="right")
    table.add_column("Unmapped Skipped", justify="right")
    table.add_column("Snapped", justify="right")

    for cat in TransferCategory:
        st = report.stats.get(cat)
        if st is None:
            continue
        table.add_row(
            cat.value,
            str(st.added),
            str(st.replaced),
            str(st.merged_existing),
            str(st.skipped_duplicate),
            str(st.skipped_unmapped),
            str(st.snapped_unmapped),
        )
    console.print(table)
    console.print(
        f"Mapped pages: [green]{report.mapped_pages}[/green], "
        f"Unmapped pages: [yellow]{report.unmapped_pages}[/yellow]"
    )
    if report.output_path:
        console.print(f"Output: [bold]{report.output_path}[/bold]")
    if report.backup_path:
        console.print(f"Backup: [bold]{report.backup_path}[/bold]")
    for w in report.warnings:
        console.print(f"[yellow]Warning:[/yellow] {w}")


def _resolve_mapping_for_pdfs(
    engine: TransferEngine,
    source: Path,
    target: Path,
    *,
    offset: int | None,
    ranges: str | None,
    auto_match: bool,
    map_file: Path | None,
    src_password: str,
    tgt_password: str,
) -> PageMapping | None:
    if map_file is not None:
        return load_mapping_file(map_file)
    if auto_match:
        return engine.auto_match(
            source, target, source_password=src_password, target_password=tgt_password
        )
    if offset is not None or ranges is not None:
        with (
            open_pikepdf(source, src_password) as sp,
            open_pikepdf(target, tgt_password) as tp,
        ):
            sc, tc = len(sp.pages), len(tp.pages)
        if ranges is not None:
            return parse_range_rules(ranges, sc, tc)
        assert offset is not None
        return build_offset_mapping(sc, tc, offset)
    return None


@app.command()
def version() -> None:
    """Show the application version."""
    console.print(f"pdf-cloner {__version__}")


@app.command()
def inspect(
    pdf: Path = typer.Argument(..., exists=True, help="Path to PDF file"),
    password: str = typer.Option("", "--password", "-p", help="PDF password if encrypted"),
) -> None:
    """Inspect a PDF's pages, outline, page labels, links, and annotations."""
    engine = TransferEngine()
    info = engine.inspect_pdf(pdf, password=password)

    table = Table(title=f"Inspection: {info.path.name}")
    table.add_column("Property", style="cyan")
    table.add_column("Value")
    table.add_row("Pages", str(info.page_count))
    table.add_row("Encrypted", str(info.encrypted))
    table.add_row("Outline Nodes", str(info.outline_count))
    table.add_row("Page Label Rules", str(info.page_label_rules))
    table.add_row("Links", str(info.link_count))
    table.add_row("Annotations", str(info.annotation_count))
    if info.annotation_subtypes:
        subs = ", ".join(f"{k}: {v}" for k, v in sorted(info.annotation_subtypes.items()))
        table.add_row("Annotation Subtypes", subs)
    table.add_row("Named Destinations", str(info.named_dest_count))
    console.print(table)


@app.command()
def match(
    source: Path = typer.Argument(..., exists=True, help="Source PDF"),
    target: Path = typer.Argument(..., exists=True, help="Target PDF"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Save mapping JSON"),
    source_password: str = typer.Option("", "--source-password"),
    target_password: str = typer.Option("", "--target-password"),
) -> None:
    """Automatically match pages between source and target PDFs."""
    engine = TransferEngine()
    mapping = engine.auto_match(
        source, target, source_password=source_password, target_password=target_password
    )
    if output is not None:
        save_mapping_file(mapping, output)
        console.print(f"Saved mapping to [bold]{output}[/bold]")

    low = [e for e in mapping.entries if e.target_page is None or e.confidence < 0.5]
    console.print(
        f"Matched {mapping.mapped_count()}/{mapping.source_page_count} source pages "
        f"(target has {mapping.target_page_count} pages). Low-confidence/unmapped: {len(low)}"
    )
    for e in low[:20]:
        tgt_str = str(e.target_page + 1) if e.target_page is not None else "UNMAPPED"
        console.print(f"  src {e.source_page + 1} -> {tgt_str} (conf={e.confidence:.2f})")


@app.command()
def transfer(
    source: Path = typer.Argument(..., exists=True, help="Source PDF with customizations"),
    target: Path = typer.Argument(..., exists=True, help="Target PDF to receive customizations"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output PDF path"),
    in_place: bool = typer.Option(False, "--in-place", help="Overwrite target (creates .bak)"),
    categories: Optional[str] = typer.Option(
        None,
        "--categories",
        "-c",
        help="Comma-separated: outline,links,page_labels,annotations,metadata or 'all'",
    ),
    merge: Optional[list[str]] = typer.Option(
        None, "--merge", "-m", help="Per-category policy e.g. annotations=replace"
    ),
    offset: Optional[int] = typer.Option(None, "--offset", help="Global page offset"),
    ranges: Optional[str] = typer.Option(None, "--ranges", help="Range rules e.g. '1-10->1-10, 11-50->13-52'"),
    auto_match: bool = typer.Option(False, "--auto-match", help="Auto-match pages visually+text"),
    map_file: Optional[Path] = typer.Option(None, "--map-file", help="Page mapping JSON file"),
    align: AlignmentMode = typer.Option(AlignmentMode.PAGE_BOX, "--align"),
    unmapped: UnmappedPolicy = typer.Option(UnmappedPolicy.PRESERVE_UNLINKED, "--unmapped"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview changes without writing"),
    source_password: str = typer.Option("", "--source-password"),
    target_password: str = typer.Option("", "--target-password"),
) -> None:
    """Transfer customizations from SOURCE PDF to TARGET PDF."""
    engine = TransferEngine()
    opts = TransferOptions(
        categories=_parse_categories(categories),
        merge_policies=_parse_merge_policies(merge),
        alignment_mode=align,
        unmapped_policy=unmapped,
        in_place=in_place,
        dry_run=dry_run,
    )
    mapping = _resolve_mapping_for_pdfs(
        engine,
        source,
        target,
        offset=offset,
        ranges=ranges,
        auto_match=auto_match,
        map_file=map_file,
        src_password=source_password,
        tgt_password=target_password,
    )
    report = engine.transfer(
        source,
        target,
        output,
        mapping=mapping,
        options=opts,
        source_password=source_password,
        target_password=target_password,
    )
    _print_report(report)


@app.command("export")
def export_cmd(
    source: Path = typer.Argument(..., exists=True, help="Source PDF"),
    output: Path = typer.Argument(..., help="Output (.pdfclone.zip, .pdfclone.json, or .xfdf)"),
    categories: Optional[str] = typer.Option(None, "--categories", "-c"),
    password: str = typer.Option("", "--password", "-p"),
) -> None:
    """Export customizations from a PDF to a portable bundle or XFDF."""
    engine = TransferEngine()
    cats = _parse_categories(categories) if categories else set(TransferCategory)
    out = engine.export_bundle(source, output, categories=cats, source_password=password)
    console.print(f"Exported to [bold]{out}[/bold]")


@app.command("import")
def import_cmd(
    bundle: Path = typer.Argument(..., exists=True, help="Bundle (.pdfclone.zip, .pdfclone.json, .xfdf)"),
    target: Path = typer.Argument(..., exists=True, help="Target PDF"),
    output: Optional[Path] = typer.Option(None, "--output", "-o"),
    in_place: bool = typer.Option(False, "--in-place"),
    categories: Optional[str] = typer.Option(None, "--categories", "-c"),
    merge: Optional[list[str]] = typer.Option(None, "--merge", "-m"),
    offset: Optional[int] = typer.Option(None, "--offset"),
    ranges: Optional[str] = typer.Option(None, "--ranges"),
    map_file: Optional[Path] = typer.Option(None, "--map-file"),
    align: AlignmentMode = typer.Option(AlignmentMode.PAGE_BOX, "--align"),
    unmapped: UnmappedPolicy = typer.Option(UnmappedPolicy.PRESERVE_UNLINKED, "--unmapped"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    target_password: str = typer.Option("", "--target-password"),
) -> None:
    """Import a portable bundle or XFDF onto a target PDF."""
    engine = TransferEngine()
    opts = TransferOptions(
        categories=_parse_categories(categories),
        merge_policies=_parse_merge_policies(merge),
        alignment_mode=align,
        unmapped_policy=unmapped,
        in_place=in_place,
        dry_run=dry_run,
    )
    mapping: PageMapping | None = None
    if map_file is not None:
        mapping = load_mapping_file(map_file)
    elif offset is not None or ranges is not None:
        from pdf_cloner.bundle import load_pdfclone_bundle, load_xfdf

        with open_pikepdf(target, target_password) as tp:
            tc = len(tp.pages)
        b_data = (
            load_xfdf(bundle)
            if bundle.name.lower().endswith(".xfdf")
            else load_pdfclone_bundle(bundle)
        )
        sc = max(b_data.page_count, 1)
        if ranges is not None:
            mapping = parse_range_rules(ranges, sc, tc)
        elif offset is not None:
            mapping = build_offset_mapping(sc, tc, offset)

    report = engine.import_bundle(
        bundle,
        target,
        output,
        mapping=mapping,
        options=opts,
        target_password=target_password,
    )
    _print_report(report)


@app.command()
def batch(
    manifest: Optional[Path] = typer.Option(None, "--manifest", help="JSON list of {source, target, output}"),
    source_dir: Optional[Path] = typer.Option(None, "--source-dir", help="Folder of source PDFs"),
    target_dir: Optional[Path] = typer.Option(None, "--target-dir", help="Folder of target PDFs"),
    output_dir: Optional[Path] = typer.Option(None, "--output-dir", help="Folder for outputs"),
    auto_match: bool = typer.Option(False, "--auto-match"),
    categories: Optional[str] = typer.Option(None, "--categories", "-c"),
    align: AlignmentMode = typer.Option(AlignmentMode.PAGE_BOX, "--align"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Batch-transfer customizations across multiple PDF pairs."""
    pairs: list[tuple[Path, Path, Path | None]] = []
    if manifest is not None:
        items = json.loads(manifest.read_text(encoding="utf-8"))
        for item in items:
            pairs.append(
                (
                    Path(item["source"]),
                    Path(item["target"]),
                    Path(item["output"]) if item.get("output") else None,
                )
            )
    elif source_dir is not None and target_dir is not None:
        for src in sorted(source_dir.glob("*.pdf")):
            tgt = target_dir / src.name
            if tgt.is_file():
                out = (output_dir / f"{tgt.stem}_cloned.pdf") if output_dir else None
                pairs.append((src, tgt, out))
    else:
        raise typer.BadParameter("Provide either --manifest or both --source-dir and --target-dir.")

    opts = TransferOptions(
        categories=_parse_categories(categories),
        alignment_mode=align,
        dry_run=dry_run,
    )
    engine = TransferEngine()
    results = engine.batch_transfer(pairs, auto_match=auto_match, options=opts)

    failures = 0
    table = Table(title="Batch Results")
    table.add_column("Source")
    table.add_column("Target")
    table.add_column("Status")
    for src, tgt, res in results:
        if isinstance(res, Exception):
            failures += 1
            table.add_row(src.name, tgt.name, f"[red]FAILED: {res}[/red]")
        else:
            table.add_row(src.name, tgt.name, f"[green]OK ({res.output_path})[/green]")
    console.print(table)
    if failures:
        raise typer.Exit(code=1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
