"""Scholarly multi-format exporter: Diplomatic CSV, Tidy CSV, Parquet, Frictionless DataPackage, SHA-256."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from openindica_census.reconcile import (
    ReconciliationReport,
    expand_ditto_label,
    parse_census_number,
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def export_table_bundle(
    table: dict[str, Any],
    report: ReconciliationReport,
    out_dir: Path,
    table_id: str,
    source_page_url: str,
    errata: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Export one reconciled census table into Diplomatic CSV, Tidy CSV, Parquet, and metadata."""
    dip_dir = out_dir / "csv_diplomatic"
    tidy_dir = out_dir / "csv_tidy"
    pq_dir = out_dir / "parquet"
    for d in (dip_dir, tidy_dir, pq_dir):
        d.mkdir(parents=True, exist_ok=True)

    columns = table.get("columns") or []
    rows = table.get("rows") or []

    # Build failure lookup by (row_index, col_index)
    failed_coords: set[tuple[int, int]] = set()
    for chk in report.checks:
        if chk.status == "fail" and chk.row_index is not None:
            for ci in chk.col_indices:
                failed_coords.add((chk.row_index, ci))

    # 1. Diplomatic CSV (1:1 with printed table)
    dip_path = dip_dir / f"{table_id}.csv"
    col_headers = [
        " > ".join(c.get("header_path") or [f"col_{c.get('col_index')}"])
        for c in columns
    ]
    with dip_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["row_index", "row_type", "group_path", "row_label", *col_headers])
        for r in rows:
            gp = " > ".join(r.get("group_path") or [])
            writer.writerow(
                [r.get("row_index"), r.get("row_type"), gp, r.get("row_label", ""), *(r.get("cells") or [])]
            )

    # 2. Tidy CSV + Parquet rows (long format with ditto expansion & cell-level verification status)
    tidy_rows: list[dict[str, Any]] = []
    prev_prefix: str | None = None
    for r in rows:
        r_idx = int(r.get("row_index", -1))
        r_type = str(r.get("row_type", "data"))
        if r_type == "section_header":
            prev_prefix = None
            continue
        gp = " > ".join(r.get("group_path") or [])
        raw_label = str(r.get("row_label", ""))
        tidy_label, prev_prefix = expand_ditto_label(raw_label, prev_prefix)
        cells = r.get("cells") or []
        for c_idx, col in enumerate(columns):
            raw_cell = str(cells[c_idx]) if c_idx < len(cells) else ""
            pc = parse_census_number(raw_cell)
            if pc.is_illegible:
                ver_status = "illegible"
            elif (r_idx, c_idx) in failed_coords:
                ver_status = "flagged_discrepancy"
            else:
                ver_status = "verified_exact"

            tidy_rows.append(
                {
                    "table_id": table_id,
                    "row_index": r_idx,
                    "row_type": r_type,
                    "group_path": gp,
                    "row_label_diplomatic": raw_label,
                    "row_label_tidy": tidy_label,
                    "col_index": int(col.get("col_index", c_idx)),
                    "printed_col_num": str(col.get("printed_col_num", "")),
                    "header_path": " > ".join(col.get("header_path") or []),
                    "raw_text": raw_cell,
                    "value_numeric": pc.value,
                    "is_nil": pc.is_nil,
                    "is_illegible": pc.is_illegible,
                    "footnote_marker": pc.footnote_marker or "",
                    "verification_status": ver_status,
                    "source_page_url": source_page_url,
                }
            )

    tidy_path = tidy_dir / f"{table_id}.tidy.csv"
    fieldnames = [
        "table_id",
        "row_index",
        "row_type",
        "group_path",
        "row_label_diplomatic",
        "row_label_tidy",
        "col_index",
        "printed_col_num",
        "header_path",
        "raw_text",
        "value_numeric",
        "is_nil",
        "is_illegible",
        "footnote_marker",
        "verification_status",
        "source_page_url",
    ]
    with tidy_path.open("w", newline="", encoding="utf-8") as f:
        dict_writer = csv.DictWriter(f, fieldnames=fieldnames)
        dict_writer.writeheader()
        dict_writer.writerows(tidy_rows)

    # 3. Parquet export
    pq_path = pq_dir / f"{table_id}.parquet"
    if tidy_rows:
        arrow_table = pa.Table.from_pylist(tidy_rows)
        pq.write_table(arrow_table, pq_path, compression="zstd")

    # 4. Errata ledger (if any confirmed source print errors)
    errata_path = out_dir / "errata_ledger.csv"
    if errata is not None:
        with errata_path.open("w", newline="", encoding="utf-8") as f:
            ew = csv.DictWriter(
                f,
                fieldnames=[
                    "table_id",
                    "row_label",
                    "column_header",
                    "printed_value",
                    "expected_value",
                    "diff",
                    "classification",
                    "evidence",
                    "source_page_url",
                ],
            )
            ew.writeheader()
            ew.writerows(errata)

    # 5. Frictionless datapackage.json + MANIFEST.sha256
    files_to_hash = [dip_path, tidy_path]
    if pq_path.exists():
        files_to_hash.append(pq_path)
    if errata_path.exists():
        files_to_hash.append(errata_path)

    datapackage = {
        "profile": "tabular-data-package",
        "name": f"openindica-census-{table_id}",
        "title": table.get("table_title") or table_id,
        "licenses": [{"name": "CC0-1.0", "path": "https://creativecommons.org/publicdomain/zero/1.0/"}],
        "resources": [
            {
                "name": f"{table_id}-diplomatic",
                "path": str(dip_path.relative_to(out_dir)),
                "format": "csv",
                "mediatype": "text/csv",
            },
            {
                "name": f"{table_id}-tidy",
                "path": str(tidy_path.relative_to(out_dir)),
                "format": "csv",
                "mediatype": "text/csv",
            },
        ],
        "reconciliation": report.to_dict(),
    }
    dp_path = out_dir / "datapackage.json"
    dp_path.write_text(json.dumps(datapackage, indent=2, ensure_ascii=False))
    files_to_hash.append(dp_path)

    manifest_lines = [
        f"{_sha256(p)}  {p.relative_to(out_dir)}" for p in sorted(files_to_hash)
    ]
    manifest_path = out_dir / "MANIFEST.sha256"
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    return {
        "diplomatic_csv": str(dip_path),
        "tidy_csv": str(tidy_path),
        "parquet": str(pq_path) if pq_path.exists() else None,
        "datapackage": str(dp_path),
        "manifest": str(manifest_path),
        "tidy_row_count": len(tidy_rows),
    }
