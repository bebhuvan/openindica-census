"""CLI entrypoint for OpenIndica-Census."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from openindica_census.export import export_table_bundle
from openindica_census.pipeline import assemble_volume, extract_volume, run_volume
from openindica_census.reconcile import reconcile_table

app = typer.Typer(help="OpenIndica-Census: scholarly archival census digitization & reconciliation.")
console = Console()


@app.command()
def reconcile(
    extraction_json: Annotated[Path, typer.Argument(help="Path to extracted table JSON file.")],
) -> None:
    """Run deterministic mathematical reconciliation on an extracted census table JSON."""
    payload = json.loads(extraction_json.read_text(encoding="utf-8"))
    table = payload.get("extraction", payload)
    report = reconcile_table(table)

    tbl = Table(title=f"Reconciliation Report: {extraction_json.name}")
    tbl.add_column("Metric")
    tbl.add_column("Value", justify="right")
    tbl.add_row("Columns", str(report.n_columns))
    tbl.add_row("Rows", str(report.n_rows))
    tbl.add_row("Width mismatches", str(len(report.width_mismatches)))
    tbl.add_row("Illegible cells", str(len(report.illegible_cells)))
    tbl.add_row("Checks passed", str(report.passed))
    tbl.add_row("Checks failed", str(report.failed))
    tbl.add_row("Status", report.status)
    tbl.add_row(
        "Pass rate",
        "unchecked" if report.pass_rate is None else f"{report.pass_rate * 100:.2f}%",
    )
    console.print(tbl)

    if report.failed:
        console.print("\n[bold red]Failures:[/bold red]")
        for f in report.to_dict()["failures"]:
            console.print(f"  - {f}")


@app.command()
def export(
    extraction_json: Annotated[Path, typer.Argument(help="Path to extracted table JSON file.")],
    out_dir: Annotated[Path, typer.Option("--out", "-o", help="Output directory for scholarly bundle.")],
    table_id: Annotated[str, typer.Option("--table-id", help="Canonical table identifier.")],
    source_url: Annotated[str, typer.Option("--source-url", help="Upstream scan verification URL.")],
) -> None:
    """Reconcile and export Diplomatic CSV, Tidy CSV, Parquet, Frictionless DataPackage & SHA-256."""
    payload = json.loads(extraction_json.read_text(encoding="utf-8"))
    table = payload.get("extraction", payload)
    report = reconcile_table(table)
    result = export_table_bundle(
        table=table,
        report=report,
        out_dir=out_dir,
        table_id=table_id,
        source_page_url=source_url,
    )
    console.print_json(data=result)


@app.command("extract-volume")
def extract_volume_cmd(
    ia_id: Annotated[
        str, typer.Argument(help="Internet Archive identifier (e.g. variouscensusin05unkngoog).")
    ],
    start_page: Annotated[int, typer.Option("--start", help="First scan page (inclusive).")],
    end_page: Annotated[int, typer.Option("--end", help="Last scan page (inclusive).")],
    out_dir: Annotated[Path, typer.Option("--out", "-o", help="Output working & Stage 1 directory.")],
    workers: Annotated[int, typer.Option("--workers", "-w", help="Concurrent Ember workers.")] = 4,
    band_split: Annotated[
        bool, typer.Option("--band-split/--no-band-split", help="Enable Ember 2x band-split guardrail.")
    ] = True,
    backup: Annotated[
        str,
        typer.Option(
            "--backup",
            help="Tier-2 full-page fallback & zoomed errata witness: flash, qwen-flash, helium, hydrogen, qwen, or none.",
        ),
    ] = "hydrogen",
    qwen_escalation: Annotated[
        bool,
        typer.Option(
            "--qwen/--no-qwen",
            help="Deprecated alias; pass --no-qwen to disable backup escalation (prefer --backup).",
        ),
    ] = True,
    paddle: Annotated[
        bool, typer.Option("--paddle/--no-paddle", help="Enable PaddleOCR-VL-1.8 layout & witness.")
    ] = True,
    gutter_recovery: Annotated[
        bool, typer.Option("--gutter/--no-gutter", help="Enable _w3000 edge-gutter [illegible] recovery.")
    ] = True,
    surgical_row_crops: Annotated[
        bool,
        typer.Option("--row-crops/--no-row-crops", help="Enable surgical 2x row-band recovery crops."),
    ] = True,
    stitch_continuations: Annotated[
        bool, typer.Option("--stitch-cont/--no-stitch-cont", help="Pass through continuation mode for Stage 1 errata verification.")
    ] = True,
    overwrite: Annotated[
        bool, typer.Option("--overwrite", help="Re-extract pages even if checkpoints already exist.")
    ] = False,
    pdf: Annotated[
        Path | None, typer.Option("--pdf", help="Optional local PDF path (e.g. Census Digital Library PDF).")
    ] = None,
    source_url: Annotated[
        str | None, typer.Option("--source-url", help="Optional canonical catalog URL for --pdf sources.")
    ] = None,
) -> None:
    """Stage 1 only: extract scans and write immutable per-page checkpoints & proof crops."""
    records = extract_volume(
        ia_id=ia_id,
        start_page=start_page,
        end_page=end_page,
        out_dir=out_dir,
        workers=workers,
        enable_band_split=band_split,
        enable_qwen_escalation=qwen_escalation,
        backup_model="none" if not qwen_escalation else backup,
        enable_paddle=paddle,
        enable_gutter_recovery=gutter_recovery,
        enable_surgical_row_crops=surgical_row_crops,
        stitch_continuations=stitch_continuations,
        overwrite=overwrite,
        pdf_path=pdf,
        source_url=source_url,
    )
    console.print_json(data={"ia_id": ia_id, "pages_extracted": len(records), "out_dir": str(out_dir)})


@app.command("assemble-volume")
def assemble_volume_cmd(
    ia_id: Annotated[
        str, typer.Argument(help="Internet Archive identifier (e.g. variouscensusin05unkngoog).")
    ],
    out_dir: Annotated[Path, typer.Option("--out", "-o", help="Working directory with Stage 1 pages/.")],
    start_page: Annotated[
        int | None, typer.Option("--start", help="Optional first scan page filter (inclusive).")
    ] = None,
    end_page: Annotated[
        int | None, typer.Option("--end", help="Optional last scan page filter (inclusive).")
    ] = None,
    stitch_continuations: Annotated[
        bool, typer.Option("--stitch-cont/--no-stitch-cont", help="Stitch vertical multi-page continuations.")
    ] = True,
) -> None:
    """Stage 2 ($0 API cost): assemble, reconcile, and export release artifacts from Stage 1."""
    qa = assemble_volume(
        ia_id=ia_id,
        out_dir=out_dir,
        start_page=start_page,
        end_page=end_page,
        stitch_continuations=stitch_continuations,
    )
    console.print_json(data=qa)


@app.command("run-volume")
def run_volume_cmd(
    ia_id: Annotated[str, typer.Argument(help="Internet Archive identifier (e.g. variouscensusin05unkngoog).")],
    start_page: Annotated[int, typer.Option("--start", help="First scan page (inclusive).")],
    end_page: Annotated[int, typer.Option("--end", help="Last scan page (inclusive).")],
    out_dir: Annotated[Path, typer.Option("--out", "-o", help="Output working & release directory.")],
    workers: Annotated[int, typer.Option("--workers", "-w", help="Concurrent Ember workers.")] = 4,
    band_split: Annotated[bool, typer.Option("--band-split/--no-band-split", help="Enable Ember 2x band-split guardrail.")] = True,
    backup: Annotated[
        str,
        typer.Option(
            "--backup",
            help="Tier-2 full-page fallback & zoomed errata witness: flash, qwen-flash, helium, hydrogen, qwen, or none.",
        ),
    ] = "hydrogen",
    qwen_escalation: Annotated[
        bool,
        typer.Option(
            "--qwen/--no-qwen",
            help="Deprecated alias; pass --no-qwen to disable backup escalation (prefer --backup).",
        ),
    ] = True,
    stitch_continuations: Annotated[bool, typer.Option("--stitch-cont/--no-stitch-cont", help="Stitch vertical multi-page continuations.")] = True,
    paddle: Annotated[bool, typer.Option("--paddle/--no-paddle", help="Enable PaddleOCR-VL-1.8 layout & witness.")] = True,
    gutter_recovery: Annotated[bool, typer.Option("--gutter/--no-gutter", help="Enable _w3000 edge-gutter recovery.")] = True,
    surgical_row_crops: Annotated[bool, typer.Option("--row-crops/--no-row-crops", help="Enable surgical 2x row-band recovery crops.")] = True,
    stage2_only: Annotated[bool, typer.Option("--stage2-only", help="Skip Stage 1 extraction and run Stage 2 assembly only ($0).")] = False,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="Re-extract pages even if checkpoints already exist.")] = False,
    pdf: Annotated[
        Path | None, typer.Option("--pdf", help="Optional local PDF path (e.g. Census Digital Library PDF).")
    ] = None,
    source_url: Annotated[
        str | None, typer.Option("--source-url", help="Optional canonical catalog URL for --pdf sources.")
    ] = None,
) -> None:
    """Run Stage 1 extraction (unless --stage2-only) followed by Stage 2 scholarly export."""
    qa = run_volume(
        ia_id=ia_id,
        start_page=start_page,
        end_page=end_page,
        out_dir=out_dir,
        workers=workers,
        enable_band_split=band_split,
        enable_qwen_escalation=qwen_escalation,
        backup_model="none" if not qwen_escalation else backup,
        stitch_continuations=stitch_continuations,
        enable_paddle=paddle,
        enable_gutter_recovery=gutter_recovery,
        enable_surgical_row_crops=surgical_row_crops,
        stage2_only=stage2_only,
        overwrite=overwrite,
        pdf_path=pdf,
        source_url=source_url,
    )
    console.print_json(data=qa)


if __name__ == "__main__":
    app()
