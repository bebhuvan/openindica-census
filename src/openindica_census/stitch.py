"""Facing-spread (verso + recto) and vertical multi-page table continuation stitching."""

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
        "source_scan_pages": list(verso.get("source_scan_pages") or []) + list(recto.get("source_scan_pages") or []),
    }
    return stitched, warnings


def _col_signature(table: dict[str, Any]) -> tuple[str, ...]:
    cols = table.get("columns") or []
    return tuple(
        " > ".join(h.strip().lower().rstrip(".") for h in (c.get("header_path") or []))
        for c in cols
    )


def can_continue_vertically(prev_table: dict[str, Any], next_table: dict[str, Any]) -> bool:
    """Return True if next_table is a vertical multi-page continuation of prev_table."""
    p_cols = prev_table.get("columns") or []
    n_cols = next_table.get("columns") or []
    if not p_cols or len(p_cols) != len(n_cols):
        return False

    # If previous table already ended with a grand_total, start a new table
    p_rows = [r for r in (prev_table.get("rows") or []) if r.get("row_type") != "section_header"]
    if p_rows and p_rows[-1].get("row_type") == "grand_total":
        return False

    # Same column signature OR explicit continuation marker in next title
    next_title = str(next_table.get("table_title") or "").lower()
    if _col_signature(prev_table) == _col_signature(next_table):
        return True
    return any(k in next_title for k in ("contd", "continued", "cont."))


def stitch_vertical_continuations(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge consecutive tables that continue the same schema across multiple pages."""
    if not tables:
        return []

    stitched_list: list[dict[str, Any]] = []
    cur = dict(tables[0])
    cur["rows"] = [dict(r) for r in (cur.get("rows") or [])]
    cur["footnotes"] = list(cur.get("footnotes") or [])
    cur["source_scan_pages"] = list(cur.get("source_scan_pages") or [])

    for nxt in tables[1:]:
        if can_continue_vertically(cur, nxt):
            # Append rows and re-index sequentially
            base_idx = len(cur["rows"])
            for offset, r in enumerate(nxt.get("rows") or []):
                rc = dict(r)
                rc["row_index"] = base_idx + offset
                cur["rows"].append(rc)
            cur["footnotes"] = list(dict.fromkeys(cur["footnotes"] + list(nxt.get("footnotes") or [])))
            cur["source_scan_pages"] = list(
                dict.fromkeys(cur["source_scan_pages"] + list(nxt.get("source_scan_pages") or []))
            )
            cur["printed_page_number"] = (
                f"{cur.get('printed_page_number', '')}, {nxt.get('printed_page_number', '')}"
            ).strip(", ")
        else:
            stitched_list.append(cur)
            cur = dict(nxt)
            cur["rows"] = [dict(r) for r in (cur.get("rows") or [])]
            cur["footnotes"] = list(cur.get("footnotes") or [])
            cur["source_scan_pages"] = list(cur.get("source_scan_pages") or [])

    stitched_list.append(cur)
    return stitched_list
