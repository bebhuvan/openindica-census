"""Facing-spread (verso + recto) and multi-page table stitching engine."""

from __future__ import annotations

from typing import Any


def stitch_facing_spread(
    verso: dict[str, Any],
    recto: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Horizontally stitch a facing two-page spread (verso cols 1..k + recto cols k+1..n).

    Returns (stitched_table, warnings).
    """
    warnings: list[str] = []
    v_cols = verso.get("columns") or []
    r_cols = recto.get("columns") or []
    v_rows = verso.get("rows") or []
    r_rows = recto.get("rows") or []

    # Re-index recto columns sequentially after verso
    offset = len(v_cols)
    merged_cols: list[dict[str, Any]] = list(v_cols)
    for i, rc in enumerate(r_cols):
        merged_cols.append(
            {
                "col_index": offset + i,
                "printed_col_num": rc.get("printed_col_num", ""),
                "header_path": list(rc.get("header_path") or []),
            }
        )

    # Align non-section rows 1:1 by order; warn if row counts differ
    v_data = [r for r in v_rows if r.get("row_type") != "section_header"]
    r_data = [r for r in r_rows if r.get("row_type") != "section_header"]

    if len(v_data) != len(r_data):
        warnings.append(
            f"Facing spread row-count mismatch: verso has {len(v_data)} data/total rows, "
            f"recto has {len(r_data)}; aligned up to min length."
        )

    merged_rows: list[dict[str, Any]] = []
    r_iter = iter(r_data)
    for vr in v_rows:
        if vr.get("row_type") == "section_header":
            merged_rows.append(dict(vr))
            continue
        rr = next(r_iter, None)
        v_cells = list(vr.get("cells") or [])
        r_cells = list(rr.get("cells") or []) if rr is not None else [""] * len(r_cols)
        if len(r_cells) != len(r_cols):
            warnings.append(
                f"Recto row {vr.get('row_index')} ({vr.get('row_label')}) had {len(r_cells)} cells, expected {len(r_cols)}."
            )
        merged_rows.append(
            {
                "row_index": vr.get("row_index"),
                "row_type": vr.get("row_type"),
                "group_path": list(vr.get("group_path") or []),
                "row_label": vr.get("row_label", ""),
                "cells": v_cells + r_cells,
            }
        )

    stitched = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": f"{verso.get('printed_page_number', '')}-{recto.get('printed_page_number', '')}",
        "table_title": f"{verso.get('table_title', '').strip()} {recto.get('table_title', '').strip()}".strip(),
        "is_facing_spread_half": "none",
        "columns": merged_cols,
        "rows": merged_rows,
        "footnotes": list(verso.get("footnotes") or []) + list(recto.get("footnotes") or []),
    }
    return stitched, warnings
