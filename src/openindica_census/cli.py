"""CLI entrypoint for OpenIndica-Census."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from openindica_census.export import export_table_bundle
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
    tbl.add_row("Pass rate", f"{report.pass_rate * 100:.2f}%")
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


if __name__ == "__main__":
    app()
