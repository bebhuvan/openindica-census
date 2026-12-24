"""Segregated multi-format PaddleOCR secondary verification corpus & witness comparison.

Emits all PaddleOCR artifacts cleanly isolated inside ``<release_dir>/paddle_ocr/``:
- ``README.md`` — Documentation of the independent secondary OCR corpus
- ``pages.jsonl`` — Per-page layout ``block_bbox``, SHA-256 provenance, and raw Markdown
- ``full_document.md`` — Standalone full-volume Markdown reading edition from PaddleOCR
- ``tables_html/nXXXX_bYY.html`` — Verbatim HTML ``<table>`` blocks with provenance headers
- ``tables_csv/nXXXX_bYY.csv`` — Span-expanded 2D diplomatic CSVs per detected table block
- ``paddle_tables.parquet`` — Unified long-format Parquet of all PaddleOCR table cells
- ``witness_comparison.parquet`` & ``witness_comparison.csv`` — Cell-level Primary vs. PaddleOCR ledger
"""

from __future__ import annotations

import csv
import html as html_lib
import json
import re
import shutil
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from openindica_census.paddle_client import (
    PaddlePageResult,
    SimpleHTMLTableParser,
    _norm_cell_val,
    _norm_label,
    html_table_to_schema,
)
from openindica_census.reconcile import (
    CheckResult,
    is_area_aga_column,
    is_currency_column,
    is_integer_count_column,
    parse_census_number,
    reconcile_table,
)
from openindica_census.stitch import (
    group_columns_by_page_half,
    resolve_cell_provenance,
)

PADDLE_TABLES_ARROW_SCHEMA = pa.schema(
    [
        ("ia_id", pa.string()),
        ("scan_page", pa.int64()),
        ("printed_page", pa.string()),
        ("table_block_index", pa.int64()),
        ("bbox_json", pa.string()),
        ("row_index", pa.int64()),
        ("col_index", pa.int64()),
        ("row_label", pa.string()),
        ("column_header", pa.string()),
        ("value_raw", pa.string()),
        ("value_numeric", pa.float64()),
        ("is_nil", pa.bool_()),
        ("source_page_url", pa.string()),
    ]
)

WITNESS_COMPARISON_FIELDNAMES: list[str] = [
    "table_id",
    "scan_page",
    "printed_page",
    "row_index",
    "col_index",
    "row_label",
    "column_header",
    "primary_raw",
    "primary_numeric",
    "paddle_raw",
    "paddle_numeric",
    "paddle_matched_row_label",
    "row_match_score",
    "comparison_status",
    "primary_verification_status",
    "source_page_url",
]

HEALED_CELLS_FIELDNAMES: list[str] = [
    "table_id",
    "scan_page",
    "row_index",
    "col_index",
    "row_label",
    "old_raw",
    "healed_raw",
    "row_match_score",
    "horiz_checks_closed",
    "vert_checks_closed",
    "witness",
    "source_page_url",
]

WITNESS_COMPARISON_ARROW_SCHEMA = pa.schema(
    [
        ("table_id", pa.string()),
        ("scan_page", pa.int64()),
        ("printed_page", pa.string()),
        ("row_index", pa.int64()),
        ("col_index", pa.int64()),
        ("row_label", pa.string()),
        ("column_header", pa.string()),
        ("primary_raw", pa.string()),
        ("primary_numeric", pa.float64()),
        ("paddle_raw", pa.string()),
        ("paddle_numeric", pa.float64()),
        ("paddle_matched_row_label", pa.string()),
        ("row_match_score", pa.float64()),
        ("comparison_status", pa.string()),
        ("primary_verification_status", pa.string()),
        ("source_page_url", pa.string()),
    ]
)


_LATEX_INF_RE = re.compile(r"\$?\s*\\+infty\s*\$?", re.IGNORECASE)
_UNICODE_DASH_TRANS = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
    }
)


def _pick_scan_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    return int(val)


def _norm_witness_val(raw: Any) -> str:
    """Normalize witness cell tokens (LaTeX `$\\infty$` <-> `∞`, unicode dashes `–`/`—`/`−` <-> `-`)."""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return ""
    s = _LATEX_INF_RE.sub("∞", s).replace("&infin;", "∞").strip()
    if s == "∞":
        return "∞"
    normed = _norm_cell_val(s)
    if not normed:
        return ""
    return normed.translate(_UNICODE_DASH_TRANS)


def _resolve_sidecar(
    rec: dict[str, Any],
    paddle_dir: Path | None,
) -> Path | None:
    scan_page = _pick_scan_int(rec.get("scan_page"), 0)
    if paddle_dir is not None:
        cand = paddle_dir / f"n{scan_page:04d}.paddle.json"
        if cand.is_file():
            return cand
    if rec.get("paddle_sidecar_path"):
        cand2 = Path(str(rec["paddle_sidecar_path"]))
        if cand2.is_file():
            return cand2
    return None


def extract_unified_paddle_rows(
    paddle_res: PaddlePageResult,
    expected_cols: int,
) -> list[dict[str, Any]]:
    """Extract `(row_label, cells)` rows from Paddle table blocks, handling split horizontal/vertical blocks."""
    tblocks = list(paddle_res.table_blocks or [])
    if not tblocks:
        return []

    parsed_blocks: list[tuple[tuple[float, float, float, float], list[dict[str, Any]], int]] = []
    for blk in tblocks:
        html_str = str(blk.get("block_content") or "")
        if not html_str.strip():
            continue
        bbox_raw = blk.get("block_bbox") or [0, 0, 0, 0]
        bbox = (
            tuple(float(v) for v in bbox_raw[:4])
            if isinstance(bbox_raw, (list, tuple)) and len(bbox_raw) >= 4
            else (0.0, 0.0, 0.0, 0.0)
        )
        cols, rows = html_table_to_schema(html_str, expected_cols=expected_cols)
        if rows:
            parsed_blocks.append((bbox, rows, len(cols)))

    if not parsed_blocks:
        return []
    if len(parsed_blocks) == 1:
        return parsed_blocks[0][1]

    # Check if horizontally split side-by-side blocks sum to expected_cols (e.g. n0054: 13 + 3 = 16)
    by_x = sorted(parsed_blocks, key=lambda item: item[0][0])
    if expected_cols > 0:
        parser_grids: list[tuple[tuple[float, float, float, float], list[list[str]]]] = []
        for blk in tblocks:
            p = SimpleHTMLTableParser()
            p.feed(str(blk.get("block_content") or ""))
            g = p.to_grid()
            if g:
                bbox_raw = blk.get("block_bbox") or [0, 0, 0, 0]
                bbox = (
                    tuple(float(v) for v in bbox_raw[:4])
                    if isinstance(bbox_raw, (list, tuple)) and len(bbox_raw) >= 4
                    else (0.0, 0.0, 0.0, 0.0)
                )
                max_w = max(len(r) for r in g)
                norm_g = [r + [""] * (max_w - len(r)) for r in g]
                parser_grids.append((bbox, norm_g))
        if len(parser_grids) >= 2:
            parser_grids.sort(key=lambda item: item[0][0])
            heights = [b[3] - b[1] for b, _ in parser_grids]
            y_spans_match = min(heights) >= 0.6 * max(1.0, max(heights))
            row_counts = [len(g) for _, g in parser_grids]
            total_raw_w = sum(len(g[0]) for _, g in parser_grids)
            if (
                y_spans_match
                and max(row_counts) - min(row_counts) <= 3
                and expected_cols <= total_raw_w <= expected_cols + 3
            ):
                min_r = min(row_counts)
                joined_html_rows = []
                for ri in range(min_r):
                    combined_cells = []
                    for _, g in parser_grids:
                        combined_cells.extend(f"<td>{html_lib.escape(c)}</td>" for c in g[ri])
                    joined_html_rows.append("<tr>" + "".join(combined_cells) + "</tr>")
                _, merged_rows = html_table_to_schema(
                    "<table>" + "".join(joined_html_rows) + "</table>",
                    expected_cols=expected_cols,
                )
                if merged_rows:
                    return merged_rows

    # Concatenate vertically stacked body blocks whose column width matches the widest data block
    best_width = max(w for _, _, w in by_x)
    by_y = sorted(parsed_blocks, key=lambda item: item[0][1])
    stacked: list[dict[str, Any]] = []
    for _bbox, rows, width in by_y:
        if abs(width - best_width) <= 1 and len(rows) >= 2:
            for r in rows:
                rc = dict(r)
                rc["row_index"] = len(stacked)
                stacked.append(rc)
    if stacked:
        return stacked
    return max(parsed_blocks, key=lambda item: len(item[1]) * max(1, item[2]))[1]


def match_primary_rows_to_paddle(
    primary_rows: list[dict[str, Any]],
    primary_local_cols: list[int],
    paddle_rows: list[dict[str, Any]],
) -> dict[int, tuple[dict[str, Any], float]]:
    """Align primary `(row_pos -> (paddle_row, score))` using label + numeric cell signature + position.

    Prevents duplicate generic labels (`Males`, `Females`, `Total`, `""`) from collapsing onto row 0.
    """
    if not primary_rows or not paddle_rows or not primary_local_cols:
        return {}

    n_prim = max(1, len(primary_rows))
    n_pad = max(1, len(paddle_rows))
    n_cols = len(primary_local_cols)

    pad_norm_lbls = [_norm_label(str(pr.get("row_label") or "")) for pr in paddle_rows]
    pad_norm_cells = [
        [_norm_witness_val(c) for c in (pr.get("cells") or [])] for pr in paddle_rows
    ]

    used_paddle: set[int] = set()
    aligned: dict[int, tuple[dict[str, Any], float]] = {}

    for p_idx, prow in enumerate(primary_rows):
        p_lbl = _norm_label(str(prow.get("row_label") or ""))
        p_cells_all = prow.get("cells") or []
        p_vals = [
            _norm_witness_val(p_cells_all[c]) if 0 <= c < len(p_cells_all) else ""
            for c in primary_local_cols
        ]
        p_rel = p_idx / n_prim

        best_j: int | None = None
        best_score = -1.0

        for j, _prow_pad in enumerate(paddle_rows):
            if j in used_paddle:
                continue
            pad_cells = pad_norm_cells[j]
            if not pad_cells:
                continue

            # Numeric cell agreement fraction across columns
            comparable = 0
            matches = 0
            for ci, pv in enumerate(p_vals):
                if ci >= len(pad_cells):
                    break
                wv = pad_cells[ci]
                if pv or wv:
                    comparable += 1
                    if pv == wv:
                        matches += 1
            cell_sim = (matches / comparable) if comparable > 0 else 0.0

            # Label similarity (handle generic/empty labels without trusting label alone)
            w_lbl = pad_norm_lbls[j]
            if p_lbl and w_lbl:
                lbl_sim = 1.0 if p_lbl == w_lbl else SequenceMatcher(None, p_lbl, w_lbl).ratio()
            elif not p_lbl and not w_lbl:
                lbl_sim = 0.75
            else:
                lbl_sim = 0.35

            pos_pen = abs(p_rel - (j / n_pad))
            is_generic = p_lbl in ("", "males", "females", "male", "female", "total", "grand total", "subtotal")
            if is_generic:
                score = 0.70 * cell_sim + 0.20 * lbl_sim + 0.10 * (1.0 - pos_pen)
                min_accept = 0.42 if n_cols >= 3 else 0.55
            else:
                score = 0.45 * lbl_sim + 0.45 * cell_sim + 0.10 * (1.0 - pos_pen)
                min_accept = 0.50

            if score >= min_accept and score > best_score:
                best_score = score
                best_j = j

        if best_j is not None:
            used_paddle.add(best_j)
            aligned[p_idx] = (paddle_rows[best_j], round(best_score, 3))

    return aligned


def _check_sig(chk: CheckResult) -> tuple[str, int | None, tuple[int, ...]]:
    return (chk.rule, chk.row_index, tuple(chk.col_indices))


def heal_tables_with_2d_paddle_witness(
    assembled_tables: list[dict[str, Any]],
    paddle_dir: Path | None,
) -> list[dict[str, Any]]:
    """Anti-Goodhart 2D orthogonal witness cell healer ($0 Stage 2).

    Substitutes a cached PaddleOCR-VL-1.8 cell value ONLY when ALL hold:
    1. Cell `(r, c)` sits at the 2D orthogonal intersection of at least one failing
       `horizontal_*` check AND at least one failing `vertical_*` check.
    2. PaddleOCR aligned cleanly (`row_match_score >= 0.55`) and independently read a
       distinct valid numeric value (`pad_val != prim_val`, not `[illegible]`).
    3. Substituting `pad_raw` at `(r, c)` closes >= 1 failing horizontal check AND >= 1
       failing vertical check on `(r, c)` to exact `pass`, with ZERO regressions on any
       previously passing check in the table.
    """
    if paddle_dir is None or not paddle_dir.is_dir():
        return []

    paddle_cache: dict[int, PaddlePageResult | None] = {}

    def _get_paddle(sp: int) -> PaddlePageResult | None:
        if sp not in paddle_cache:
            cand = paddle_dir / f"n{sp:04d}.paddle.json"
            if cand.is_file():
                try:
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    paddle_cache[sp] = (
                        PaddlePageResult.from_dict(data, from_cache=True)
                        if isinstance(data, dict)
                        else None
                    )
                except (OSError, json.JSONDecodeError):
                    paddle_cache[sp] = None
            else:
                paddle_cache[sp] = None
        return paddle_cache[sp]

    healed_ledger: list[dict[str, Any]] = []

    for tbl_idx, tbl in enumerate(assembled_tables):
        cols = tbl.get("columns") or []
        all_rows = tbl.get("rows") or []
        data_rows = [r for r in all_rows if r.get("row_type") != "section_header"]
        if not cols or not data_rows:
            continue

        rep = reconcile_table(tbl)
        if rep.failed == 0:
            continue

        # Map row_index -> row dict
        row_by_ridx: dict[int, dict[str, Any]] = {
            int(r.get("row_index", idx)): r for idx, r in enumerate(all_rows)
        }

        # Build Paddle cell candidate lookup: (row_index, global_col_index) -> (pad_raw, score, scan_page)
        default_scans = [int(p) for p in (tbl.get("source_scan_pages") or [])] or [0]
        half_groups = group_columns_by_page_half(cols)

        paddle_candidates: dict[tuple[int, int], tuple[str, float, int]] = {}
        for _slot_half, col_idxs in half_groups:
            by_sp_and_cols: dict[tuple[int, tuple[int, ...]], list[dict[str, Any]]] = {}
            for r in data_rows:
                row_sp: int | None = None
                active_cols: list[int] = []
                for g_ci in col_idxs:
                    c_obj = cols[g_ci]
                    c_with_idx = c_obj if c_obj.get("col_index") == g_ci else {**c_obj, "col_index": g_ci}
                    c_sp, _ = resolve_cell_provenance(
                        r, c_with_idx, default_scans, fallback_to_row_scan=False
                    )
                    if c_sp is not None:
                        if row_sp is None:
                            row_sp = c_sp
                        if c_sp == row_sp:
                            active_cols.append(g_ci)
                if row_sp is not None and active_cols:
                    by_sp_and_cols.setdefault((row_sp, tuple(active_cols)), []).append(r)

            for (sp, active_col_tuple), sp_rows in by_sp_and_cols.items():
                active_col_list = list(active_col_tuple)
                pres = _get_paddle(sp)
                if pres is None:
                    continue
                pad_rows = extract_unified_paddle_rows(pres, expected_cols=len(active_col_list))
                matched = match_primary_rows_to_paddle(sp_rows, active_col_list, pad_rows)
                for l_pos, (pad_r, m_score) in matched.items():
                    if m_score < 0.55:
                        continue
                    r_idx = int(sp_rows[l_pos].get("row_index", l_pos))
                    pad_cells = pad_r.get("cells") or []
                    for local_ci, global_ci in enumerate(active_col_list):
                        if local_ci < len(pad_cells):
                            paddle_candidates[(r_idx, global_ci)] = (
                                str(pad_cells[local_ci]).strip(),
                                m_score,
                                sp,
                            )

        if not paddle_candidates:
            continue

        # Iterate up to 2 passes in case resolving one 2D cell unlocks another clean 2D intersection
        for _pass_no in range(2):
            horiz_fail_by_coord: dict[tuple[int, int], int] = {}
            vert_fail_by_coord: dict[tuple[int, int], int] = {}
            for chk in rep.checks:
                if chk.status != "fail":
                    continue
                if chk.rule.startswith("horizontal_") and chk.row_index is not None:
                    for ci in chk.col_indices:
                        horiz_fail_by_coord[(chk.row_index, ci)] = (
                            horiz_fail_by_coord.get((chk.row_index, ci), 0) + 1
                        )
                elif chk.rule.startswith("vertical_"):
                    r_list = chk.row_indices or ([chk.row_index] if chk.row_index is not None else [])
                    for ri in r_list:
                        if ri is None:
                            continue
                        for ci in chk.col_indices:
                            vert_fail_by_coord[(ri, ci)] = vert_fail_by_coord.get((ri, ci), 0) + 1

            ortho_coords = sorted(set(horiz_fail_by_coord) & set(vert_fail_by_coord))
            if not ortho_coords:
                break

            made_change = False
            pass_sigs_before = {_check_sig(c) for c in rep.checks if c.status == "pass"}

            for r_idx, c_idx in ortho_coords:
                cand_info = paddle_candidates.get((r_idx, c_idx))
                row_obj = row_by_ridx.get(r_idx)
                if cand_info is None or row_obj is None:
                    continue
                pad_raw, m_score, sp = cand_info
                cells_list = row_obj.get("cells") or []
                if not pad_raw or c_idx >= len(cells_list):
                    continue
                old_raw = str(cells_list[c_idx])
                col_meta = cols[c_idx]
                c_is_cur = is_currency_column(col_meta)
                c_is_aga = is_area_aga_column(col_meta)
                c_is_int = is_integer_count_column(col_meta)
                old_pc = parse_census_number(
                    old_raw, is_currency=c_is_cur, is_area_aga=c_is_aga, is_integer_count=c_is_int
                )
                pad_pc = parse_census_number(
                    pad_raw, is_currency=c_is_cur, is_area_aga=c_is_aga, is_integer_count=c_is_int
                )
                if pad_pc.is_illegible or pad_pc.value is None:
                    continue
                if old_pc.value is not None and abs(old_pc.value - pad_pc.value) < 1e-6:
                    continue

                # Trial substitution
                cells_list[c_idx] = pad_raw
                cand_rep = reconcile_table(tbl)
                pass_sigs_after = {_check_sig(c) for c in cand_rep.checks if c.status == "pass"}

                # Zero regressions allowed on any previously passing check
                if not pass_sigs_before.issubset(pass_sigs_after):
                    cells_list[c_idx] = old_raw
                    continue

                new_h_fails = sum(
                    1
                    for chk in cand_rep.checks
                    if chk.status == "fail"
                    and chk.rule.startswith("horizontal_")
                    and chk.row_index == r_idx
                    and c_idx in chk.col_indices
                )
                new_v_fails = sum(
                    1
                    for chk in cand_rep.checks
                    if chk.status == "fail"
                    and chk.rule.startswith("vertical_")
                    and c_idx in chk.col_indices
                    and r_idx in (chk.row_indices or ([chk.row_index] if chk.row_index is not None else []))
                )

                h_closed = horiz_fail_by_coord.get((r_idx, c_idx), 0) - new_h_fails
                v_closed = vert_fail_by_coord.get((r_idx, c_idx), 0) - new_v_fails
                if h_closed >= 1 and v_closed >= 1 and cand_rep.failed < rep.failed:
                    healed_cols = sorted(set([int(x) for x in (row_obj.get("healed_cols") or [])] + [c_idx]))
                    row_obj["healed_cols"] = healed_cols
                    pre_map = dict(row_obj.get("pre_heal_cells") or {})
                    pre_map.setdefault(str(c_idx), old_raw)
                    row_obj["pre_heal_cells"] = pre_map
                    if not row_obj.get("crop_provenance_ref"):
                        row_obj["crop_provenance_ref"] = f"paddle_ocr:2d_orthogonal:{old_raw}->{pad_raw}"
                    healed_ledger.append(
                        {
                            "table_index": tbl_idx,
                            "scan_page": sp,
                            "row_index": r_idx,
                            "col_index": c_idx,
                            "row_label": str(row_obj.get("row_label") or ""),
                            "old_raw": old_raw,
                            "healed_raw": pad_raw,
                            "row_match_score": m_score,
                            "horiz_checks_closed": h_closed,
                            "vert_checks_closed": v_closed,
                            "witness": "PaddleOCR-VL-1.8:2d_orthogonal",
                        }
                    )
                    rep = cand_rep
                    pass_sigs_before = pass_sigs_after
                    made_change = True
                else:
                    cells_list[c_idx] = old_raw

            if not made_change or rep.failed == 0:
                break

    return healed_ledger


def build_witness_comparison_rows(
    assembled_tables: list[dict[str, Any]],
    table_ids: list[str],
    tidy_status_lookup: dict[tuple[str, int, int], str],
    paddle_by_scan: dict[int, PaddlePageResult],
    ia_id: str,
    source_url_by_scan: dict[int, str] | None = None,
    default_item_url: str | None = None,
) -> list[dict[str, Any]]:
    """Build cell-by-cell Primary vs. PaddleOCR witness comparison rows across all assembled tables."""
    comparison_rows: list[dict[str, Any]] = []
    url_map = source_url_by_scan or {}

    for tid, tbl in zip(table_ids, assembled_tables, strict=True):
        cols = tbl.get("columns") or []
        rows = [r for r in (tbl.get("rows") or []) if r.get("row_type") != "section_header"]
        if not cols or not rows:
            continue

        default_scans = [int(p) for p in (tbl.get("source_scan_pages") or [])] or [0]
        half_groups = group_columns_by_page_half(cols)

        for _slot_half, col_idxs in half_groups:
            # Group rows by the physical scan page and active non-synthesized columns for this page half
            rows_by_scan_and_cols: dict[tuple[int, tuple[int, ...]], list[dict[str, Any]]] = {}
            for r in rows:
                row_sp: int | None = None
                active_cols: list[int] = []
                for g_ci in col_idxs:
                    c_obj = cols[g_ci]
                    c_with_idx = c_obj if c_obj.get("col_index") == g_ci else {**c_obj, "col_index": g_ci}
                    c_sp, _ = resolve_cell_provenance(
                        r, c_with_idx, default_scans, fallback_to_row_scan=False
                    )
                    if c_sp is not None:
                        if row_sp is None:
                            row_sp = c_sp
                        if c_sp == row_sp:
                            active_cols.append(g_ci)
                if row_sp is not None and active_cols:
                    rows_by_scan_and_cols.setdefault((row_sp, tuple(active_cols)), []).append(r)

            for (sp, active_col_tuple), sp_rows in rows_by_scan_and_cols.items():
                active_col_list = list(active_col_tuple)
                pres = paddle_by_scan.get(sp)
                pad_rows = (
                    extract_unified_paddle_rows(pres, expected_cols=len(active_col_list))
                    if pres is not None
                    else []
                )
                matched = match_primary_rows_to_paddle(sp_rows, active_col_list, pad_rows)
                src_url = url_map.get(sp) or (
                    f"{default_item_url}#page={sp}" if (default_item_url and "archive.org" not in default_item_url)
                    else f"https://archive.org/details/{ia_id}/page/n{sp}"
                )

                for local_r_pos, prow in enumerate(sp_rows):
                    r_idx = int(prow.get("row_index", local_r_pos))
                    r_lbl = str(prow.get("row_label") or "")
                    ppage = str(prow.get("printed_page") or tbl.get("printed_page_number") or "")
                    pcells = prow.get("cells") or []
                    m_entry = matched.get(local_r_pos)
                    pad_row = m_entry[0] if m_entry else None
                    m_score = m_entry[1] if m_entry else 0.0
                    pad_cells = (pad_row or {}).get("cells") or []
                    pad_lbl = str((pad_row or {}).get("row_label") or "")

                    for local_ci, global_ci in enumerate(active_col_list):
                        col_meta = cols[global_ci]
                        chdr = " > ".join(str(h) for h in (col_meta.get("header_path") or []) if str(h).strip())
                        prim_raw = str(pcells[global_ci]) if global_ci < len(pcells) else ""
                        c_is_cur = is_currency_column(col_meta)
                        c_is_aga = is_area_aga_column(col_meta)
                        c_is_int = is_integer_count_column(col_meta)
                        prim_pc = parse_census_number(
                            prim_raw, is_currency=c_is_cur, is_area_aga=c_is_aga, is_integer_count=c_is_int
                        )
                        prim_vstatus = tidy_status_lookup.get((tid, r_idx, global_ci), "unchecked")

                        if pad_row is None or m_score < 0.55 or local_ci >= len(pad_cells):
                            pad_raw = str(pad_cells[local_ci]) if (pad_row is not None and local_ci < len(pad_cells)) else ""
                            pad_num = None
                            c_status = "unmatched_in_paddle"
                        else:
                            pad_raw = str(pad_cells[local_ci])
                            pad_pc = parse_census_number(
                                pad_raw, is_currency=c_is_cur, is_area_aga=c_is_aga, is_integer_count=c_is_int
                            )
                            pad_num = pad_pc.value
                            if prim_raw.strip() == pad_raw.strip():
                                c_status = "exact_match"
                            elif (
                                _norm_witness_val(prim_raw) != ""
                                and _norm_witness_val(prim_raw) == _norm_witness_val(pad_raw)
                            ) or (
                                prim_pc.value is not None
                                and pad_pc.value is not None
                                and abs(prim_pc.value - pad_pc.value) < 1e-6
                                and not (prim_raw.strip() == "" and pad_pc.is_nil)
                                and not (pad_raw.strip() == "" and prim_pc.is_nil)
                            ):
                                c_status = "numeric_match"
                            else:
                                c_status = "digit_disagreement"

                        comparison_rows.append(
                            {
                                "table_id": tid,
                                "scan_page": sp,
                                "printed_page": ppage,
                                "row_index": r_idx,
                                "col_index": global_ci,
                                "row_label": r_lbl,
                                "column_header": chdr,
                                "primary_raw": prim_raw,
                                "primary_numeric": prim_pc.value,
                                "paddle_raw": pad_raw,
                                "paddle_numeric": pad_num,
                                "paddle_matched_row_label": pad_lbl,
                                "row_match_score": m_score,
                                "comparison_status": c_status,
                                "primary_verification_status": prim_vstatus,
                                "source_page_url": src_url,
                            }
                        )

    return comparison_rows


def export_paddle_corpus(
    release_dir: Path,
    page_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    table_ids: list[str],
    tidy_rows_full: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any],
    paddle_dir: Path | None = None,
    healed_ledger: list[dict[str, Any]] | None = None,
    source_url_by_scan: dict[int, str] | None = None,
) -> dict[str, Any] | None:
    """Write the complete segregated ``<release_dir>/paddle_ocr/`` multi-format secondary corpus."""
    # Remove any legacy top-level loose paddle_ocr.jsonl clutter
    legacy_loose = release_dir / "paddle_ocr.jsonl"
    if legacy_loose.is_file():
        legacy_loose.unlink()

    ordered = sorted(page_records, key=lambda r: _pick_scan_int(r.get("scan_page"), 0))
    default_item_url = str((volume_meta.get("source") or {}).get("item_url") or "")
    url_map: dict[int, str] = dict(source_url_by_scan or {})
    for rec in ordered:
        sp = _pick_scan_int(rec.get("scan_page"), 0)
        u = str(rec.get("source_page_url") or (rec.get("image_provenance") or {}).get("source_page_url") or "")
        if u and sp not in url_map:
            url_map[sp] = u
    paddle_by_scan: dict[int, PaddlePageResult] = {}
    jsonl_lines: list[str] = []
    md_sections: list[str] = []
    table_cell_rows: list[dict[str, Any]] = []
    html_files_written = 0
    written_html_names: set[str] = set()
    written_csv_names: set[str] = set()

    p_root = release_dir / "paddle_ocr"
    html_dir = p_root / "tables_html"
    csv_dir = p_root / "tables_csv"

    title = str(((volume_meta.get("bibliographic") or {}).get("title")) or ia_id)
    md_sections.append(f"# {title} — Independent PaddleOCR-VL-1.8 Secondary Corpus\n")

    for rec in ordered:
        scan_page = _pick_scan_int(rec.get("scan_page"), 0)
        sidecar = _resolve_sidecar(rec, paddle_dir)
        if sidecar is None:
            continue
        try:
            pdata = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(pdata, dict):
            continue

        pres = PaddlePageResult.from_dict(pdata, from_cache=True)
        paddle_by_scan[scan_page] = pres

        ext = rec.get("extraction") if isinstance(rec.get("extraction"), dict) else {}
        printed_page = str(
            ext.get("printed_page_number")
            or rec.get("printed_page")
            or (rec.get("image_provenance") or {}).get("printed_page")
            or ""
        )
        source_url = str(
            rec.get("source_page_url")
            or (rec.get("image_provenance") or {}).get("source_page_url")
            or f"https://archive.org/details/{ia_id}/page/n{scan_page}"
        )
        img_sha = str(
            (rec.get("image_provenance") or {}).get("image_sha256")
            or rec.get("image_sha256")
            or ""
        )

        entry = {
            "schema_version": "openindica-census-paddle-v1",
            "ia_id": ia_id,
            "scan_page": scan_page,
            "printed_page": printed_page,
            "source_page_url": source_url,
            "image_sha256": img_sha,
            "model": pres.model,
            "image_size": pres.image_size,
            "latency_s": pres.latency_s,
            "table_blocks_count": len(pres.table_blocks),
            "markdown_text": pres.markdown_text,
            "blocks": pres.blocks,
        }
        jsonl_lines.append(json.dumps(entry, ensure_ascii=False))

        pp_label = f" (Printed p. {printed_page})" if printed_page else ""
        md_sections.append(
            f"## Scan n{scan_page:04d}{pp_label}\n\n"
            f"- Source scan: {source_url}\n\n"
            f"{pres.markdown_text.strip() or '*(No OCR text extracted)*'}\n"
        )

        for b_idx, blk in enumerate(pres.table_blocks):
            raw_html = str(blk.get("block_content") or "").strip()
            if not raw_html:
                continue
            html_dir.mkdir(parents=True, exist_ok=True)
            csv_dir.mkdir(parents=True, exist_ok=True)
            stem = f"n{scan_page:04d}_b{b_idx:02d}"
            bbox_json = json.dumps(blk.get("block_bbox") or [])

            html_doc = (
                "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"/>"
                f"<title>{html_lib.escape(ia_id)} {stem}</title></head><body>\n"
                f"<!-- scan_page={scan_page} printed_page={html_lib.escape(printed_page)} "
                f"bbox={html_lib.escape(bbox_json)} source={html_lib.escape(source_url)} -->\n"
                f"{raw_html}\n</body></html>\n"
            )
            (html_dir / f"{stem}.html").write_text(html_doc, encoding="utf-8")
            written_html_names.add(f"{stem}.html")
            html_files_written += 1

            parser = SimpleHTMLTableParser()
            parser.feed(raw_html)
            grid = parser.to_grid()
            with (csv_dir / f"{stem}.csv").open("w", newline="", encoding="utf-8") as cf:
                cw = csv.writer(cf)
                for grow in grid:
                    cw.writerow(grow)
            written_csv_names.add(f"{stem}.csv")

            cols_s, rows_s = html_table_to_schema(raw_html)
            for r_obj in rows_s:
                ri = int(r_obj.get("row_index", 0))
                rlbl = str(r_obj.get("row_label") or "")
                for ci, cell_txt in enumerate(r_obj.get("cells") or []):
                    chdr = (
                        " > ".join(cols_s[ci].get("header_path") or [])
                        if ci < len(cols_s)
                        else f"col_{ci}"
                    )
                    pc = parse_census_number(str(cell_txt))
                    table_cell_rows.append(
                        {
                            "ia_id": ia_id,
                            "scan_page": scan_page,
                            "printed_page": printed_page,
                            "table_block_index": b_idx,
                            "bbox_json": bbox_json,
                            "row_index": ri,
                            "col_index": ci,
                            "row_label": rlbl,
                            "column_header": chdr,
                            "value_raw": str(cell_txt),
                            "value_numeric": pc.value,
                            "is_nil": bool(pc.is_nil),
                            "source_page_url": source_url,
                        }
                    )

    if not jsonl_lines:
        if p_root.is_dir():
            shutil.rmtree(p_root)
        return None

    # Purge stale HTML/CSV table blocks from any earlier export into the same directory
    if html_dir.is_dir():
        for stale_p in html_dir.iterdir():
            if stale_p.is_file() and stale_p.name not in written_html_names:
                stale_p.unlink()
    if csv_dir.is_dir():
        for stale_p in csv_dir.iterdir():
            if stale_p.is_file() and stale_p.name not in written_csv_names:
                stale_p.unlink()

    p_root.mkdir(parents=True, exist_ok=True)
    pages_jsonl = p_root / "pages.jsonl"
    pages_jsonl.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")

    full_md = p_root / "full_document.md"
    full_md.write_text("\n---\n\n".join(md_sections) + "\n", encoding="utf-8")

    paddle_cells_count = len(table_cell_rows)
    tables_pq = p_root / "paddle_tables.parquet"
    pq.write_table(
        pa.Table.from_pylist(table_cell_rows, schema=PADDLE_TABLES_ARROW_SCHEMA),
        tables_pq,
        compression="zstd",
    )
    table_cell_rows.clear()

    tidy_status_lookup = {
        (str(r["table_id"]), int(r["row_index"]), int(r["col_index"])): str(r["verification_status"])
        for r in tidy_rows_full
    }
    comp_rows = build_witness_comparison_rows(
        assembled_tables=assembled_tables,
        table_ids=table_ids,
        tidy_status_lookup=tidy_status_lookup,
        paddle_by_scan=paddle_by_scan,
        ia_id=ia_id,
        source_url_by_scan=url_map,
        default_item_url=default_item_url,
    )

    healed_rows_out: list[dict[str, Any]] = []
    for h in healed_ledger or []:
        t_idx = int(h.get("table_index", -1))
        tid = table_ids[t_idx] if 0 <= t_idx < len(table_ids) else str(h.get("table_id") or "")
        sp = _pick_scan_int(h.get("scan_page"), 0)
        surl = url_map.get(sp) or (
            f"{default_item_url}#page={sp}"
            if (default_item_url and "archive.org" not in default_item_url)
            else f"https://archive.org/details/{ia_id}/page/n{sp}"
        )
        healed_rows_out.append(
            {
                "table_id": tid,
                "scan_page": sp,
                "row_index": int(h.get("row_index", 0)),
                "col_index": int(h.get("col_index", 0)),
                "row_label": str(h.get("row_label") or ""),
                "old_raw": str(h.get("old_raw") or ""),
                "healed_raw": str(h.get("healed_raw") or ""),
                "row_match_score": float(h.get("row_match_score") or 0.0),
                "horiz_checks_closed": int(h.get("horiz_checks_closed") or 0),
                "vert_checks_closed": int(h.get("vert_checks_closed") or 0),
                "witness": str(h.get("witness") or "PaddleOCR-VL-1.8:2d_orthogonal"),
                "source_page_url": surl,
            }
        )
    healed_csv = p_root / "healed_cells_ledger.csv"
    with healed_csv.open("w", newline="", encoding="utf-8") as hf:
        hw = csv.DictWriter(hf, fieldnames=HEALED_CELLS_FIELDNAMES)
        hw.writeheader()
        hw.writerows(healed_rows_out)

    comp_pq = p_root / "witness_comparison.parquet"
    pq.write_table(
        pa.Table.from_pylist(comp_rows, schema=WITNESS_COMPARISON_ARROW_SCHEMA),
        comp_pq,
        compression="zstd",
    )

    comp_csv = p_root / "witness_comparison.csv"
    with comp_csv.open("w", newline="", encoding="utf-8") as wf:
        ww = csv.DictWriter(wf, fieldnames=WITNESS_COMPARISON_FIELDNAMES)
        ww.writeheader()
        ww.writerows(comp_rows)

    n_compared = len(comp_rows)
    n_agree = 0
    n_disagree = 0
    n_unmatched = 0
    witness_disagreements: dict[tuple[str, int, int], dict[str, Any]] = {}
    witness_agreed_coords: set[tuple[str, int, int]] = set()
    for r in comp_rows:
        cst = r["comparison_status"]
        coord_key = (str(r["table_id"]), int(r["row_index"]), int(r["col_index"]))
        if cst in ("exact_match", "numeric_match"):
            n_agree += 1
            witness_agreed_coords.add(coord_key)
        elif cst == "digit_disagreement":
            n_disagree += 1
            witness_disagreements[coord_key] = {
                "scan_page": int(r["scan_page"]),
                "printed_page": str(r["printed_page"] or ""),
                "row_label": str(r["row_label"] or ""),
                "column_header": str(r["column_header"] or ""),
                "primary_raw": str(r["primary_raw"] or ""),
                "primary_numeric": r["primary_numeric"],
                "paddle_raw": str(r["paddle_raw"] or ""),
                "paddle_numeric": r["paddle_numeric"],
            }
        elif cst == "unmatched_in_paddle":
            n_unmatched += 1
    comp_rows.clear()
    comparable = n_agree + n_disagree
    agree_rate = None if comparable == 0 else round(n_agree / comparable, 4)

    readme_text = (
        f"# Segregated PaddleOCR-VL-1.8 Secondary Corpus — `{ia_id}`\n\n"
        "This directory holds the **independent secondary extraction** produced by `PaddleOCR-VL-1.8`, "
        "segregated cleanly from the primary VLM data store for cross-verification and auditability.\n\n"
        "## Summary\n"
        f"- **Pages extracted:** {len(jsonl_lines)}\n"
        f"- **Table blocks exported:** {html_files_written} (`tables_html/`, `tables_csv/`)\n"
        f"- **Total PaddleOCR table cells:** {paddle_cells_count:,} (`paddle_tables.parquet`)\n"
        f"- **Primary cells cross-compared:** {n_compared:,} "
        f"({n_agree:,} agreeing, {n_disagree:,} digit disagreements, {n_unmatched:,} unmatched"
        + (f"; comparable agreement rate: **{agree_rate * 100:.2f}%**" if agree_rate is not None else "")
        + ")\n\n"
        "## Files in This Folder\n"
        "- `pages.jsonl` — Per-page layout `block_bbox` coordinates, SHA-256 provenance, and raw Markdown.\n"
        "- `full_document.md` — Complete standalone reading edition assembled from PaddleOCR.\n"
        "- `tables_html/*.html` — Raw HTML `<table>` blocks per scan page.\n"
        "- `tables_csv/*.csv` — `colspan`/`rowspan`-expanded 2D CSVs per table block.\n"
        "- `paddle_tables.parquet` — Long-format Parquet of all PaddleOCR table cells (also in `volume.duckdb` / `volume.sqlite` as `paddle_tables`).\n"
        "- `witness_comparison.parquet` & `witness_comparison.csv` — Cell-by-cell Primary vs. PaddleOCR verification ledger (also in `volume.duckdb` / `volume.sqlite` as `paddle_witness_comparison`).\n"
        "- `healed_cells_ledger.csv` — Full audit trail of anti-Goodhart 2D orthogonal witness cell heals (`old_raw -> healed_raw`, `row_match_score`, checks closed; also in DuckDB/SQLite as `paddle_healed_cells`).\n"
    )
    (p_root / "README.md").write_text(readme_text, encoding="utf-8")

    return {
        "pages_jsonl": pages_jsonl,
        "full_document_md": full_md,
        "tables_parquet": tables_pq,
        "witness_comparison_parquet": comp_pq,
        "witness_comparison_csv": comp_csv,
        "healed_cells_csv": healed_csv,
        "healed_cells_rows": healed_rows_out,
        "witness_disagreements": witness_disagreements,
        "witness_agreed_coords": witness_agreed_coords,
        "summary": {
            "pages_count": len(jsonl_lines),
            "table_blocks_exported": html_files_written,
            "paddle_cells_count": paddle_cells_count,
            "primary_cells_compared": n_compared,
            "cells_agreeing": n_agree,
            "digit_disagreements": n_disagree,
            "unmatched_in_paddle": n_unmatched,
            "comparable_agreement_rate": agree_rate,
            "healed_cells_count": len(healed_rows_out),
        },
    }
