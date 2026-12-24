"""Scholarly multi-format exporter: CSV, Parquet, DuckDB, SQLite FTS5, Stata, Excel, HTML QA, and 5-layer provenance."""

from __future__ import annotations

import csv
import hashlib
import html as html_lib
import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image, ImageOps

from openindica_census.narrative import (
    write_volume_full_md,
    write_volume_narrative_md,
    write_volume_reader_html,
)
from openindica_census.paddle_corpus import (
    HEALED_CELLS_FIELDNAMES,
    export_paddle_corpus,
)
from openindica_census.provenance import (
    TIDY_SCHEMA_FIELDS,
    normalize_volume_meta,
    sha256_file,
    write_citation_bib,
    write_citation_cff,
    write_croissant_jsonld,
    write_ddi_codebook_xml,
    write_frictionless_datapackage,
    write_manifest_sha256,
    write_pages_jsonl,
    write_release_readme,
    write_volume_metadata,
)
from openindica_census.reconcile import (
    ReconciliationReport,
    expand_ditto_label,
    is_area_aga_column,
    is_currency_column,
    is_integer_count_column,
    parse_census_number,
)
from openindica_census.stitch import (
    group_columns_by_page_half,
    resolve_cell_provenance,
)

TIDY_FIELDNAMES: list[str] = [f["name"] for f in TIDY_SCHEMA_FIELDS]

TIDY_ARROW_SCHEMA = pa.schema(
    [
        ("table_id", pa.string()),
        ("scan_page", pa.int64()),
        ("printed_page", pa.string()),
        ("row_index", pa.int64()),
        ("row_type", pa.string()),
        ("group_path", pa.string()),
        ("row_label_diplomatic", pa.string()),
        ("row_label_tidy", pa.string()),
        ("col_index", pa.int64()),
        ("printed_col_num", pa.string()),
        ("header_path", pa.string()),
        ("raw_text", pa.string()),
        ("value_numeric", pa.float64()),
        ("currency_unit", pa.string()),
        ("is_nil", pa.bool_()),
        ("is_illegible", pa.bool_()),
        ("is_straddled", pa.bool_()),
        ("is_unavailable", pa.bool_()),
        ("is_not_applicable", pa.bool_()),
        ("footnote_marker", pa.string()),
        ("verification_status", pa.string()),
        ("crop_provenance_ref", pa.string()),
        ("source_page_url", pa.string()),
    ]
)

ERRATA_FIELDNAMES: list[str] = [
    "table_id",
    "scan_page",
    "printed_page",
    "row_index",
    "row_label",
    "col_indices",
    "column_header",
    "rule",
    "printed_value",
    "expected_value",
    "diff",
    "classification",
    "evidence",
    "crop_image_relpath",
    "crop_sha256",
    "source_page_url",
]

GEOGRAPHY_FIELDNAMES: list[str] = [
    "entity_id",
    "presidency_or_province",
    "division",
    "collectorate_or_district",
    "taluka_or_town",
    "row_label_canonical",
    "entity_type",
    "table_ids",
    "scan_pages",
    "source_page_urls",
    "wikidata_qid",
    "lgd_code",
]

VERIFICATION_STATUS_CODES: dict[str, int] = {
    "verified_exact": 1,
    "unchecked": 2,
    "extraction_error_healed": 3,
    "confirmed_source_print_error": 4,
    "flagged_discrepancy": 5,
    "illegible": 6,
}

ROW_TYPE_CODES: dict[str, int] = {
    "data": 1,
    "subtotal": 2,
    "total": 3,
    "grand_total": 4,
    "section_header": 5,
}

_SCAN_URL_RE = re.compile(r"https?://archive\.org/details/([^/]+)/page/n(\d+)")
_DOT_LEADER_RE = re.compile(r"(?:\s*[.…\-—_:]+)+\s*$")
_GEO_CONTD_RE = re.compile(
    r"[\s—–\-.,]*\(?\b(?:cont(?:inued|d)?\.?|concluded)\)?[\s.]*$",
    re.IGNORECASE,
)
_GEO_SEX_BRACE_RE = re.compile(
    r"(?:[\s.…—–\-]*\{?\s*\b(?:males?|females?|persons|both\s+sexes)\b\s*\}?\s*)+$",
    re.IGNORECASE,
)
_GEO_INNER_DOTS_RE = re.compile(r"(?:\s*[.…]){2,}\s*")
_GEO_FOOTNOTE_TAIL_RE = re.compile(r"(?:\s*[*@†‡§‖¶])+\s*$")
_GEO_PCA_SECTOR_SUFFIX_RE = re.compile(
    r"^(.+?)(?:[\s—–\-]+)(?:(?<!\b[A-Za-z]\.\s)(?:T|R|U)|Total|Rural|Urban)\.?$",
    re.IGNORECASE,
)
_PROMOTABLE_STUB_LABEL_RE = re.compile(
    r"^(?:t|r|u|total|rural|urban|males?|females?|persons|both\s+sexes)(?:\s+(?:areas?|sector))?$",
    re.IGNORECASE,
)
_UNEXPANDED_DITTO_RE = re.compile(r"^(?:do\.?|ditto|,,)(?:[\s,.\-—–:;]|$)", re.IGNORECASE)
_NON_GEO_LABEL_RE = re.compile(
    r"^(?:"
    r"t|r|u|"
    r"total(?:\s+of\b.*|\s+population|\s+males?|\s+females?|\s+areas?|\s+sector)?|"
    r"rural(?:\s+areas?|\s+sector|\s+population|\s+males?|\s+females?|\s+persons)?|"
    r"urban(?:\s+areas?|\s+sector|\s+population|\s+males?|\s+females?|\s+persons)?|"
    r"grand\s+total|sub-?total|males?|females?|persons|both\s+sexes|"
    r"carried\s+(?:forward|over)\b.*|brought\s+(?:forward|over)\b.*|"
    r"approximate\s+sexual.*|unspecified|all\s+religions|all\s+ages|all\s+classes|all\s+divisions|"
    r"livelihood\s+class(?:es)?\b.*|class\s+[ivx\d]+\b.*|"
    r"(?:under|above|over|up\s+to|exceeding|not\s+exceeding|below)\s+\d+\b.*|"
    r"\d+\s*(?:to|and\s+under|[-–—])\s*\d+(?:\s*(?:years?|months?|days?))?|"
    r"\d+\s*(?:\+|and\s+(?:over|above|upwards))(?:\s*years?)?|"
    r"\d+\s*(?:years?|months?|days?)|"
    r"age\s+not\s+stated|"
    r"\d+|[ivxlcdm]+"
    r")$",
    re.IGNORECASE,
)


def _first_not_none(*vals: Any) -> Any:
    """Return the first value that is neither None nor empty string, preserving integer 0."""
    for v in vals:
        if v is not None and v != "":
            return v
    return None


def _strip_unmatched_outer_parens(s: str) -> str:
    """Strip unmatched leading/trailing parentheses without breaking `(M)` or `(a) Name (M)`."""
    while s.startswith(")"):
        s = s[1:].strip()
    while s.endswith("("):
        s = s[:-1].strip()
    while s.startswith("(") and s.count("(") > s.count(")"):
        s = s[1:].strip()
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1].strip()
    return s


def _clean_geo_text(text: str) -> str:
    s = " ".join(str(text or "").split())
    s = _DOT_LEADER_RE.sub("", s)
    s = _GEO_CONTD_RE.sub("", s)
    s = _GEO_SEX_BRACE_RE.sub("", s)
    s = _GEO_INNER_DOTS_RE.sub(" ", s)
    s = _GEO_FOOTNOTE_TAIL_RE.sub("", s)
    m_sec = _GEO_PCA_SECTOR_SUFFIX_RE.match(s)
    if m_sec:
        s = m_sec.group(1)
    s = _GEO_FOOTNOTE_TAIL_RE.sub("", s)
    s = _DOT_LEADER_RE.sub("", s)
    s = s.strip(" {}[]—–-,;:")
    return _strip_unmatched_outer_parens(s).strip(" {}[]—–-,;:")


def _is_non_geographic_label(raw_label: str, tidy_label: str, clean_label: str) -> bool:
    if not clean_label:
        return True
    for cand in (tidy_label.strip(), clean_label):
        if _UNEXPANDED_DITTO_RE.match(cand):
            return True
    return bool(_NON_GEO_LABEL_RE.match(clean_label))


def _extract_ia_id_and_scan(source_page_url: str, table_id: str) -> tuple[str | None, int | None]:
    m = _SCAN_URL_RE.search(source_page_url or "")
    if m:
        return m.group(1), int(m.group(2))
    m_tid = re.match(r"^(.+?)_t\d+_n(\d+)$", table_id or "")
    if m_tid:
        return m_tid.group(1), int(m_tid.group(2))
    m_pid = re.match(r"^(.+?)_n(\d+)$", table_id or "")
    if m_pid:
        return m_pid.group(1), int(m_pid.group(2))
    return None, None


def _parse_col_indices(raw_cols: Any) -> list[int]:
    if raw_cols is None or raw_cols == "":
        return []
    if isinstance(raw_cols, int):
        return [raw_cols]
    if isinstance(raw_cols, (list, tuple, set)):
        out: list[int] = []
        for x in raw_cols:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out
    s = str(raw_cols).strip()
    if not s:
        return []
    return [int(m) for m in re.findall(r"-?\d+", s)]


def _normalize_erratum_row(err: dict[str, Any]) -> dict[str, Any]:
    col_list = _parse_col_indices(err.get("col_indices"))
    col_str = json.dumps(col_list) if col_list else str(err.get("col_indices") or "")
    row_idx = err.get("row_index")
    scan_page = err.get("scan_page")
    if scan_page is None and err.get("source_page_url"):
        _, parsed_sp = _extract_ia_id_and_scan(str(err["source_page_url"]), str(err.get("table_id") or ""))
        scan_page = parsed_sp
    return {
        "table_id": str(err.get("table_id") or ""),
        "scan_page": "" if scan_page is None else int(scan_page),
        "printed_page": str(err.get("printed_page") or ""),
        "row_index": "" if row_idx in (None, "") else int(row_idx),
        "row_label": str(err.get("row_label") or ""),
        "col_indices": col_str,
        "column_header": str(err.get("column_header") or ""),
        "rule": str(err.get("rule") or ""),
        "printed_value": "" if err.get("printed_value") in (None, "") else err.get("printed_value"),
        "expected_value": "" if err.get("expected_value") in (None, "") else err.get("expected_value"),
        "diff": "" if err.get("diff") in (None, "") else err.get("diff"),
        "classification": str(err.get("classification") or "confirmed_source_print_error"),
        "evidence": str(err.get("evidence") or ""),
        "crop_image_relpath": str(err.get("crop_image_relpath") or ""),
        "crop_sha256": str(err.get("crop_sha256") or ""),
        "source_page_url": str(err.get("source_page_url") or ""),
    }


def _build_report_coord_sets(
    table: dict[str, Any],
    report: ReconciliationReport,
) -> tuple[set[tuple[int, int]], set[tuple[int, int]], set[tuple[int, int]], bool]:
    """Extract (failed_coords, checked_coords, healed_coords, is_report_unchecked) safely."""
    rows = table.get("rows") or []
    failed_coords: set[tuple[int, int]] = {
        (int(r), int(c)) for r, c in (getattr(report, "failed_coords", None) or ())
    }
    for chk in getattr(report, "checks", []):
        if chk.status == "fail" and chk.row_index is not None:
            for ci in chk.col_indices:
                failed_coords.add((int(chk.row_index), int(ci)))

    raw_checked = getattr(report, "checked_coords", None)
    if raw_checked is not None:
        checked_coords = {(int(r), int(c)) for r, c in raw_checked}
    else:
        checked_coords = set()
        non_sec_indices = [
            int(r.get("row_index", idx))
            for idx, r in enumerate(rows)
            if r.get("row_type") != "section_header"
        ]
        for chk in getattr(report, "checks", []):
            if chk.status not in ("pass", "fail"):
                continue
            if chk.row_index is not None:
                for ci in chk.col_indices:
                    checked_coords.add((int(chk.row_index), int(ci)))
            if "vertical" in str(chk.rule) and chk.row_index is not None:
                target_r = int(chk.row_index)
                for ci in chk.col_indices:
                    for r_i in non_sec_indices:
                        if r_i <= target_r:
                            checked_coords.add((r_i, int(ci)))

    healed_coords: set[tuple[int, int]] = set()
    for source in (
        getattr(report, "healed_coords", None),
        table.get("healed_coords"),
        table.get("post_processing_healed_coords"),
    ):
        if source:
            for item in source:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    healed_coords.add((int(item[0]), int(item[1])))
    for idx, r in enumerate(rows):
        r_idx = int(r.get("row_index", idx))
        for ci in r.get("healed_cols") or []:
            healed_coords.add((r_idx, int(ci)))

    passed = int(getattr(report, "passed", 0) or 0)
    failed = int(getattr(report, "failed", 0) or 0)
    rep_status = getattr(report, "status", None)
    rep_pass_rate = getattr(report, "pass_rate", None)
    is_unchecked = (
        rep_status == "unchecked"
        or rep_pass_rate is None
        or (passed + failed == 0)
    )
    return failed_coords, checked_coords, healed_coords, is_unchecked


def _build_errata_matchers(
    table: dict[str, Any],
    table_id: str,
    source_page_url: str,
    columns: list[dict[str, Any]],
    errata: list[dict[str, Any]] | None,
) -> tuple[dict[tuple[int, int], dict[str, Any]], list[dict[str, Any]]]:
    """Build exact coordinate matcher + label-fallback list for errata entries matching this table."""
    if not errata:
        return {}, []

    ia_id, url_scan = _extract_ia_id_and_scan(source_page_url, table_id)
    scan_pages = {int(sp) for sp in (table.get("source_scan_pages") or [])}
    if url_scan is not None:
        scan_pages.add(url_scan)

    accepted_table_ids = {table_id}
    if ia_id:
        for sp in scan_pages:
            accepted_table_ids.add(f"{ia_id}_n{sp:04d}")
    for sp in scan_pages:
        accepted_table_ids.add(f"n{sp:04d}")

    col_headers = [" > ".join(c.get("header_path") or []) for c in columns]

    coord_map: dict[tuple[int, int], dict[str, Any]] = {}
    fallback_list: list[dict[str, Any]] = []

    for raw_err in errata:
        err = dict(raw_err)
        e_tid = str(err.get("table_id") or "")
        e_sp = err.get("scan_page")
        sp_match = False
        if e_sp not in (None, "") and int(e_sp) in scan_pages:
            sp_match = True
        tid_match = (not e_tid) or (e_tid in accepted_table_ids)
        if not (tid_match or sp_match):
            continue

        r_idx_raw = err.get("row_index")
        col_list = _parse_col_indices(err.get("col_indices") or err.get("col_index"))
        if r_idx_raw not in (None, "") and col_list:
            r_idx = int(r_idx_raw)
            hdr = str(err.get("column_header") or "").strip()
            matched_cols = [
                ci for ci in col_list if 0 <= ci < len(col_headers) and col_headers[ci] == hdr
            ] if hdr else []
            target_cols = matched_cols or col_list
            for ci in target_cols:
                coord_map[(r_idx, ci)] = err
        else:
            fallback_list.append(err)

    return coord_map, fallback_list


def _match_fallback_erratum(
    fallback_list: list[dict[str, Any]],
    raw_label: str,
    tidy_label: str,
    header_path: str,
    numeric_val: float | None,
) -> dict[str, Any] | None:
    if not fallback_list:
        return None
    norm_raw = raw_label.strip().lower()
    norm_tidy = tidy_label.strip().lower()
    for err in fallback_list:
        elabel = str(err.get("row_label") or "").strip().lower()
        ehdr = str(err.get("column_header") or "").strip()
        if elabel not in (norm_raw, norm_tidy):
            continue
        if ehdr and ehdr != header_path:
            continue
        pv = err.get("printed_value")
        if pv not in (None, "") and numeric_val is not None:
            try:
                if abs(float(pv) - float(numeric_val)) > 1e-4:
                    continue
            except (TypeError, ValueError):
                pass
        return err
    return None


def _is_spanned_cell(pc: Any, raw_cell: str) -> bool:
    if bool(getattr(pc, "is_spanned_placeholder", False)):
        return True
    low = raw_cell.strip().lower()
    return "[spanned]" in low or "[straddled]" in low


def _is_straddled_cell(pc: Any, raw_cell: str) -> bool:
    if bool(getattr(pc, "is_straddled", False)):
        return True
    low = raw_cell.strip().lower()
    return "[unsexed]" in low or "[spanned]" in low or "[straddled]" in low


def _resolve_scan_url(
    scan_page: int | None,
    ia_id: str | None,
    url_by_scan: dict[int, str] | None = None,
    item_url: str = "",
    fallback: str = "",
) -> str:
    if scan_page is not None and url_by_scan and int(scan_page) in url_by_scan:
        return url_by_scan[int(scan_page)]
    if item_url and "archive.org" not in item_url:
        return f"{item_url}#page={int(scan_page)}" if scan_page is not None else item_url
    if ia_id and scan_page is not None and (not fallback or "archive.org" in fallback):
        return f"https://archive.org/details/{ia_id}/page/n{int(scan_page)}"
    return fallback or (f"https://archive.org/details/{ia_id}" if ia_id else "")


def _build_tidy_rows(
    table: dict[str, Any],
    report: ReconciliationReport,
    table_id: str,
    source_page_url: str,
    errata: list[dict[str, Any]] | None = None,
    url_by_scan: dict[int, str] | None = None,
    item_url: str = "",
) -> list[dict[str, Any]]:
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    ia_id, url_scan = _extract_ia_id_and_scan(source_page_url, table_id)
    table_scan_pages = [int(p) for p in (table.get("source_scan_pages") or [])]
    default_scan_page = table_scan_pages[0] if table_scan_pages else url_scan
    default_scans = (
        table_scan_pages
        if table_scan_pages
        else ([int(default_scan_page)] if default_scan_page is not None else [])
    )
    default_printed_page = str(table.get("printed_page_number") or "")
    table_crop_ref = str(table.get("crop_provenance_ref") or "")

    failed_coords, checked_coords, healed_coords, is_report_unchecked = _build_report_coord_sets(
        table, report
    )
    err_coord_map, err_fallback_list = _build_errata_matchers(
        table, table_id, source_page_url, columns, errata
    )

    tidy_rows: list[dict[str, Any]] = []
    prev_prefix: str | None = None
    prev_outer_gp: str = ""

    for list_idx, r in enumerate(rows):
        r_idx = int(r.get("row_index", list_idx))
        r_type = str(r.get("row_type", "data"))
        if r_type == "section_header":
            prev_prefix = None
            continue

        raw_gp_items = [str(x) for x in (r.get("group_path") or [])]
        gp = " > ".join(raw_gp_items)
        cur_geo_gp = tuple(
            cleaned_g.lower()
            for g in raw_gp_items
            if (cleaned_g := _clean_geo_text(g))
            and not _is_non_geographic_label(g, g, cleaned_g)
        )
        cur_outer_gp = cur_geo_gp[0] if cur_geo_gp else ""
        if prev_outer_gp and cur_outer_gp and cur_outer_gp != prev_outer_gp:
            prev_prefix = None
        if cur_outer_gp:
            prev_outer_gp = cur_outer_gp

        raw_label = str(r.get("row_label", ""))
        tidy_label, prev_prefix = expand_ditto_label(raw_label, prev_prefix, row_type=r_type)
        cells = r.get("cells") or []

        row_scan = _first_not_none(r.get("source_scan_page"), r.get("scan_page"), default_scan_page)
        row_scan_int = None if row_scan is None else int(row_scan)
        row_printed = str(r.get("printed_page") or default_printed_page)
        row_crop_ref = str(r.get("crop_provenance_ref") or table_crop_ref)

        for c_idx, col in enumerate(columns):
            col_idx_val = int(col.get("col_index", c_idx))
            col_with_idx = col if col.get("col_index") == c_idx else {**col, "col_index": c_idx}
            resolved_sp, _ = resolve_cell_provenance(
                r,
                col_with_idx,
                default_scans,
                fallback_to_row_scan=True,
            )
            cell_scan_int = row_scan_int if resolved_sp is None else resolved_sp
            cell_url = _resolve_scan_url(
                cell_scan_int,
                ia_id,
                url_by_scan=url_by_scan,
                item_url=item_url,
                fallback=source_page_url,
            )
            raw_cell = str(cells[c_idx]) if c_idx < len(cells) else ""
            header_path = " > ".join(str(h) for h in (col.get("header_path") or []))
            pc = parse_census_number(
                raw_cell,
                is_currency=is_currency_column(col),
                is_area_aga=is_area_aga_column(col),
                is_integer_count=is_integer_count_column(col),
            )
            is_blank = bool(getattr(pc, "is_blank", raw_cell.strip() == ""))
            is_straddled = _is_straddled_cell(pc, raw_cell)
            is_spanned = _is_spanned_cell(pc, raw_cell)
            is_unavailable = bool(getattr(pc, "is_unavailable", False))
            is_not_applicable = bool(getattr(pc, "is_not_applicable", False))
            currency_unit = str(getattr(pc, "currency_unit", None) or "")

            err_match = err_coord_map.get((r_idx, c_idx)) or err_coord_map.get((r_idx, col_idx_val))
            if err_match is None and err_fallback_list:
                err_match = _match_fallback_erratum(
                    err_fallback_list, raw_label, tidy_label, header_path, pc.value
                )

            if pc.is_illegible:
                ver_status = "illegible"
            elif err_match is not None:
                ver_status = "confirmed_source_print_error"
            elif (r_idx, c_idx) in failed_coords or (r_idx, col_idx_val) in failed_coords:
                ver_status = "flagged_discrepancy"
            elif (r_idx, c_idx) in healed_coords or (r_idx, col_idx_val) in healed_coords:
                ver_status = "extraction_error_healed"
            elif (
                is_blank
                or is_report_unchecked
                or ((r_idx, c_idx) not in checked_coords and (r_idx, col_idx_val) not in checked_coords)
            ):
                ver_status = "unchecked"
            else:
                ver_status = "verified_exact"

            crop_ref = str(
                (err_match or {}).get("crop_image_relpath")
                or row_crop_ref
                or ""
            )

            tidy_rows.append(
                {
                    "table_id": table_id,
                    "scan_page": cell_scan_int,
                    "printed_page": row_printed,
                    "row_index": r_idx,
                    "row_type": r_type,
                    "group_path": gp,
                    "row_label_diplomatic": raw_label,
                    "row_label_tidy": tidy_label,
                    "col_index": c_idx,
                    "printed_col_num": str(col.get("printed_col_num", "")),
                    "header_path": header_path,
                    "raw_text": raw_cell,
                    "value_numeric": None if (is_spanned or is_blank) else pc.value,
                    "currency_unit": currency_unit,
                    "is_nil": False if is_blank else bool(pc.is_nil),
                    "is_illegible": bool(pc.is_illegible),
                    "is_straddled": is_straddled,
                    "is_unavailable": is_unavailable,
                    "is_not_applicable": is_not_applicable,
                    "footnote_marker": pc.footnote_marker or "",
                    "verification_status": ver_status,
                    "crop_provenance_ref": crop_ref,
                    "source_page_url": cell_url,
                    "_is_spanned_placeholder": is_spanned,
                    "_is_unavailable": is_unavailable,
                    "_is_not_applicable": is_not_applicable,
                }
            )
    return tidy_rows


def _strip_internal_keys(tidy_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: r[k] for k in TIDY_FIELDNAMES} for r in tidy_rows]


def export_table_bundle(
    table: dict[str, Any],
    report: ReconciliationReport,
    out_dir: Path,
    table_id: str,
    source_page_url: str,
    errata: list[dict[str, Any]] | None = None,
    write_datapackage: bool = True,
    write_manifest: bool = True,
    write_errata: bool | None = None,
    url_by_scan: dict[int, str] | None = None,
    item_url: str = "",
    tidy_rows_full: list[dict[str, Any]] | None = None,
    _artifact_cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export one reconciled census table into Diplomatic CSV, Tidy CSV, Parquet, and optional metadata."""
    dip_dir = out_dir / "csv_diplomatic"
    tidy_dir = out_dir / "csv_tidy"
    pq_dir = out_dir / "parquet"
    for d in (dip_dir, tidy_dir, pq_dir):
        d.mkdir(parents=True, exist_ok=True)

    columns = table.get("columns") or []
    rows = table.get("rows") or []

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
                [
                    r.get("row_index"),
                    r.get("row_type"),
                    gp,
                    r.get("row_label", ""),
                    *(r.get("cells") or []),
                ]
            )

    # 2. Tidy CSV + Parquet rows (long format with ditto expansion & cell-level verification status)
    if tidy_rows_full is None:
        tidy_rows_full = _build_tidy_rows(
            table=table,
            report=report,
            table_id=table_id,
            source_page_url=source_page_url,
            errata=errata,
            url_by_scan=url_by_scan,
            item_url=item_url,
        )
    tidy_rows = _strip_internal_keys(tidy_rows_full)

    tidy_path = tidy_dir / f"{table_id}.tidy.csv"
    with tidy_path.open("w", newline="", encoding="utf-8") as f:
        dict_writer = csv.DictWriter(f, fieldnames=TIDY_FIELDNAMES)
        dict_writer.writeheader()
        dict_writer.writerows(tidy_rows)

    # 3. Parquet export (Zstd + explicit schema)
    pq_path = pq_dir / f"{table_id}.parquet"
    arrow_table: pa.Table | None = None
    if tidy_rows:
        arrow_table = pa.Table.from_pylist(tidy_rows, schema=TIDY_ARROW_SCHEMA)
        pq.write_table(arrow_table, pq_path, compression="zstd")
    elif pq_path.exists():
        pq_path.unlink()

    if _artifact_cache is not None:
        _artifact_cache["tidy_rows_full"] = tidy_rows_full
        _artifact_cache["tidy_rows_clean"] = tidy_rows
        _artifact_cache["arrow_table"] = arrow_table

    # 4. Errata ledger (when writing standalone bundle)
    should_write_errata = write_manifest if write_errata is None else write_errata
    errata_path = out_dir / "errata_ledger.csv"
    if errata is not None and should_write_errata:
        with errata_path.open("w", newline="", encoding="utf-8") as f:
            ew = csv.DictWriter(f, fieldnames=ERRATA_FIELDNAMES)
            ew.writeheader()
            ew.writerows(_normalize_erratum_row(e) for e in errata)

    # 5. Frictionless datapackage.json + MANIFEST.sha256 (when requested)
    dp_path: Path | None = None
    if write_datapackage:
        ia_id, _ = _extract_ia_id_and_scan(source_page_url, table_id)
        table_resources = [
            {
                "name": f"{table_id}-diplomatic",
                "path": dip_path.relative_to(out_dir).as_posix(),
                "format": "csv",
                "mediatype": "text/csv",
            },
            {
                "name": f"{table_id}-tidy",
                "path": tidy_path.relative_to(out_dir).as_posix(),
                "profile": "tabular-data-resource",
                "format": "csv",
                "mediatype": "text/csv",
            },
        ]
        if pq_path.exists():
            table_resources.append(
                {
                    "name": f"{table_id}-parquet",
                    "path": pq_path.relative_to(out_dir).as_posix(),
                    "profile": "tabular-data-resource",
                    "format": "parquet",
                    "mediatype": "application/vnd.apache.parquet",
                }
            )
        extra_res = (
            [
                {
                    "name": "errata-ledger",
                    "path": errata_path.relative_to(out_dir).as_posix(),
                    "format": "csv",
                    "mediatype": "text/csv",
                }
            ]
            if errata_path.exists()
            else []
        )
        vol_meta = {"doc_id": ia_id or table_id, "title": table.get("table_title") or table_id}
        dp_path = write_frictionless_datapackage(
            out_dir=out_dir,
            ia_id=ia_id or table_id,
            volume_meta=vol_meta,
            table_resources=table_resources,
            extra_resources=extra_res,
            qa_report=report.to_dict(),
        )

    manifest_path: Path | None = None
    if write_manifest:
        manifest_path = write_manifest_sha256(out_dir)

    return {
        "diplomatic_csv": str(dip_path),
        "tidy_csv": str(tidy_path),
        "parquet": str(pq_path) if pq_path.exists() else None,
        "datapackage": str(dp_path) if dp_path else None,
        "manifest": str(manifest_path) if manifest_path else None,
        "tidy_row_count": len(tidy_rows),
    }


def _infer_province_from_meta(volume_meta: dict[str, Any]) -> str:
    title = str((volume_meta.get("bibliographic") or {}).get("title") or "").strip()
    m = re.search(
        r"Census\s+of\s+(?:the\s+)?([A-Z][A-Za-z.\- ]+?)(?:\s+taken\b|\s*\(|\s*,|\s+\d{4}|$)",
        title,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    return title or "India"


def _build_geography_entities(
    assembled_tables: list[dict[str, Any]],
    table_ids: list[str],
    ia_id: str,
    volume_meta: dict[str, Any],
    url_by_scan: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Extract deduplicated historical geography crosswalk hooks across all tables."""
    default_province = _infer_province_from_meta(volume_meta)
    item_url = str((volume_meta.get("source") or {}).get("item_url") or "")
    entities: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}

    for tid, tbl in zip(table_ids, assembled_tables, strict=True):
        title_low = str(tbl.get("table_title") or "").lower()
        scan_pages = tbl.get("source_scan_pages") or []
        default_scan = int(scan_pages[0]) if scan_pages else None
        prev_prefix: str | None = None
        prev_outer_gp: str = ""

        for r in tbl.get("rows") or []:
            rtype = str(r.get("row_type") or "data")
            if rtype == "section_header":
                prev_prefix = None
                continue
            raw_gp_items = [str(g).strip() for g in (r.get("group_path") or []) if str(g).strip()]
            gp = [
                cleaned_g
                for g in raw_gp_items
                if (cleaned_g := _clean_geo_text(g))
                and not _is_non_geographic_label(g, g, cleaned_g)
            ]
            cur_outer_gp = gp[0].lower() if gp else ""
            if prev_outer_gp and cur_outer_gp and cur_outer_gp != prev_outer_gp:
                prev_prefix = None
            if cur_outer_gp:
                prev_outer_gp = cur_outer_gp

            raw_label = str(r.get("row_label") or "").strip()
            tidy_label, prev_prefix = expand_ditto_label(raw_label, prev_prefix, row_type=rtype)
            clean_label = _clean_geo_text(tidy_label)
            if (
                (not clean_label or _PROMOTABLE_STUB_LABEL_RE.match(clean_label))
                and gp
                and not _UNEXPANDED_DITTO_RE.match(tidy_label)
            ):
                clean_label = gp[-1]
                gp = gp[:-1]
            if _is_non_geographic_label(raw_label, tidy_label, clean_label):
                continue
            province = default_province
            division = ""
            collectorate = ""
            taluka = ""

            if len(gp) >= 2:
                division, collectorate, taluka = gp[0], gp[1], clean_label
            elif len(gp) == 1:
                collectorate, taluka = gp[0], clean_label
            elif rtype == "subtotal" or "collectorate" in title_low or "district" in title_low:
                collectorate = clean_label
            else:
                taluka = clean_label

            if "cantonment" in title_low or "cantonment" in clean_label.lower():
                etype = "cantonment"
            elif "town" in title_low:
                etype = "town"
            elif rtype == "subtotal" or (collectorate and not taluka):
                etype = "collectorate_or_district"
            elif gp:
                etype = "taluka_or_subdivision"
            else:
                etype = "locality_or_division"

            key = (
                province.lower(),
                division.lower(),
                collectorate.lower(),
                taluka.lower(),
                clean_label.lower(),
            )
            row_scan = _first_not_none(r.get("source_scan_page"), r.get("scan_page"), default_scan)
            row_url = _resolve_scan_url(
                int(row_scan) if row_scan is not None else None,
                ia_id,
                url_by_scan=url_by_scan,
                item_url=item_url,
            )

            if key not in entities:
                eid = "geo_" + hashlib.sha1("|".join(key).encode("utf-8")).hexdigest()[:12]
                entities[key] = {
                    "entity_id": eid,
                    "presidency_or_province": province,
                    "division": division,
                    "collectorate_or_district": collectorate,
                    "taluka_or_town": taluka,
                    "row_label_canonical": clean_label,
                    "entity_type": etype,
                    "_table_ids": set(),
                    "_scan_pages": set(),
                    "_urls": set(),
                }
            rec = entities[key]
            rec["_table_ids"].add(tid)
            if row_scan is not None:
                rec["_scan_pages"].add(int(row_scan))
            rec["_urls"].add(row_url)

    out: list[dict[str, Any]] = []
    for rec in sorted(
        entities.values(),
        key=lambda d: (
            d["presidency_or_province"],
            d["division"],
            d["collectorate_or_district"],
            d["row_label_canonical"],
        ),
    ):
        out.append(
            {
                "entity_id": rec["entity_id"],
                "presidency_or_province": rec["presidency_or_province"],
                "division": rec["division"],
                "collectorate_or_district": rec["collectorate_or_district"],
                "taluka_or_town": rec["taluka_or_town"],
                "row_label_canonical": rec["row_label_canonical"],
                "entity_type": rec["entity_type"],
                "table_ids": ";".join(sorted(rec["_table_ids"])),
                "scan_pages": ";".join(str(p) for p in sorted(rec["_scan_pages"])),
                "source_page_urls": ";".join(sorted(rec["_urls"])),
                "wikidata_qid": "",
                "lgd_code": "",
            }
        )
    return out


def _sanitize_stata_name(name: str, seen: set[str]) -> str:
    clean = re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_")
    if not clean or clean[0].isdigit():
        clean = f"v_{clean}"
    clean = clean[:32]
    if clean not in seen:
        seen.add(clean)
        return clean
    idx = 1
    while True:
        suffix = f"_{idx}"
        cand = f"{clean[: 32 - len(suffix)]}{suffix}"
        if cand not in seen:
            seen.add(cand)
            return cand
        idx += 1


def _write_volume_stata_dta(
    out_path: Path,
    tidy_rows_full: list[dict[str, Any]],
    volume_meta: dict[str, Any],
) -> Path:
    """Export Stata 15 .dta with <=32-char varnames, value labels, and .a/.b/.c/.d/.e missing codes."""
    seen_names: set[str] = set()
    var_map = {name: _sanitize_stata_name(name, seen_names) for name in TIDY_FIELDNAMES}

    if tidy_rows_full:
        records: list[dict[str, Any]] = []
        for r in tidy_rows_full:
            if r.get("_is_spanned_placeholder"):
                val_num: Any = "c"
            elif r["is_illegible"]:
                val_num = "b"
            elif r.get("is_unavailable", r.get("_is_unavailable")):
                val_num = "d"
            elif r.get("is_not_applicable", r.get("_is_not_applicable")):
                val_num = "e"
            elif r["is_nil"]:
                val_num = "a"
            else:
                val_num = r["value_numeric"]

            records.append(
                {
                    var_map["table_id"]: str(r["table_id"]),
                    var_map["scan_page"]: float(r["scan_page"]) if r["scan_page"] is not None else None,
                    var_map["printed_page"]: str(r["printed_page"]),
                    var_map["row_index"]: int(r["row_index"]),
                    var_map["row_type"]: ROW_TYPE_CODES.get(str(r["row_type"]), 1),
                    var_map["group_path"]: str(r["group_path"]),
                    var_map["row_label_diplomatic"]: str(r["row_label_diplomatic"]),
                    var_map["row_label_tidy"]: str(r["row_label_tidy"]),
                    var_map["col_index"]: int(r["col_index"]),
                    var_map["printed_col_num"]: str(r["printed_col_num"]),
                    var_map["header_path"]: str(r["header_path"]),
                    var_map["raw_text"]: str(r["raw_text"]),
                    var_map["value_numeric"]: val_num,
                    var_map["currency_unit"]: str(r["currency_unit"]),
                    var_map["is_nil"]: int(bool(r["is_nil"])),
                    var_map["is_illegible"]: int(bool(r["is_illegible"])),
                    var_map["is_straddled"]: int(bool(r["is_straddled"])),
                    var_map["is_unavailable"]: int(bool(r.get("is_unavailable", r.get("_is_unavailable")))),
                    var_map["is_not_applicable"]: int(bool(r.get("is_not_applicable", r.get("_is_not_applicable")))),
                    var_map["footnote_marker"]: str(r["footnote_marker"]),
                    var_map["verification_status"]: VERIFICATION_STATUS_CODES.get(
                        str(r["verification_status"]), 2
                    ),
                    var_map["crop_provenance_ref"]: str(r["crop_provenance_ref"]),
                    var_map["source_page_url"]: str(r["source_page_url"]),
                }
            )
        df = pd.DataFrame.from_records(records)
    else:
        empty_cols: dict[str, pd.Series] = {}
        int_cols = {
            "row_index",
            "col_index",
            "row_type",
            "is_nil",
            "is_illegible",
            "is_straddled",
            "is_unavailable",
            "is_not_applicable",
            "verification_status",
        }
        flt_cols = {"scan_page", "value_numeric"}
        for name in TIDY_FIELDNAMES:
            sname = var_map[name]
            if name in int_cols:
                empty_cols[sname] = pd.Series([], dtype="int64")
            elif name in flt_cols:
                empty_cols[sname] = pd.Series([], dtype="float64")
            else:
                empty_cols[sname] = pd.Series([], dtype="object")
        df = pd.DataFrame(empty_cols)

    col_labels = {
        var_map[f["name"]]: str(f["title"])[:80]
        for f in TIDY_SCHEMA_FIELDS
    }
    value_labels: dict[str, dict[Any, str]] = {
        var_map["value_numeric"]: {
            "a": "nil/structural",
            "b": "illegible",
            "c": "straddled/spanned placeholder",
            "d": "unavailable (N.A.)",
            "e": "not applicable",
        },
        var_map["verification_status"]: {v: k for k, v in VERIFICATION_STATUS_CODES.items()},
        var_map["row_type"]: {v: k for k, v in ROW_TYPE_CODES.items()},
        var_map["is_nil"]: {0: "No", 1: "Yes"},
        var_map["is_illegible"]: {0: "No", 1: "Yes"},
        var_map["is_straddled"]: {0: "No", 1: "Yes"},
        var_map["is_unavailable"]: {0: "No", 1: "Yes"},
        var_map["is_not_applicable"]: {0: "No", 1: "Yes"},
    }
    title = str((volume_meta.get("bibliographic") or {}).get("title") or "OpenIndica Census")
    file_label = f"OpenIndica Census: {title}"[:80]

    pyreadstat.write_dta(
        df,
        str(out_path),
        file_label=file_label,
        column_labels=col_labels,
        version=15,
        variable_value_labels=value_labels,
        missing_user_values={var_map["value_numeric"]: ["a", "b", "c", "d", "e"]},
    )
    return out_path


def _unique_excel_sheet_name(base: str, existing: set[str]) -> str:
    cleaned = re.sub(r"[:\\/?*\[\]]", "_", base).strip() or "Sheet"
    cand = cleaned[:31]
    if cand not in existing:
        existing.add(cand)
        return cand
    idx = 2
    while True:
        suf = f"_{idx}"
        cand2 = f"{cleaned[: 31 - len(suf)]}{suf}"
        if cand2 not in existing:
            existing.add(cand2)
            return cand2
        idx += 1


def _auto_fit_worksheet_columns(ws: Any, min_w: int = 10, max_w: int = 44) -> None:
    for col_cells in ws.columns:
        col_idx = col_cells[0].column
        max_len = 0
        for cell in col_cells[:500]:
            val = cell.value
            if val is not None:
                s = str(val)
                if s.startswith("="):
                    continue
                max_len = max(max_len, min(len(s), max_w))
        ws.column_dimensions[get_column_letter(col_idx)].width = max(min_w, min(max_w, max_len + 3))


REVIEWER_CHECKLIST_EXCEL_HEADERS: list[str] = [
    "priority_tier",
    "scan_page",
    "printed_page",
    "table_id",
    "group_path",
    "row_index",
    "row_label",
    "col_indices",
    "col_header",
    "rule",
    "extracted_lhs",
    "computed_rhs",
    "delta",
    "participating_scan_pages",
    "paddle_disagreements",
    "what_to_verify",
    "crop_relpath",
    "source_page_url",
    "reviewer_decision",
    "reviewer_corrected_value",
    "reviewer_notes",
]


def _write_volume_excel(
    out_path: Path,
    volume_meta: dict[str, Any],
    qa_report: dict[str, Any],
    tables_manifest: list[dict[str, Any]],
    errata_rows: list[dict[str, Any]],
    geo_rows: list[dict[str, Any]],
    table_export_items: list[dict[str, Any]],
    max_table_sheets: int = 500,
    review_items: list[dict[str, Any]] | None = None,
) -> Path:
    """Create styled multi-sheet Excel workbook with Overview_QA, Reviewer_Checklist, Errata_Ledger, Geography_Crosswalk, and tables."""
    wb = openpyxl.Workbook()
    thin_side = Side(style="thin", color="D0D7DE")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    hdr_fill = PatternFill("solid", fgColor="1F3A5F")
    subhdr_fill = PatternFill("solid", fgColor="335C81")
    banner_fill = PatternFill("solid", fgColor="EDF2F7")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    bold_font = Font(name="Calibri", size=10, bold=True, color="111827")
    regular_font = Font(name="Calibri", size=10, color="111827")
    section_font = Font(name="Calibri", size=10, bold=True, color="1E3A8A")

    status_fills = {
        "verified_exact": PatternFill("solid", fgColor="EAF7EC"),
        "confirmed_source_print_error": PatternFill("solid", fgColor="FFF3CD"),
        "flagged_discrepancy": PatternFill("solid", fgColor="FADBD8"),
        "extraction_error_healed": PatternFill("solid", fgColor="E3F2FD"),
        "illegible": PatternFill("solid", fgColor="EDE7F6"),
        "unchecked": PatternFill("solid", fgColor="F3F4F6"),
    }

    bib = volume_meta.get("bibliographic") or {}
    src = volume_meta.get("source") or {}
    used_names: set[str] = set()

    # 1. Overview_QA
    ws_ov = wb.active
    ws_ov.title = _unique_excel_sheet_name("Overview_QA", used_names)
    ws_ov.append(["OpenIndica-Census Scholarly Volume Release", bib.get("title", "")])
    ws_ov["A1"].font = Font(name="Calibri", size=14, bold=True, color="1F3A5F")
    ws_ov["B1"].font = Font(name="Calibri", size=12, bold=True, color="111827")
    ws_ov.append(["Internet Archive Identifier", qa_report.get("ia_id", "")])
    ws_ov.append(["Source Archive URL", src.get("item_url", "")])
    ws_ov.append(["Pages Processed", qa_report.get("pages_processed", 0)])
    ws_ov.append(["Tables Assembled", qa_report.get("tables_assembled", 0)])
    ws_ov.append(["Math Checks Passed / Failed", f"{qa_report.get('total_math_checks_passed', 0)} / {qa_report.get('total_math_checks_failed', 0)}"])
    pr_val = qa_report.get("overall_math_pass_rate")
    ws_ov.append(["Overall Math Pass Rate", "Unchecked" if pr_val is None else f"{float(pr_val) * 100:.2f}%"])
    ws_ov.append(["Confirmed Print Errors", qa_report.get("confirmed_print_errors", 0)])
    ws_ov.append(["Total Cost (USD)", qa_report.get("total_cost_usd", 0.0)])
    if len(table_export_items) > max_table_sheets:
        ws_ov.append(
            [
                "Workbook Sheet Cap",
                (
                    f"Showing first {max_table_sheets} of {len(table_export_items)} tables as tabs; "
                    "all tables are available in csv_diplomatic/, csv_tidy/, and volume_tidy.parquet."
                ),
            ]
        )
    ws_ov.append([])

    ov_headers = [
        "table_id",
        "table_title",
        "printed_pages",
        "scan_pages",
        "columns",
        "rows",
        "checks_passed",
        "checks_failed",
        "pass_rate",
        "status",
        "illegible_count",
        "tidy_row_count",
        "source_url",
    ]
    ws_ov.append(ov_headers)
    ov_hdr_row = ws_ov.max_row
    for ci in range(1, len(ov_headers) + 1):
        c = ws_ov.cell(row=ov_hdr_row, column=ci)
        c.fill = hdr_fill
        c.font = hdr_font
        c.border = cell_border
        c.alignment = Alignment(horizontal="center", vertical="center")

    for entry in tables_manifest:
        t_pr = entry.get("pass_rate")
        t_status = entry.get("status") or ("unchecked" if t_pr is None else ("fail" if entry.get("checks_failed", 0) else "pass"))
        ws_ov.append(
            [
                entry.get("table_id", ""),
                entry.get("table_title", ""),
                entry.get("printed_pages", ""),
                ", ".join(str(x) for x in (entry.get("scan_pages") or [])),
                entry.get("columns", 0),
                entry.get("rows", 0),
                entry.get("checks_passed", 0),
                entry.get("checks_failed", 0),
                None if t_pr is None else float(t_pr),
                t_status,
                entry.get("illegible_count", 0),
                entry.get("tidy_row_count", 0),
                entry.get("source_url", ""),
            ]
        )
        r_now = ws_ov.max_row
        pr_cell = ws_ov.cell(row=r_now, column=9)
        if pr_cell.value is not None:
            pr_cell.number_format = "0.00%"
        st_cell = ws_ov.cell(row=r_now, column=10)
        if t_status == "pass":
            st_cell.fill = status_fills["verified_exact"]
        elif t_status == "fail":
            st_cell.fill = status_fills["flagged_discrepancy"]
        else:
            st_cell.fill = status_fills["unchecked"]

    ws_ov.freeze_panes = f"A{ov_hdr_row + 1}"
    _auto_fit_worksheet_columns(ws_ov)

    # 1b. Reviewer_Checklist (immediately after Overview_QA when review_items provided)
    if review_items is not None:
        signoff_hdr_fill = PatternFill("solid", fgColor="14532D")
        tier_fills = {
            "P1_ILLEGIBLE": status_fills["illegible"],
            "P2_WITNESS_SPLIT_MATH_FAIL": status_fills["flagged_discrepancy"],
            "P3_PRINTED_ERRATUM_CANDIDATE": status_fills["confirmed_source_print_error"],
        }
        ws_rev = wb.create_sheet(_unique_excel_sheet_name("Reviewer_Checklist", used_names))
        ws_rev.append(REVIEWER_CHECKLIST_EXCEL_HEADERS)
        for ci, hname in enumerate(REVIEWER_CHECKLIST_EXCEL_HEADERS, start=1):
            c = ws_rev.cell(row=1, column=ci)
            c.fill = signoff_hdr_fill if hname.startswith("reviewer_") else hdr_fill
            c.font = hdr_font
            c.border = cell_border
            c.alignment = Alignment(horizontal="center", vertical="center")
        for r_item in review_items:
            ws_rev.append(
                [
                    r_item.get("priority_tier", ""),
                    r_item.get("scan_page", ""),
                    r_item.get("printed_page", ""),
                    r_item.get("table_id", ""),
                    r_item.get("group_path", ""),
                    r_item.get("row_index", ""),
                    r_item.get("row_label", ""),
                    r_item.get("col_indices", ""),
                    r_item.get("col_header", ""),
                    r_item.get("rule", ""),
                    r_item.get("printed", ""),
                    r_item.get("computed", ""),
                    r_item.get("delta", ""),
                    r_item.get("participating_scan_pages", ""),
                    r_item.get("paddle_disagreements", ""),
                    r_item.get("what_to_verify", ""),
                    r_item.get("crop_relpath", ""),
                    r_item.get("source_page_url", ""),
                    r_item.get("reviewer_decision", ""),
                    r_item.get("reviewer_corrected_value", ""),
                    r_item.get("reviewer_notes", ""),
                ]
            )
            t_fill = tier_fills.get(str(r_item.get("priority_tier") or ""))
            if t_fill is not None:
                ws_rev.cell(row=ws_rev.max_row, column=1).fill = t_fill
        ws_rev.freeze_panes = "A2"
        if ws_rev.max_row >= 1:
            ws_rev.auto_filter.ref = ws_rev.dimensions
        _auto_fit_worksheet_columns(ws_rev, min_w=12, max_w=52)

    # 2. Errata_Ledger
    ws_err = wb.create_sheet(_unique_excel_sheet_name("Errata_Ledger", used_names))
    ws_err.append(ERRATA_FIELDNAMES)
    for ci in range(1, len(ERRATA_FIELDNAMES) + 1):
        c = ws_err.cell(row=1, column=ci)
        c.fill = hdr_fill
        c.font = hdr_font
        c.border = cell_border
    for er in errata_rows:
        ws_err.append([er.get(k, "") for k in ERRATA_FIELDNAMES])
        for ci in range(1, len(ERRATA_FIELDNAMES) + 1):
            ws_err.cell(row=ws_err.max_row, column=ci).fill = status_fills["confirmed_source_print_error"]
            ws_err.cell(row=ws_err.max_row, column=ci).border = cell_border
    ws_err.freeze_panes = "A2"
    _auto_fit_worksheet_columns(ws_err)

    # 3. Geography_Crosswalk
    ws_geo = wb.create_sheet(_unique_excel_sheet_name("Geography_Crosswalk", used_names))
    ws_geo.append(GEOGRAPHY_FIELDNAMES)
    for ci in range(1, len(GEOGRAPHY_FIELDNAMES) + 1):
        c = ws_geo.cell(row=1, column=ci)
        c.fill = hdr_fill
        c.font = hdr_font
        c.border = cell_border
    for gr in geo_rows:
        ws_geo.append([gr.get(k, "") for k in GEOGRAPHY_FIELDNAMES])
    ws_geo.freeze_panes = "A2"
    _auto_fit_worksheet_columns(ws_geo)

    # 4. Per-table styled sheets (capped at max_table_sheets)
    for idx, item in enumerate(table_export_items[:max_table_sheets], start=1):
        tid = item["table_id"]
        tbl = item["table"]
        manifest_entry = item["manifest_entry"]
        tidy_lookup = {
            (int(tr["row_index"]), int(tr["col_index"])): tr
            for tr in item["tidy_rows_full"]
        }

        short_base = f"T{idx:02d}_{tid.split('_')[-1]}"
        ws = wb.create_sheet(_unique_excel_sheet_name(short_base, used_names))
        columns = tbl.get("columns") or []
        rows = tbl.get("rows") or []

        ws.append([f"{tid}: {tbl.get('table_title') or ''}", "", "", "", manifest_entry.get("source_url", "")])
        ws["A1"].font = Font(name="Calibri", size=12, bold=True, color="1F3A5F")
        t_pr = manifest_entry.get("pass_rate")
        pr_str = "Unchecked" if t_pr is None else f"{float(t_pr) * 100:.2f}%"
        ws.append(
            [
                f"Printed pp. {tbl.get('printed_page_number') or '-'}",
                f"Scans: {tbl.get('source_scan_pages') or []}",
                f"Checks: {manifest_entry.get('checks_passed', 0)} pass / {manifest_entry.get('checks_failed', 0)} fail",
                f"Pass rate: {pr_str}",
            ]
        )
        for ci in range(1, 5):
            ws.cell(row=2, column=ci).fill = banner_fill
            ws.cell(row=2, column=ci).font = bold_font

        stub_cols = ["row_index", "row_type", "group_path", "row_label"]
        n_stub = len(stub_cols)
        max_depth = max((len(c.get("header_path") or []) for c in columns), default=1)
        max_depth = max(1, max_depth)
        has_col_nums = any(str(c.get("printed_col_num") or "").strip() for c in columns)

        hdr_start_row = 3
        for lvl in range(max_depth):
            r_num = hdr_start_row + lvl
            for s_idx, s_name in enumerate(stub_cols, start=1):
                cell = ws.cell(row=r_num, column=s_idx, value=s_name if lvl == max_depth - 1 else "")
                cell.fill = hdr_fill
                cell.font = hdr_font
                cell.border = cell_border
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            # Populate multi-level headers and merge identical adjacent header spans
            paths = []
            for c in columns:
                hp = list(c.get("header_path") or [])
                while len(hp) < max_depth:
                    hp.append("")
                paths.append(hp)

            ci = 0
            while ci < len(columns):
                prefix = tuple(paths[ci][: lvl + 1])
                cj = ci + 1
                while cj < len(columns) and tuple(paths[cj][: lvl + 1]) == prefix:
                    cj += 1
                val = paths[ci][lvl]
                excel_col_start = n_stub + ci + 1
                excel_col_end = n_stub + cj
                c_cell = ws.cell(row=r_num, column=excel_col_start, value=val)
                c_cell.fill = hdr_fill
                c_cell.font = hdr_font
                c_cell.border = cell_border
                c_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                for fill_c in range(excel_col_start, excel_col_end + 1):
                    sc = ws.cell(row=r_num, column=fill_c)
                    sc.fill = hdr_fill
                    sc.border = cell_border
                if excel_col_end > excel_col_start and val:
                    ws.merge_cells(
                        start_row=r_num,
                        start_column=excel_col_start,
                        end_row=r_num,
                        end_column=excel_col_end,
                    )
                ci = cj

        if has_col_nums:
            r_num = hdr_start_row + max_depth
            for s_idx in range(1, n_stub + 1):
                c = ws.cell(row=r_num, column=s_idx, value="")
                c.fill = subhdr_fill
                c.border = cell_border
            for c_idx, col in enumerate(columns):
                c = ws.cell(
                    row=r_num,
                    column=n_stub + c_idx + 1,
                    value=str(col.get("printed_col_num") or ""),
                )
                c.fill = subhdr_fill
                c.font = hdr_font
                c.border = cell_border
                c.alignment = Alignment(horizontal="center", vertical="center")
            data_start_row = r_num + 1
        else:
            data_start_row = hdr_start_row + max_depth

        ws.freeze_panes = f"E{data_start_row}"

        for list_idx, r in enumerate(rows):
            r_idx = int(r.get("row_index", list_idx))
            rtype = str(r.get("row_type") or "data")
            gp = " > ".join(str(x) for x in (r.get("group_path") or []))
            rlabel = str(r.get("row_label") or "")
            is_summary = rtype in ("subtotal", "total", "grand_total")
            r_font = section_font if rtype == "section_header" else (bold_font if is_summary else regular_font)

            excel_row = ws.max_row + 1
            for s_idx, sval in enumerate([r_idx, rtype, gp, rlabel], start=1):
                c = ws.cell(row=excel_row, column=s_idx, value=sval)
                c.font = r_font
                c.border = cell_border

            if rtype == "section_header":
                continue

            raw_cells = r.get("cells") or []
            for c_idx, col in enumerate(columns):
                col_idx_val = int(col.get("col_index", c_idx))
                raw_cell = str(raw_cells[c_idx]) if c_idx < len(raw_cells) else ""
                tr = tidy_lookup.get((r_idx, c_idx)) or tidy_lookup.get((r_idx, col_idx_val))
                is_int_col = is_integer_count_column(col)
                pc = parse_census_number(
                    raw_cell,
                    is_currency=is_currency_column(col),
                    is_area_aga=is_area_aga_column(col),
                    is_integer_count=is_int_col,
                )
                excel_col = n_stub + c_idx + 1
                cell = ws.cell(row=excel_row, column=excel_col)

                if (
                    pc.value is not None
                    and not pc.is_nil
                    and not pc.is_illegible
                    and not pc.footnote_marker
                    and not _is_straddled_cell(pc, raw_cell)
                    and not getattr(pc, "currency_unit", None)
                ):
                    if float(pc.value).is_integer() and (
                        is_int_col or ("·" not in raw_cell and "." not in raw_cell)
                    ):
                        cell.value = int(pc.value)
                        cell.number_format = "#,##0"
                    else:
                        cell.value = float(pc.value)
                        cell.number_format = "#,##0.00"
                    cell.alignment = Alignment(horizontal="right")
                else:
                    cell.value = raw_cell
                    cell.alignment = Alignment(horizontal="right" if raw_cell else "center")

                cell.font = r_font
                cell.border = cell_border
                if tr and tr["verification_status"] in status_fills:
                    cell.fill = status_fills[tr["verification_status"]]

        footnotes = tbl.get("footnotes") or []
        if footnotes:
            ws.append([])
            ws.append(["Footnotes:"])
            ws.cell(row=ws.max_row, column=1).font = bold_font
            for fn in footnotes:
                ws.append([str(fn)])

        ws.append([])
        ws.append(["QA Cell Legend:"])
        ws.cell(row=ws.max_row, column=1).font = bold_font
        legend_row = ws.max_row + 1
        for leg_idx, (st_name, st_fill) in enumerate(status_fills.items(), start=1):
            lc = ws.cell(row=legend_row, column=leg_idx, value=st_name)
            lc.fill = st_fill
            lc.font = regular_font
            lc.border = cell_border

        _auto_fit_worksheet_columns(ws)

    wb.save(out_path)
    return out_path


def _write_volume_duckdb(
    out_path: Path,
    vol_pq: Path,
    tables_manifest: list[dict[str, Any]],
    errata_rows: list[dict[str, Any]],
    geo_rows: list[dict[str, Any]],
    pages_jsonl: Path,
    paddle_bundle: dict[str, Any] | None = None,
) -> Path:
    if out_path.exists():
        out_path.unlink()
    con = duckdb.connect(str(out_path))
    try:
        con.execute("CREATE TABLE census_cells AS SELECT * FROM read_parquet(?)", [str(vol_pq)])

        manifest_records = [
            {
                "table_id": str(m.get("table_id") or ""),
                "table_title": str(m.get("table_title") or ""),
                "printed_pages": str(m.get("printed_pages") or ""),
                "scan_pages_json": json.dumps(m.get("scan_pages") or []),
                "source_url": str(m.get("source_url") or ""),
                "columns": int(m.get("columns", 0) or 0),
                "rows": int(m.get("rows", 0) or 0),
                "checks_passed": int(m.get("checks_passed", 0) or 0),
                "checks_failed": int(m.get("checks_failed", 0) or 0),
                "pass_rate": None if m.get("pass_rate") is None else float(m["pass_rate"]),
                "status": str(m.get("status") or ""),
                "illegible_count": int(m.get("illegible_count", 0) or 0),
                "tidy_row_count": int(m.get("tidy_row_count", 0) or 0),
            }
            for m in tables_manifest
        ]
        con.execute(
            """
            CREATE TABLE tables_manifest (
                table_id VARCHAR, table_title VARCHAR, printed_pages VARCHAR,
                scan_pages_json VARCHAR, source_url VARCHAR, columns BIGINT,
                rows BIGINT, checks_passed BIGINT, checks_failed BIGINT,
                pass_rate DOUBLE, status VARCHAR, illegible_count BIGINT,
                tidy_row_count BIGINT
            )
            """
        )
        if manifest_records:
            con.executemany(
                "INSERT INTO tables_manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["table_id"],
                        r["table_title"],
                        r["printed_pages"],
                        r["scan_pages_json"],
                        r["source_url"],
                        r["columns"],
                        r["rows"],
                        r["checks_passed"],
                        r["checks_failed"],
                        r["pass_rate"],
                        r["status"],
                        r["illegible_count"],
                        r["tidy_row_count"],
                    )
                    for r in manifest_records
                ],
            )

        con.execute(
            "CREATE TABLE errata_ledger ("
            + ", ".join(f"{col} VARCHAR" for col in ERRATA_FIELDNAMES)
            + ")"
        )
        if errata_rows:
            placeholders = ", ".join("?" for _ in ERRATA_FIELDNAMES)
            con.executemany(
                f"INSERT INTO errata_ledger VALUES ({placeholders})",
                [[str(er.get(c, "")) for c in ERRATA_FIELDNAMES] for er in errata_rows],
            )

        con.execute(
            "CREATE TABLE geography_entities ("
            + ", ".join(f"{col} VARCHAR" for col in GEOGRAPHY_FIELDNAMES)
            + ")"
        )
        if geo_rows:
            placeholders = ", ".join("?" for _ in GEOGRAPHY_FIELDNAMES)
            con.executemany(
                f"INSERT INTO geography_entities VALUES ({placeholders})",
                [[str(gr.get(c, "")) for c in GEOGRAPHY_FIELDNAMES] for gr in geo_rows],
            )

        con.execute(
            """
            CREATE TABLE pages (
                scan_page BIGINT, printed_page VARCHAR, page_class VARCHAR,
                is_facing_spread_half VARCHAR, table_title VARCHAR, prose_text VARCHAR,
                footnotes_json VARCHAR, verification_tier VARCHAR, status VARCHAR,
                checks_passed BIGINT, checks_failed BIGINT, pass_rate DOUBLE,
                illegible_count BIGINT, cost_usd DOUBLE, image_sha256 VARCHAR,
                source_page_url VARCHAR
            )
            """
        )
        page_rows = []
        if pages_jsonl.exists():
            for line in pages_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                p = json.loads(line)
                qa = p.get("qa") or {}
                ext = p.get("extraction") or {}
                img = p.get("image_provenance") or {}
                page_rows.append(
                    (
                        int(p.get("scan_page", 0)),
                        str(p.get("printed_page") or ""),
                        str(p.get("page_class") or ""),
                        str(p.get("is_facing_spread_half") or "none"),
                        str(p.get("table_title") or ""),
                        str(p.get("prose_text") or ""),
                        json.dumps(p.get("footnotes") or [], ensure_ascii=False),
                        str(qa.get("verification_tier") or ""),
                        str(qa.get("status") or ""),
                        int(qa.get("checks_passed", 0) or 0),
                        int(qa.get("checks_failed", 0) or 0),
                        None if qa.get("pass_rate") is None else float(qa["pass_rate"]),
                        int(qa.get("illegible_count", 0) or 0),
                        float(ext.get("cost_usd", 0.0) or 0.0),
                        str(img.get("image_sha256") or ""),
                        str(p.get("source_page_url") or ""),
                    )
                )
        if page_rows:
            con.executemany(
                "INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                page_rows,
            )

        paddle_jsonl = (paddle_bundle or {}).get("pages_jsonl")
        if paddle_jsonl is not None and paddle_jsonl.is_file():
            con.execute(
                """
                CREATE TABLE paddle_ocr (
                    scan_page BIGINT, printed_page VARCHAR, model VARCHAR,
                    image_size_json VARCHAR, latency_s DOUBLE,
                    table_blocks_count BIGINT, markdown_text VARCHAR,
                    blocks_json VARCHAR, image_sha256 VARCHAR,
                    source_page_url VARCHAR
                )
                """
            )
            paddle_rows = []
            for line in paddle_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                pd_rec = json.loads(line)
                paddle_rows.append(
                    (
                        int(pd_rec.get("scan_page", 0)),
                        str(pd_rec.get("printed_page") or ""),
                        str(pd_rec.get("model") or "PaddleOCR-VL-1.8"),
                        json.dumps(pd_rec.get("image_size")),
                        float(pd_rec.get("latency_s") or 0.0),
                        int(pd_rec.get("table_blocks_count") or 0),
                        str(pd_rec.get("markdown_text") or ""),
                        json.dumps(pd_rec.get("blocks") or [], ensure_ascii=False),
                        str(pd_rec.get("image_sha256") or ""),
                        str(pd_rec.get("source_page_url") or ""),
                    )
                )
            if paddle_rows:
                con.executemany(
                    "INSERT INTO paddle_ocr VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    paddle_rows,
                )
        ptables_pq = (paddle_bundle or {}).get("tables_parquet")
        if ptables_pq is not None and ptables_pq.is_file():
            con.execute(
                "CREATE TABLE paddle_tables AS SELECT * FROM read_parquet(?)",
                [str(ptables_pq)],
            )
        pcomp_pq = (paddle_bundle or {}).get("witness_comparison_parquet")
        if pcomp_pq is not None and pcomp_pq.is_file():
            con.execute(
                "CREATE TABLE paddle_witness_comparison AS SELECT * FROM read_parquet(?)",
                [str(pcomp_pq)],
            )
        hrows = (paddle_bundle or {}).get("healed_cells_rows")
        if hrows is not None and paddle_jsonl is not None and paddle_jsonl.is_file():
            con.execute(
                """
                CREATE TABLE paddle_healed_cells (
                    table_id VARCHAR, scan_page BIGINT, row_index BIGINT, col_index BIGINT,
                    row_label VARCHAR, old_raw VARCHAR, healed_raw VARCHAR,
                    row_match_score DOUBLE, horiz_checks_closed BIGINT,
                    vert_checks_closed BIGINT, witness VARCHAR, source_page_url VARCHAR
                )
                """
            )
            if hrows:
                con.executemany(
                    "INSERT INTO paddle_healed_cells VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            r["table_id"],
                            int(r["scan_page"]),
                            int(r["row_index"]),
                            int(r["col_index"]),
                            r["row_label"],
                            r["old_raw"],
                            r["healed_raw"],
                            float(r["row_match_score"]),
                            int(r["horiz_checks_closed"]),
                            int(r["vert_checks_closed"]),
                            r["witness"],
                            r["source_page_url"],
                        )
                        for r in hrows
                    ],
                )
    finally:
        con.close()
    return out_path


def _write_volume_sqlite(
    out_path: Path,
    tidy_rows: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    errata_rows: list[dict[str, Any]],
    geo_rows: list[dict[str, Any]],
    pages_jsonl: Path,
    paddle_bundle: dict[str, Any] | None = None,
) -> Path:
    """Create SQLite 3 database with 5 core tables + FTS5 ``pages_fts`` index."""
    if out_path.exists():
        out_path.unlink()
    con = sqlite3.connect(str(out_path))
    try:
        con.execute(
            """
            CREATE TABLE census_cells (
                table_id TEXT, scan_page INTEGER, printed_page TEXT, row_index INTEGER,
                row_type TEXT, group_path TEXT, row_label_diplomatic TEXT, row_label_tidy TEXT,
                col_index INTEGER, printed_col_num TEXT, header_path TEXT, raw_text TEXT,
                value_numeric REAL, currency_unit TEXT, is_nil INTEGER, is_illegible INTEGER,
                is_straddled INTEGER, is_unavailable INTEGER, is_not_applicable INTEGER,
                footnote_marker TEXT, verification_status TEXT,
                crop_provenance_ref TEXT, source_page_url TEXT
            )
            """
        )
        if tidy_rows:
            con.executemany(
                "INSERT INTO census_cells VALUES (" + ", ".join("?" for _ in TIDY_FIELDNAMES) + ")",
                [
                    (
                        r["table_id"],
                        r["scan_page"],
                        r["printed_page"],
                        r["row_index"],
                        r["row_type"],
                        r["group_path"],
                        r["row_label_diplomatic"],
                        r["row_label_tidy"],
                        r["col_index"],
                        r["printed_col_num"],
                        r["header_path"],
                        r["raw_text"],
                        r["value_numeric"],
                        r["currency_unit"],
                        int(bool(r["is_nil"])),
                        int(bool(r["is_illegible"])),
                        int(bool(r["is_straddled"])),
                        int(bool(r["is_unavailable"])),
                        int(bool(r["is_not_applicable"])),
                        r["footnote_marker"],
                        r["verification_status"],
                        r["crop_provenance_ref"],
                        r["source_page_url"],
                    )
                    for r in tidy_rows
                ],
            )
        con.execute("CREATE INDEX idx_cells_table ON census_cells(table_id)")
        con.execute("CREATE INDEX idx_cells_status ON census_cells(verification_status)")

        con.execute(
            """
            CREATE TABLE tables_manifest (
                table_id TEXT PRIMARY KEY, table_title TEXT, printed_pages TEXT,
                scan_pages_json TEXT, source_url TEXT, columns INTEGER,
                rows INTEGER, checks_passed INTEGER, checks_failed INTEGER,
                pass_rate REAL, status TEXT, illegible_count INTEGER,
                tidy_row_count INTEGER
            )
            """
        )
        if tables_manifest:
            con.executemany(
                "INSERT INTO tables_manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        str(m.get("table_id") or ""),
                        str(m.get("table_title") or ""),
                        str(m.get("printed_pages") or ""),
                        json.dumps(m.get("scan_pages") or []),
                        str(m.get("source_url") or ""),
                        int(m.get("columns", 0) or 0),
                        int(m.get("rows", 0) or 0),
                        int(m.get("checks_passed", 0) or 0),
                        int(m.get("checks_failed", 0) or 0),
                        None if m.get("pass_rate") is None else float(m["pass_rate"]),
                        str(m.get("status") or ""),
                        int(m.get("illegible_count", 0) or 0),
                        int(m.get("tidy_row_count", 0) or 0),
                    )
                    for m in tables_manifest
                ],
            )

        con.execute(
            "CREATE TABLE errata_ledger ("
            + ", ".join(f"{col} TEXT" for col in ERRATA_FIELDNAMES)
            + ")"
        )
        if errata_rows:
            con.executemany(
                "INSERT INTO errata_ledger VALUES (" + ", ".join("?" for _ in ERRATA_FIELDNAMES) + ")",
                [[str(er.get(c, "")) for c in ERRATA_FIELDNAMES] for er in errata_rows],
            )

        con.execute(
            "CREATE TABLE geography_entities ("
            + ", ".join(f"{col} TEXT" for col in GEOGRAPHY_FIELDNAMES)
            + ")"
        )
        if geo_rows:
            con.executemany(
                "INSERT INTO geography_entities VALUES (" + ", ".join("?" for _ in GEOGRAPHY_FIELDNAMES) + ")",
                [[str(gr.get(c, "")) for c in GEOGRAPHY_FIELDNAMES] for gr in geo_rows],
            )

        con.execute(
            """
            CREATE TABLE pages (
                scan_page INTEGER PRIMARY KEY, printed_page TEXT, page_class TEXT,
                is_facing_spread_half TEXT, table_title TEXT, prose_text TEXT,
                footnotes TEXT, verification_tier TEXT, status TEXT,
                checks_passed INTEGER, checks_failed INTEGER, pass_rate REAL,
                illegible_count INTEGER, cost_usd REAL, image_sha256 TEXT,
                source_page_url TEXT
            )
            """
        )
        con.execute(
            """
            CREATE VIRTUAL TABLE pages_fts USING fts5(
                scan_page UNINDEXED,
                printed_page,
                page_class UNINDEXED,
                table_title,
                prose_text,
                footnotes,
                source_page_url UNINDEXED
            )
            """
        )
        if pages_jsonl.exists():
            for line in pages_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                p = json.loads(line)
                qa = p.get("qa") or {}
                ext = p.get("extraction") or {}
                img = p.get("image_provenance") or {}
                fn_joined = "\n".join(str(x) for x in (p.get("footnotes") or []))
                sp = int(p.get("scan_page", 0))
                pp = str(p.get("printed_page") or "")
                pc = str(p.get("page_class") or "")
                tt = str(p.get("table_title") or "")
                pt = str(p.get("prose_text") or "")
                surl = str(p.get("source_page_url") or "")
                con.execute(
                    "INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sp,
                        pp,
                        pc,
                        str(p.get("is_facing_spread_half") or "none"),
                        tt,
                        pt,
                        fn_joined,
                        str(qa.get("verification_tier") or ""),
                        str(qa.get("status") or ""),
                        int(qa.get("checks_passed", 0) or 0),
                        int(qa.get("checks_failed", 0) or 0),
                        None if qa.get("pass_rate") is None else float(qa["pass_rate"]),
                        int(qa.get("illegible_count", 0) or 0),
                        float(ext.get("cost_usd", 0.0) or 0.0),
                        str(img.get("image_sha256") or ""),
                        surl,
                    ),
                )
                con.execute(
                    "INSERT INTO pages_fts(scan_page, printed_page, page_class, table_title, prose_text, footnotes, source_page_url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (sp, pp, pc, tt, pt, fn_joined, surl),
                )
        paddle_jsonl = (paddle_bundle or {}).get("pages_jsonl")
        if paddle_jsonl is not None and paddle_jsonl.is_file():
            con.execute(
                """
                CREATE TABLE paddle_ocr (
                    scan_page INTEGER PRIMARY KEY, printed_page TEXT, model TEXT,
                    image_size_json TEXT, latency_s REAL,
                    table_blocks_count INTEGER, markdown_text TEXT,
                    blocks_json TEXT, image_sha256 TEXT,
                    source_page_url TEXT
                )
                """
            )
            paddle_rows_sq = []
            for line in paddle_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                pd_rec = json.loads(line)
                paddle_rows_sq.append(
                    (
                        int(pd_rec.get("scan_page", 0)),
                        str(pd_rec.get("printed_page") or ""),
                        str(pd_rec.get("model") or "PaddleOCR-VL-1.8"),
                        json.dumps(pd_rec.get("image_size")),
                        float(pd_rec.get("latency_s") or 0.0),
                        int(pd_rec.get("table_blocks_count") or 0),
                        str(pd_rec.get("markdown_text") or ""),
                        json.dumps(pd_rec.get("blocks") or [], ensure_ascii=False),
                        str(pd_rec.get("image_sha256") or ""),
                        str(pd_rec.get("source_page_url") or ""),
                    )
                )
            if paddle_rows_sq:
                con.executemany(
                    "INSERT INTO paddle_ocr VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    paddle_rows_sq,
                )
            con.execute(
                """
                CREATE TABLE paddle_tables (
                    ia_id TEXT, scan_page INTEGER, printed_page TEXT,
                    table_block_index INTEGER, bbox_json TEXT,
                    row_index INTEGER, col_index INTEGER,
                    row_label TEXT, column_header TEXT,
                    value_raw TEXT, value_numeric REAL,
                    is_nil INTEGER, source_page_url TEXT
                )
                """
            )
            ptables_pq = (paddle_bundle or {}).get("tables_parquet")
            if ptables_pq is not None and Path(ptables_pq).is_file():
                for batch in pq.ParquetFile(ptables_pq).iter_batches(batch_size=10_000):
                    cd = batch.to_pydict()
                    pt_chunk = [
                        (
                            ia_v,
                            int(sp_v),
                            pp_v,
                            int(bi_v),
                            bb_v,
                            int(ri_v),
                            int(ci_v),
                            rl_v,
                            ch_v,
                            vr_v,
                            vn_v,
                            int(bool(nil_v)),
                            su_v,
                        )
                        for ia_v, sp_v, pp_v, bi_v, bb_v, ri_v, ci_v, rl_v, ch_v, vr_v, vn_v, nil_v, su_v in zip(
                            cd["ia_id"],
                            cd["scan_page"],
                            cd["printed_page"],
                            cd["table_block_index"],
                            cd["bbox_json"],
                            cd["row_index"],
                            cd["col_index"],
                            cd["row_label"],
                            cd["column_header"],
                            cd["value_raw"],
                            cd["value_numeric"],
                            cd["is_nil"],
                            cd["source_page_url"],
                            strict=True,
                        )
                    ]
                    if pt_chunk:
                        con.executemany(
                            "INSERT INTO paddle_tables VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            pt_chunk,
                        )
            elif (paddle_bundle or {}).get("table_cell_rows"):
                pt_rows = [
                    (
                        r["ia_id"],
                        int(r["scan_page"]),
                        r["printed_page"],
                        int(r["table_block_index"]),
                        r["bbox_json"],
                        int(r["row_index"]),
                        int(r["col_index"]),
                        r["row_label"],
                        r["column_header"],
                        r["value_raw"],
                        r["value_numeric"],
                        int(bool(r["is_nil"])),
                        r["source_page_url"],
                    )
                    for r in ((paddle_bundle or {}).get("table_cell_rows") or [])
                ]
                if pt_rows:
                    con.executemany(
                        "INSERT INTO paddle_tables VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        pt_rows,
                    )
            con.execute(
                """
                CREATE TABLE paddle_witness_comparison (
                    table_id TEXT, scan_page INTEGER, printed_page TEXT,
                    row_index INTEGER, col_index INTEGER,
                    row_label TEXT, column_header TEXT,
                    primary_raw TEXT, primary_numeric REAL,
                    paddle_raw TEXT, paddle_numeric REAL,
                    paddle_matched_row_label TEXT, row_match_score REAL,
                    comparison_status TEXT, primary_verification_status TEXT,
                    source_page_url TEXT
                )
                """
            )
            pcomp_pq = (paddle_bundle or {}).get("witness_comparison_parquet")
            if pcomp_pq is not None and Path(pcomp_pq).is_file():
                for batch in pq.ParquetFile(pcomp_pq).iter_batches(batch_size=10_000):
                    cd = batch.to_pydict()
                    pc_chunk = [
                        (
                            tid_v,
                            int(sp_v),
                            pp_v,
                            int(ri_v),
                            int(ci_v),
                            rl_v,
                            ch_v,
                            pr_v,
                            pn_v,
                            wr_v,
                            wn_v,
                            wl_v,
                            float(sc_v),
                            cs_v,
                            pv_v,
                            su_v,
                        )
                        for tid_v, sp_v, pp_v, ri_v, ci_v, rl_v, ch_v, pr_v, pn_v, wr_v, wn_v, wl_v, sc_v, cs_v, pv_v, su_v in zip(
                            cd["table_id"],
                            cd["scan_page"],
                            cd["printed_page"],
                            cd["row_index"],
                            cd["col_index"],
                            cd["row_label"],
                            cd["column_header"],
                            cd["primary_raw"],
                            cd["primary_numeric"],
                            cd["paddle_raw"],
                            cd["paddle_numeric"],
                            cd["paddle_matched_row_label"],
                            cd["row_match_score"],
                            cd["comparison_status"],
                            cd["primary_verification_status"],
                            cd["source_page_url"],
                            strict=True,
                        )
                    ]
                    if pc_chunk:
                        con.executemany(
                            "INSERT INTO paddle_witness_comparison VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            pc_chunk,
                        )
            elif (paddle_bundle or {}).get("comparison_rows"):
                pc_rows = [
                    (
                        r["table_id"],
                        int(r["scan_page"]),
                        r["printed_page"],
                        int(r["row_index"]),
                        int(r["col_index"]),
                        r["row_label"],
                        r["column_header"],
                        r["primary_raw"],
                        r["primary_numeric"],
                        r["paddle_raw"],
                        r["paddle_numeric"],
                        r["paddle_matched_row_label"],
                        float(r["row_match_score"]),
                        r["comparison_status"],
                        r["primary_verification_status"],
                        r["source_page_url"],
                    )
                    for r in ((paddle_bundle or {}).get("comparison_rows") or [])
                ]
                if pc_rows:
                    con.executemany(
                        "INSERT INTO paddle_witness_comparison VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        pc_rows,
                    )
            con.execute(
                "CREATE TABLE paddle_healed_cells ("
                + ", ".join(
                    f"{col} INTEGER" if col in ("scan_page", "row_index", "col_index", "horiz_checks_closed", "vert_checks_closed")
                    else (f"{col} REAL" if col == "row_match_score" else f"{col} TEXT")
                    for col in HEALED_CELLS_FIELDNAMES
                )
                + ")"
            )
            hrows_sq = [
                (
                    r["table_id"],
                    int(r["scan_page"]),
                    int(r["row_index"]),
                    int(r["col_index"]),
                    r["row_label"],
                    r["old_raw"],
                    r["healed_raw"],
                    float(r["row_match_score"]),
                    int(r["horiz_checks_closed"]),
                    int(r["vert_checks_closed"]),
                    r["witness"],
                    r["source_page_url"],
                )
                for r in ((paddle_bundle or {}).get("healed_cells_rows") or [])
            ]
            if hrows_sq:
                con.executemany(
                    "INSERT INTO paddle_healed_cells VALUES (" + ", ".join("?" for _ in HEALED_CELLS_FIELDNAMES) + ")",
                    hrows_sq,
                )
        con.commit()
    finally:
        con.close()
    return out_path


def _load_paddle_table_y_bounds(paddle_dir: Path | None) -> dict[int, tuple[float, float]]:
    """Extract normalized `(y_top_frac, y_bot_frac)` table bounds per scan page from Paddle sidecars."""
    bounds: dict[int, tuple[float, float]] = {}
    if paddle_dir is None or not paddle_dir.is_dir():
        return bounds
    for p in paddle_dir.glob("n*.json"):
        m = re.match(r"^n(\d+)(?:\.paddle)?\.json$", p.name)
        if not m:
            continue
        sp = int(m.group(1))
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tbs = d.get("table_blocks") or []
        im_sz = d.get("image_size") or []
        ph = int(im_sz[1]) if len(im_sz) >= 2 and int(im_sz[1] or 0) > 0 else 0
        if not tbs or ph <= 0:
            continue
        ys_top: list[float] = []
        ys_bot: list[float] = []
        for tb in tbs:
            bb = tb.get("block_bbox") or []
            if len(bb) >= 4:
                ys_top.append(float(bb[1]) / ph)
                ys_bot.append(float(bb[3]) / ph)
        if ys_top and ys_bot:
            yt = max(0.02, min(ys_top))
            yb = min(0.99, max(ys_bot))
            if yb - yt >= 0.12:
                bounds[sp] = (yt, yb)
    return bounds


def _ensure_crop_thumbnail(
    out_dir: Path,
    scans_dir: Path | None,
    scan_page: int | None,
    row_index: int | None,
    total_rows: int,
    col_index: int | None = None,
    n_cols: int = 0,
    existing_relpath: str = "",
    kind: str = "row",
    crop_cache: dict[tuple[int, str], tuple[str, str]] | None = None,
    table_y_bounds: tuple[float, float] | None = None,
) -> tuple[str, str]:
    """Ensure a zoomed crop thumbnail exists under ``out_dir/crops/`` and return (relpath, sha256)."""
    crops_dir = out_dir / "crops"
    if existing_relpath:
        cand = Path(existing_relpath)
        if not cand.is_absolute():
            in_out = out_dir / cand
            if in_out.is_file():
                return cand.as_posix(), sha256_file(in_out)
        if cand.is_file():
            crops_dir.mkdir(parents=True, exist_ok=True)
            dest = crops_dir / cand.name
            if not dest.exists():
                shutil.copy2(cand, dest)
            return f"crops/{dest.name}", sha256_file(dest)

    if scan_page is None or scans_dir is None:
        return "", ""
    scan_img = scans_dir / f"n{int(scan_page):04d}.jpg"
    if not scan_img.is_file():
        return "", ""

    bucket = f"{kind}_r{row_index}" if row_index is not None else f"{kind}_g{col_index or 0}"
    if kind == "gutter" and n_cols >= 8 and col_index is not None:
        side = "left" if col_index <= 1 else ("right" if col_index >= n_cols - 2 else "center")
        bucket = f"gutter_{side}_r{row_index if row_index is not None else 'all'}"
    elif kind == "gutter":
        bucket = f"gutter_full_r{row_index if row_index is not None else 'all'}"

    cache_key = (int(scan_page), bucket)
    if crop_cache is not None and cache_key in crop_cache:
        return crop_cache[cache_key]

    crops_dir.mkdir(parents=True, exist_ok=True)
    dest_name = f"n{int(scan_page):04d}_{bucket}.jpg"
    dest_path = crops_dir / dest_name

    if not dest_path.exists():
        with Image.open(scan_img) as im:
            img = ImageOps.exif_transpose(im).convert("RGB")
            w, h = img.size
            if kind == "gutter" and row_index is None:
                if col_index is not None and n_cols > 0 and col_index >= n_cols // 2:
                    crop_im = img.crop((int(w * 0.62), 0, w, h))
                else:
                    crop_im = img.crop((0, 0, int(w * 0.38), h))
            else:
                r_pos = max(0, row_index or 0)
                denom = max(1, total_rows)
                band_half = max(140, int(h * 0.09))
                x1, x2 = 0, w
                if kind == "gutter" and n_cols >= 8 and col_index is not None:
                    if col_index <= 1:
                        x2 = int(w * 0.52)
                    elif col_index >= n_cols - 2:
                        x1 = int(w * 0.48)

                if table_y_bounds is not None:
                    import numpy as np

                    yt_frac, yb_frac = table_y_bounds
                    yt_px = int(h * yt_frac)
                    yb_px = int(h * yb_frac)
                    # Trim trailing low-contrast bleed-through / empty bottom margin from yb_px
                    gray_arr = np.asarray(img.convert("L"))
                    x_lo, x_hi = int(w * 0.08), max(int(w * 0.08) + 1, int(w * 0.92))
                    dark_mask: Any = None
                    if yb_px > yt_px + 80:
                        bg_val = float(np.percentile(gray_arr[yt_px:yb_px, x_lo:x_hi], 75))
                        ink_thr = max(40.0, bg_val - 50.0)
                        dark_mask = gray_arr[:, x_lo:x_hi] < ink_thr
                        min_px = max(8, int(w * 0.006))
                        min_span = int(w * 0.15)
                        last_real_y = -1
                        for yy in range(yb_px - 1, max(yt_px + 40, int(h * 0.22)) - 1, -1):
                            xs = np.where(dark_mask[yy])[0]
                            if xs.size >= min_px and (int(xs[-1]) - int(xs[0])) > min_span:
                                last_real_y = yy
                                break
                        if last_real_y > yt_px + 60:
                            yb_px = min(yb_px, last_real_y + int(h * 0.015))
                    # Clamp header height tightly so top-of-page data rows do not glue onto mid-page crops
                    hdr_box_h = max(int(h * 0.05), min(int(h * 0.085), int((yb_px - yt_px) * 0.09)))
                    if dark_mask is not None:
                        rule_lo = min(h - 1, yt_px + int(h * 0.03))
                        rule_hi = min(h, yt_px + int(h * 0.095))
                        max_rule_thick = max(6, int(h * 0.004))
                        row_fracs = dark_mask[rule_lo:rule_hi].mean(axis=1)
                        rule_ys = np.where(row_fracs >= 0.65)[0]
                        if rule_ys.size > 0:
                            # Group contiguous rule scanlines and pick lowest thin horizontal rule
                            runs: list[tuple[int, int]] = []
                            r_start = int(rule_ys[0])
                            r_prev = r_start
                            for ry in rule_ys[1:]:
                                ry_i = int(ry)
                                if ry_i <= r_prev + 2:
                                    r_prev = ry_i
                                else:
                                    runs.append((r_start, r_prev))
                                    r_start = r_prev = ry_i
                            runs.append((r_start, r_prev))
                            thin_runs = [
                                (rs, re_)
                                for rs, re_ in runs
                                if (re_ - rs + 1) <= max_rule_thick
                            ]
                            if thin_runs:
                                hdr_box_h = max(
                                    int(h * 0.035),
                                    (rule_lo + thin_runs[-1][1] + 3) - yt_px,
                                )
                    hdr_top = max(0, yt_px - int(h * 0.035))
                    data_top = min(max(hdr_top + 60, yb_px - 40), yt_px + hdr_box_h)
                    center_y = int(data_top + max(40, yb_px - data_top) * ((r_pos + 0.5) / denom))
                    y1 = max(max(0, data_top - int(h * 0.02)), center_y - band_half)
                    y2 = min(h, center_y + band_half)
                    hdr_strip = img.crop((x1, hdr_top, x2, data_top))
                else:
                    hdr_h = int(h * 0.16)
                    center_y = int(h * (0.18 + 0.76 * ((r_pos + 0.5) / denom)))
                    y1 = max(hdr_h, center_y - band_half)
                    y2 = min(h, center_y + band_half)
                    hdr_strip = img.crop((x1, 0, x2, hdr_h))

                row_strip = img.crop((x1, y1, x2, max(y1 + 60, y2)))
                crop_im = Image.new("RGB", (x2 - x1, hdr_strip.height + row_strip.height + 4), (217, 119, 6))
                crop_im.paste(hdr_strip, (0, 0))
                crop_im.paste(row_strip, (0, hdr_strip.height + 4))

            if crop_im.width > 1400:
                new_h = max(1, round(crop_im.height * (1400 / crop_im.width)))
                crop_im = crop_im.resize((1400, new_h), Image.Resampling.LANCZOS)
            elif crop_im.width < 800:
                new_h = max(1, round(crop_im.height * (1000 / max(1, crop_im.width))))
                crop_im = crop_im.resize((1000, new_h), Image.Resampling.LANCZOS)
            crop_im.save(dest_path, format="JPEG", quality=88)

    rel = f"crops/{dest_name}"
    digest = sha256_file(dest_path)
    if crop_cache is not None:
        crop_cache[cache_key] = (rel, digest)
    return rel, digest


def _build_verification_instruction(item: dict[str, Any], *, is_illegible: bool = False) -> str:
    """Generate concrete, human-actionable scan verification guidance for a flagged cell/check."""
    if is_illegible:
        return (
            "Cell marked [illegible] due to ink blot, fade, or tight spine gutter. "
            "Open zoomed crop and full scan; transcribe digit only if unambiguously readable, else retain [illegible]."
        )
    rule = str(item.get("rule") or "")
    diff = item.get("diff")
    diff_txt = f" (computed - printed = {diff})" if diff is not None else ""
    if rule == "horizontal_m_plus_f":
        return (
            f"Row Males + Females != Total{diff_txt}. "
            "Check printed Male, Female, and Total digits in this row; if printed figures themselves disagree, confirm as source print error."
        )
    if rule == "vertical_tru_total":
        return (
            f"Rural + Urban != Total{diff_txt}. "
            "Verify the stacked Total, Rural, and Urban rows for this geographic unit on the scan."
        )
    if rule.startswith("horizontal_pct"):
        return (
            f"Percentage distribution sums away from 100%{diff_txt}. "
            "Inspect decimal/mid-dot digits across the percentage columns in this row."
        )
    if rule.startswith("horizontal_"):
        return (
            f"Horizontal category breakdown mismatch{diff_txt}. "
            "Verify constituent category columns against the printed total column across the spread if split across verso/recto."
        )
    if rule.startswith("vertical_"):
        return (
            f"Vertical column sum mismatch{diff_txt}. "
            "Inspect the summary/subtotal cell first, then check constituent rows in this column for a 1-digit slip or missing/merged row."
        )
    return f"Arithmetic discrepancy on {rule}{diff_txt}; compare extracted cells against original scan."


VERIFICATION_QUEUE_FIELDNAMES: list[str] = [
    # Legacy 13 columns (preserved verbatim for 100% backward compatibility)
    "item_type",
    "table_id",
    "scan_page",
    "row_index",
    "col_indices",
    "row_label",
    "rule",
    "printed",
    "computed",
    "diff",
    "verification_instruction",
    "crop_relpath",
    "source_page_url",
    # Enriched reviewer-workflow columns
    "priority_tier",
    "printed_page",
    "group_path",
    "col_header",
    "delta",
    "participating_scan_pages",
    "paddle_disagreements",
    "what_to_verify",
    "reviewer_decision",
    "reviewer_corrected_value",
    "reviewer_notes",
]

_PRIORITY_RANK: dict[str, int] = {
    "P1_ILLEGIBLE": 1,
    "P2_WITNESS_SPLIT_MATH_FAIL": 2,
    "P3_PRINTED_ERRATUM_CANDIDATE": 3,
}


def _fmt_review_num(val: Any) -> str:
    if val is None or val == "":
        return ""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(f - round(f)) < 1e-6:
        return f"{round(f):,}"
    return f"{f:,.4f}".rstrip("0").rstrip(".")


def _fmt_signed_delta(val: float | None) -> str:
    if val is None:
        return ""
    if abs(val - round(val)) < 1e-6:
        iv = round(val)
        return f"+{iv:,}" if iv > 0 else f"{iv:,}"
    s = f"{val:,.4f}".rstrip("0").rstrip(".")
    return f"+{s}" if val > 0 else s


def _memoized_cell_provenance(
    prov_memo: dict[tuple[int, int, bool], tuple[int | None, int | None]],
    rows_by_idx: dict[int, dict[str, Any]],
    tbl_cols: list[dict[str, Any]],
    scan_pages: list[int],
    ri_k: int,
    ci_k: int,
    fb_row: bool,
) -> tuple[int | None, int | None]:
    mkey = (ri_k, ci_k, fb_row)
    if mkey not in prov_memo:
        ro_k = rows_by_idx.get(ri_k)
        if ro_k is None or not (0 <= ci_k < len(tbl_cols)):
            prov_memo[mkey] = (None, None)
        else:
            co_k = tbl_cols[ci_k]
            co_idx = co_k if co_k.get("col_index") == ci_k else {**co_k, "col_index": ci_k}
            prov_memo[mkey] = resolve_cell_provenance(
                ro_k,
                co_idx,
                scan_pages,
                fallback_to_row_scan=fb_row,
            )
    return prov_memo[mkey]


def _col_short_label(col: dict[str, Any] | None, c_idx: int) -> str:
    if not col:
        return f"Col {c_idx}"
    hdr = " > ".join(str(x).strip() for x in (col.get("header_path") or []) if str(x).strip())
    pnum = str(col.get("printed_col_num") or "").strip()
    base = f"Col {c_idx} '{hdr}'" if hdr else f"Col {c_idx}"
    return f"{base} (#{pnum})" if pnum else base


def _build_human_formula_and_target_header(
    rule: str,
    row_index: int | None,
    row_label: str,
    col_indices: list[int],
    participating_rows: list[int],
    tbl_cols: list[dict[str, Any]],
    rows_by_idx: dict[int, dict[str, Any]],
) -> tuple[str, str]:
    """Return `(human_readable_formula, target_col_header)` accurately across horizontal & vertical rules."""

    def _c(ci: int) -> dict[str, Any] | None:
        return tbl_cols[ci] if 0 <= ci < len(tbl_cols) else None

    def _chdr(ci: int) -> str:
        col = _c(ci)
        if not col:
            return f"Col {ci}"
        hp = " > ".join(str(x).strip() for x in (col.get("header_path") or []) if str(x).strip())
        pnum = str(col.get("printed_col_num") or "").strip()
        return f"{hp} (#{pnum})" if (hp and pnum) else (hp or f"Col {ci}")

    def _rlbl(ri: int) -> str:
        ro = rows_by_idx.get(ri) or {}
        lbl = str(ro.get("row_label") or "").strip()
        return f"r{ri} '{lbl}'" if lbl else f"r{ri}"

    if rule == "horizontal_m_plus_f" and len(col_indices) >= 3:
        m_i, f_i, t_i = col_indices[0], col_indices[1], col_indices[2]
        formula = f"{_col_short_label(_c(t_i), t_i)} == {_col_short_label(_c(m_i), m_i)} + {_col_short_label(_c(f_i), f_i)}"
        return formula, _chdr(t_i)

    if rule in ("horizontal_split_total", "horizontal_cross_religion_sum") and len(col_indices) >= 2:
        tot_i = col_indices[0]
        parts = col_indices[1:]
        if len(parts) <= 4:
            rhs = " + ".join(_col_short_label(_c(p), p) for p in parts)
        else:
            rhs = (
                f"{_col_short_label(_c(parts[0]), parts[0])} + ... + "
                f"{_col_short_label(_c(parts[-1]), parts[-1])} ({len(parts)} addend cols)"
            )
        return f"{_col_short_label(_c(tot_i), tot_i)} == {rhs}", _chdr(tot_i)

    if rule == "horizontal_pct_100" and col_indices:
        if len(col_indices) <= 4:
            lhs_sum = " + ".join(_col_short_label(_c(c), c) for c in col_indices)
        else:
            lhs_sum = (
                f"sum({_col_short_label(_c(col_indices[0]), col_indices[0])} .. "
                f"{_col_short_label(_c(col_indices[-1]), col_indices[-1])}, {len(col_indices)} cols)"
            )
        return f"100.00% == {lhs_sum}", _chdr(col_indices[0])

    target_hdr = (
        " + ".join(_chdr(c) for c in col_indices[:2])
        if col_indices
        else ""
    )
    col_desc = (
        _col_short_label(_c(col_indices[0]), col_indices[0])
        if len(col_indices) == 1
        else ", ".join(_col_short_label(_c(c), c) for c in col_indices[:3])
    )
    addends = [ri for ri in participating_rows if ri != row_index]
    sum_desc = _rlbl(row_index) if row_index is not None else (row_label or "Summary row")
    if addends:
        if len(addends) <= 3:
            rhs_rows = " + ".join(_rlbl(ri) for ri in addends)
        else:
            rhs_rows = f"sum({_rlbl(addends[0])} .. {_rlbl(addends[-1])}, {len(addends)} rows)"
        return f"{sum_desc} == {rhs_rows} [{col_desc}]", target_hdr

    return f"{rule} on {sum_desc} [{col_desc}]", target_hdr


def _enrich_and_classify_review_items(
    out_dir: Path,
    scans_dir: Path | None,
    unresolved_failures: list[dict[str, Any]],
    illegible_items: list[dict[str, Any]],
    paddle_bundle: dict[str, Any] | None,
    page_row_count_by_scan: dict[int, int],
    paddle_y_bounds: dict[int, tuple[float, float]],
    crop_cache: dict[tuple[int, str], tuple[str, str]],
) -> list[dict[str, Any]]:
    """Classify all unresolved failures & `[illegible]` cells into P1 / P2 / P3 tiers with witness splits & multi-spread provenance."""
    witness_disagreements: dict[tuple[str, int, int], dict[str, Any]] = (
        (paddle_bundle or {}).get("witness_disagreements") or {}
    )
    witness_agreed: set[tuple[str, int, int]] = (
        (paddle_bundle or {}).get("witness_agreed_coords") or set()
    )

    items: list[dict[str, Any]] = []

    # 1. Tier 1: P1_ILLEGIBLE
    for il in illegible_items:
        tid = str(il.get("table_id") or "")
        sp = int(il.get("scan_page", 0) or 0)
        r_idx = int(il.get("row_index", 0) or 0)
        c_idx = int(il.get("col_index", 0) or 0)
        col_hdr = str(il.get("col_header") or f"Col {c_idx}")
        raw_val = str(il.get("raw") or "[illegible]")
        w_dis = witness_disagreements.get((tid, r_idx, c_idx))
        paddle_note = ""
        if w_dis and str(w_dis.get("paddle_raw") or "").strip():
            pad_r = str(w_dis["paddle_raw"]).strip()
            paddle_note = (
                f"Col {c_idx} '{col_hdr}' [scan p. {sp}]: VLM='{raw_val}' vs Paddle='{pad_r}'"
            )
        base_instr = _build_verification_instruction(il, is_illegible=True)
        what_txt = (
            f"Physical scan damage / [illegible] in Col {c_idx} ({col_hdr}) on scan p. {sp}: raw='{raw_val}'."
            + (
                f" Independent PaddleOCR read '{w_dis['paddle_raw']}' — verify zoomed crop & scan; transcribe only if visually unambiguous, else record confirmed_illegible."
                if paddle_note and w_dis
                else " Open zoomed crop and original scan; transcribe digit only if visually unambiguous, else record confirmed_illegible."
            )
        )
        il["verification_instruction"] = base_instr
        items.append(
            {
                "item_type": "illegible_cell",
                "table_id": tid,
                "table_title": str(il.get("table_title") or ""),
                "scan_page": sp,
                "printed_page": str(il.get("printed_page") or ""),
                "group_path": str(il.get("group_path") or ""),
                "row_index": r_idx,
                "row_label": str(il.get("row_label") or ""),
                "row_label_tidy": str(il.get("row_label_tidy") or ""),
                "col_indices": json.dumps([c_idx]),
                "col_indices_list": [c_idx],
                "col_header": col_hdr,
                "rule": "physical_illegible",
                "formula": f"Cell r{r_idx}×c{c_idx} ({col_hdr})",
                "printed": raw_val,
                "computed": "",
                "diff": "",
                "delta": "",
                "delta_display": "",
                "verification_instruction": base_instr,
                "what_to_verify": what_txt,
                "priority_tier": "P1_ILLEGIBLE",
                "participating_scan_pages": str(sp),
                "participating_scan_pages_list": [sp],
                "suspect_coords_summary": f"r{r_idx}×c{c_idx} '{col_hdr}' [scan p. {sp}]='{raw_val}'",
                "paddle_disagreements": paddle_note,
                "crop_relpath": str(il.get("crop_relpath") or ""),
                "extra_crop_relpaths": [],
                "source_page_url": str(il.get("source_page_url") or ""),
                "reviewer_decision": "",
                "reviewer_corrected_value": "",
                "reviewer_notes": "",
            }
        )

    # 2. Tiers 2 & 3: Failed mathematical reconciliations
    for f_item in unresolved_failures:
        tid = str(f_item.get("table_id") or "")
        sp = int(f_item.get("scan_page", 0) or 0)
        r_idx_raw = f_item.get("row_index")
        r_idx_int = None if r_idx_raw in (None, "") else int(r_idx_raw)
        c_list = [int(c) for c in (f_item.get("col_indices") or [])]
        rule = str(f_item.get("rule") or "")
        printed_v = f_item.get("printed")
        computed_v = f_item.get("computed")
        diff_v = f_item.get("diff")
        delta_num: float | None = None
        if printed_v not in (None, "") and computed_v not in (None, ""):
            delta_num = round(float(printed_v) - float(computed_v), 6)
            if abs(delta_num - round(delta_num)) < 1e-6:
                delta_val: int | float | str = round(delta_num)
            else:
                delta_val = round(delta_num, 4)
        else:
            delta_val = ""
        delta_disp = _fmt_signed_delta(delta_num)

        part_coords: list[dict[str, Any]] = list(f_item.get("participating_coords") or [])
        part_sps = sorted(
            {int(pc["scan_page"]) for pc in part_coords if pc.get("scan_page") is not None}
            or {sp}
        )

        # Match participating coordinates against independent PaddleOCR witness splits
        matched_splits: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
        agreed_count = 0
        for pc in part_coords:
            ckey = (tid, int(pc["row_index"]), int(pc["col_index"]))
            if ckey in witness_disagreements:
                w = witness_disagreements[ckey]
                # Rank splits whose numeric difference matches |delta| closest first!
                p_num = w.get("primary_numeric")
                w_num = w.get("paddle_numeric")
                if delta_num is not None and p_num is not None and w_num is not None:
                    w_diff = abs(float(w_num) - float(p_num))
                    closeness = abs(w_diff - abs(delta_num))
                else:
                    closeness = 1e12
                matched_splits.append((closeness, pc, w))
            elif ckey in witness_agreed:
                agreed_count += 1

        matched_splits.sort(
            key=lambda item: (item[0], int(item[1]["scan_page"]), int(item[1]["row_index"]), int(item[1]["col_index"]))
        )

        extra_crops: list[str] = []
        seen_extra_sps: set[int] = {sp}
        split_descriptions: list[str] = []
        for _closeness, pc, w in matched_splits:
            c_i = int(pc["col_index"])
            r_i = int(pc["row_index"])
            c_sp = int(w.get("scan_page") or pc.get("scan_page") or sp)
            c_hdr = str(pc.get("col_header") or w.get("column_header") or f"Col {c_i}")
            r_lbl_pc = str(pc.get("row_label") or w.get("row_label") or "").strip()
            row_prefix = (
                f"Row {r_i}{f' {r_lbl_pc!r}' if r_lbl_pc else ''}, "
                if (r_idx_int is None or r_i != r_idx_int)
                else ""
            )
            split_descriptions.append(
                f"{row_prefix}Col {c_i} '{c_hdr}' [scan p. {c_sp}]: "
                f"VLM='{w.get('primary_raw', '')}' vs Paddle='{w.get('paddle_raw', '')}'"
            )
            if c_sp not in seen_extra_sps and len(extra_crops) < 2:
                seen_extra_sps.add(c_sp)
                ex_rel, _ = _ensure_crop_thumbnail(
                    out_dir=out_dir,
                    scans_dir=scans_dir,
                    scan_page=c_sp,
                    row_index=pc.get("local_row_index", r_i),
                    total_rows=page_row_count_by_scan.get(c_sp, max(1, int(f_item.get("table_total_rows", 40)))),
                    col_index=pc.get("local_col_index", c_i),
                    n_cols=int(pc.get("local_n_cols", 0)),
                    kind="fail",
                    crop_cache=crop_cache,
                    table_y_bounds=paddle_y_bounds.get(c_sp),
                )
                if ex_rel and ex_rel != f_item.get("crop_relpath"):
                    extra_crops.append(ex_rel)

        if len(split_descriptions) > 4:
            paddle_dis_str = (
                " | ".join(split_descriptions[:4])
                + f" (+{len(split_descriptions) - 4} more witness splits)"
            )
        else:
            paddle_dis_str = " | ".join(split_descriptions)

        # Build concise participating / suspect cell coordinate summary with true scan_page
        if len(part_coords) <= 6:
            coord_parts = [
                f"r{pc['row_index']}×c{pc['col_index']} '{pc['col_header']}' [scan p. {pc['scan_page']}]='{pc['raw_text']}'"
                for pc in part_coords
            ]
            suspect_summary = "; ".join(coord_parts)
        else:
            lhs_pc = part_coords[0] if part_coords else None
            lead = (
                [
                    f"Summary r{lhs_pc['row_index']}×c{lhs_pc['col_index']} '{lhs_pc['col_header']}' [scan p. {lhs_pc['scan_page']}]='{lhs_pc['raw_text']}'"
                ]
                if lhs_pc
                else []
            )
            for _cl, sp_pc, _w in matched_splits[:3]:
                lead.append(
                    f"Suspect r{sp_pc['row_index']}×c{sp_pc['col_index']} '{sp_pc['col_header']}' [scan p. {sp_pc['scan_page']}]='{sp_pc['raw_text']}'"
                )
            lead.append(
                f"across {len(part_coords)} participating cells on scan p. {', '.join(str(x) for x in part_sps)}"
            )
            suspect_summary = "; ".join(lead)

        base_instr = str(
            f_item.get("verification_instruction") or _build_verification_instruction(f_item)
        )
        f_item["verification_instruction"] = base_instr
        has_fn_hint = bool(f_item.get("has_footnote_hint"))

        if matched_splits:
            priority_tier = "P2_WITNESS_SPLIT_MATH_FAIL"
            top_split = split_descriptions[0]
            what_txt = (
                f"Witness-split math failure (Δ = {delta_disp}: Extracted LHS {_fmt_review_num(printed_v)} vs Computed RHS {_fmt_review_num(computed_v)}). "
                f"Inspect suspect cell first -> {top_split}. "
                "If scan confirms OCR misread, enter true printed figure in reviewer_corrected_value (decision=ocr_error_fix); "
                "if printed page itself has an arithmetic typo, keep diplomatic value (decision=confirmed_historical_erratum)."
            )
        else:
            priority_tier = "P3_PRINTED_ERRATUM_CANDIDATE"
            witness_clause = (
                f"Both VLM and PaddleOCR agree on {agreed_count}/{len(part_coords)} participating cell(s)"
                if agreed_count > 0 and len(part_coords) > 0
                else "Single-witness math discrepancy (unmatched in PaddleOCR)"
            )
            fn_clause = (
                " Check bottom-of-page */†/@ footnotes first (footnote marker detected on row/page — e.g. 'Includes ...')."
                if has_fn_hint
                else " Check bottom-of-page footnotes for special inclusions/exclusions."
            )
            what_txt = (
                f"{witness_clause} despite algebraic residual Δ = {delta_disp} "
                f"(Extracted LHS {_fmt_review_num(printed_v)} vs Computed RHS {_fmt_review_num(computed_v)})."
                f"{fn_clause} If printed digits genuinely fail to sum, DO NOT alter diplomatic value — record confirmed_historical_erratum."
            )

        items.append(
            {
                "item_type": "math_discrepancy",
                "table_id": tid,
                "table_title": str(f_item.get("table_title") or ""),
                "scan_page": sp,
                "printed_page": str(f_item.get("printed_page") or ""),
                "group_path": str(f_item.get("group_path") or ""),
                "row_index": "" if r_idx_int is None else r_idx_int,
                "row_label": str(f_item.get("row_label") or ""),
                "row_label_tidy": str(f_item.get("row_label_tidy") or ""),
                "col_indices": json.dumps(c_list),
                "col_indices_list": c_list,
                "col_header": str(f_item.get("col_header") or ""),
                "rule": rule,
                "formula": str(f_item.get("formula") or rule),
                "printed": "" if printed_v is None else printed_v,
                "computed": "" if computed_v is None else computed_v,
                "diff": "" if diff_v is None else diff_v,
                "delta": delta_val,
                "delta_display": delta_disp,
                "verification_instruction": base_instr,
                "what_to_verify": what_txt,
                "priority_tier": priority_tier,
                "participating_scan_pages": ";".join(str(x) for x in part_sps),
                "participating_scan_pages_list": part_sps,
                "suspect_coords_summary": suspect_summary,
                "paddle_disagreements": paddle_dis_str,
                "crop_relpath": str(f_item.get("crop_relpath") or ""),
                "extra_crop_relpaths": extra_crops,
                "source_page_url": str(f_item.get("source_page_url") or ""),
                "reviewer_decision": "",
                "reviewer_corrected_value": "",
                "reviewer_notes": "",
            }
        )

    items.sort(
        key=lambda r: (
            _PRIORITY_RANK.get(str(r.get("priority_tier") or ""), 9),
            int(r["scan_page"]) if str(r.get("scan_page")).isdigit() else 0,
            str(r.get("table_id") or ""),
            int(r["row_index"]) if str(r.get("row_index")).isdigit() else -1,
        )
    )
    return items


def _write_verification_queue_csv(
    out_dir: Path,
    review_items: list[dict[str, Any]],
) -> Path:
    """Write complete, uncapped backward-compatible `verification_queue.csv` with reviewer workflow columns."""
    q_path = out_dir / "verification_queue.csv"
    rows_out = [{k: item.get(k, "") for k in VERIFICATION_QUEUE_FIELDNAMES} for item in review_items]
    with q_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=VERIFICATION_QUEUE_FIELDNAMES)
        w.writeheader()
        w.writerows(rows_out)
    return q_path


def _write_human_review_guide_md(
    out_dir: Path,
    volume_meta: dict[str, Any],
    qa_report: dict[str, Any],
    review_items: list[dict[str, Any]],
    total_cells: int,
    printed_page_by_scan: dict[int, str],
    page_title_by_scan: dict[int, str],
    url_by_scan: dict[int, str],
) -> Path:
    """Generate researcher-friendly `release/HUMAN_REVIEW_GUIDE.md` with triage summary, 15s protocol & page-by-page `[ ]` checklist."""
    bib = volume_meta.get("bibliographic") or {}
    src = volume_meta.get("source") or {}
    doc_id = str(qa_report.get("ia_id") or volume_meta.get("doc_id") or "")
    title = str(bib.get("title") or doc_id or "OpenIndica Census Volume")
    pub_year = bib.get("publication_year") or "Unspecified"
    item_url = str(src.get("item_url") or "")

    passed = int(qa_report.get("total_math_checks_passed", 0) or 0)
    failed = int(qa_report.get("total_math_checks_failed", 0) or 0)
    tot_checks = passed + failed
    pr = qa_report.get("overall_math_pass_rate")
    pr_str = (
        "Unchecked (no additive checks)"
        if (pr is None or tot_checks == 0)
        else f"**{float(pr) * 100:.2f}%** (`{passed:,} / {tot_checks:,}` checks passed)"
    )

    pad_summary = qa_report.get("paddle_corpus") or {}
    pad_rate = pad_summary.get("comparable_agreement_rate")
    pad_agree = int(pad_summary.get("cells_agreeing", 0) or 0)
    pad_dis = int(pad_summary.get("digit_disagreements", 0) or 0)
    pad_str = (
        "N/A (no PaddleOCR sidecars)"
        if pad_rate is None
        else f"**{float(pad_rate) * 100:.2f}%** (`{pad_agree:,} / {pad_agree + pad_dis:,}` comparable cells agreeing)"
    )
    heals_2d = int(qa_report.get("paddle_2d_healed_cells", 0) or 0)
    confirmed_errata = int(qa_report.get("confirmed_print_errors", 0) or 0)

    p1_items = [r for r in review_items if r.get("priority_tier") == "P1_ILLEGIBLE"]
    p2_items = [r for r in review_items if r.get("priority_tier") == "P2_WITNESS_SPLIT_MATH_FAIL"]
    p3_items = [r for r in review_items if r.get("priority_tier") == "P3_PRINTED_ERRATUM_CANDIDATE"]
    total_items = len(review_items)

    lines: list[str] = [
        f"# Post-Extraction Human Review Guide — {title}",
        "",
        "## 1. Executive Triage Summary",
        "",
        f"- **Volume Title:** {title}",
        f"- **Publication / Census Year:** `{pub_year}` · **Document ID (`doc_id`):** `{doc_id}`"
        + (f" ([Source Archive ↗]({item_url}))" if item_url else ""),
        (
            f"- **Corpus Scope:** `{qa_report.get('pages_processed', 0):,}` scan pages · "
            f"`{qa_report.get('tables_assembled', 0):,}` assembled tables · `{total_cells:,}` tidy cells"
        ),
        f"- **Algebraic Math Reconciliation:** {pr_str}",
        f"- **Independent `PaddleOCR-VL-1.8` Witness Agreement:** {pad_str}",
        f"- **`$0` 2D Orthogonal Paddle Heals Applied:** `{heals_2d:,}` (audit trail in `paddle_ocr/healed_cells_ledger.csv`)",
        f"- **Corroborated Historical Print Errors Already Logged:** `{confirmed_errata:,}` (`errata_ledger.csv`)",
        "",
        "### Priority Tier Breakdown",
        "",
        "| Priority Tier | Actionable Count | Definition & Reviewer ROI |",
        "|---|---:|---|",
        f"| **Tier 1 (`P1_ILLEGIBLE`)** | **{len(p1_items):,}** | Physical scan damage, ink blot, or spine-gutter clip (`[illegible]`). Transcribe only if unambiguously readable on original scan. |",
        f"| **Tier 2 (`P2_WITNESS_SPLIT_MATH_FAIL`)** | **{len(p2_items):,}** | **Highest ROI for OCR fixes:** Equation failed algebraically AND primary VLM (`muse-ember-1.1`) vs. `PaddleOCR-VL-1.8` disagree on >= 1 participating cell. Pinpoints the exact suspect cell(s) out of 10+ addends! |",
        f"| **Tier 3 (`P3_PRINTED_ERRATUM_CANDIDATE`)** | **{len(p3_items):,}** | Equation failed algebraically even though VLM & Paddle agree on the digits (or single-witness). Often a genuine 19th/20th-century typesetter arithmetic erratum or `*`/`†` footnote inclusion. |",
        f"| **Total Actionable Review Items** | **{total_items:,}** | 100% listed uncapped in [`verification_queue.csv`](verification_queue.csv) and [`volume_tables.xlsx`](volume_tables.xlsx) (`Reviewer_Checklist` sheet). |",
        "",
        "---",
        "",
        "## 2. 15-Second Human Reviewer Protocol (\"Where to Look & What to Verify\")",
        "",
        "1. **Open Each Flagged Scan Page Once:** The checklist below is grouped by physical `scan_page` (`nXXXX`). Click the **zoom crop** (`crops/*.jpg`), open [`volume_reader.html`](volume_reader.html), or follow the **Source Scan URL** to verify all flagged items on that page in one pass.",
        "2. **Use the Signed Algebraic Residual `Δ = Extracted LHS − Computed RHS`:**",
        "   - A clean power-of-10 residual points straight to a single-digit OCR/JBIG2 swap in the corresponding place value (e.g. `Δ = -100` or `Δ = +9,000` -> check the hundreds or thousands digit for `3↔8`, `0↔9`, `1↔7`, or `6↔8`).",
        "   - On **`P2`** items, compare `Δ` directly against the inline `VLM` vs. `PaddleOCR` reading — when their difference equals `Δ`, a 5-second crop check resolves the equation.",
        "3. **Check Bottom-of-Page Footnotes (`*`, `†`, `‡`, `@`, `(a)`):** Historical Census totals frequently include unenumerated frontier tracts, military cantonments, or special populations noted at the foot of the page (`\"Includes ... persons\"`). If a footnote accounts for `Δ`, record `footnote_inclusion` in `reviewer_decision`.",
        "4. **Non-Negotiable Diplomatic Archival Rule:** **Fix OCR / 1-bit JBIG2 misreads, but NEVER alter a genuine historical printing erratum just to force sums to balance.** Record your verdict in `verification_queue.csv` or the `Reviewer_Checklist` sheet of `volume_tables.xlsx` using:",
        "   - `ocr_error_fix` — OCR misread the scan; enter the true printed value in `reviewer_corrected_value`.",
        "   - `confirmed_historical_erratum` — Original printed typography genuinely contains a compositor/press arithmetic error; **keep the diplomatic printed value verbatim**.",
        "   - `footnote_inclusion` — Printed difference is explained by an archival footnote/headnote; keep diplomatic value and note the footnote in `reviewer_notes`.",
        "   - `confirmed_illegible` — Digit is physically destroyed/unreadable on the scan; retain `[illegible]`.",
        "",
        "---",
        "",
    ]

    if total_items == 0:
        lines.extend(
            [
                "## 3. Page-by-Page Actionable Checklist",
                "",
                "> **100% Automated Closure:** Zero `[illegible]` cells and zero unresolved mathematical discrepancies remain in this release.",
                "",
            ]
        )
        guide_path = out_dir / "HUMAN_REVIEW_GUIDE.md"
        guide_path.write_text("\n".join(lines), encoding="utf-8")
        return guide_path

    # Page Hotspot Summary Table (top pages by review item count)
    by_page_counts: dict[int, dict[str, int]] = {}
    for r in review_items:
        sp_i = int(r["scan_page"]) if str(r.get("scan_page")).isdigit() else 0
        slot = by_page_counts.setdefault(sp_i, {"P1": 0, "P2": 0, "P3": 0, "total": 0})
        tier = str(r.get("priority_tier") or "")
        if tier == "P1_ILLEGIBLE":
            slot["P1"] += 1
        elif tier == "P2_WITNESS_SPLIT_MATH_FAIL":
            slot["P2"] += 1
        else:
            slot["P3"] += 1
        slot["total"] += 1

    hotspot_pages = sorted(
        by_page_counts.items(),
        key=lambda kv: (-kv[1]["total"], -kv[1]["P1"], -kv[1]["P2"], kv[0]),
    )
    max_hotspots = min(len(hotspot_pages), 40)
    lines.extend(
        [
            f"## 3. Page Hotspot Summary ({len(hotspot_pages):,} physical scan pages with review items)",
            "",
            "| Physical Scan | Printed Folio | `P1` Illegible | `P2` Witness Split | `P3` Print Erratum | Total Items | Source Scan |",
            "|---|---|---:|---:|---:|---:|---|",
        ]
    )
    for sp_i, cnts in hotspot_pages[:max_hotspots]:
        pp_i = printed_page_by_scan.get(sp_i) or "-"
        surl_i = _resolve_scan_url(sp_i, doc_id, url_by_scan=url_by_scan, item_url=item_url)
        link_txt = f"[Open scan ↗]({surl_i})" if surl_i else "-"
        lines.append(
            f"| `n{sp_i:04d}` (scan `{sp_i}`) | `{pp_i}` | {cnts['P1']} | {cnts['P2']} | {cnts['P3']} | **{cnts['total']}** | {link_txt} |"
        )
    if len(hotspot_pages) > max_hotspots:
        lines.append(
            f"| *... {len(hotspot_pages) - max_hotspots:,} additional scan pages ...* | — | — | — | — | — | See `verification_queue.csv` |"
        )
    lines.extend(["", "---", ""])

    # Scale guard: <= 400 items -> list 100%; > 400 items -> 100% of P1_ILLEGIBLE + top 200 P2/P3
    is_truncated = total_items > 400
    if is_truncated:
        math_prioritized = [*p2_items, *p3_items][:200]
        checklist_items = [*p1_items, *math_prioritized]
    else:
        checklist_items = list(review_items)

    lines.append("## 4. Page-by-Page Actionable Checklist")
    lines.append("")
    if is_truncated:
        lines.extend(
            [
                f"> **Colonial Scale Guard (`{total_items:,}` total items > `400`):** Showing **100% of Tier 1 (`{len(p1_items):,}` `P1_ILLEGIBLE` items)** plus the **top `200` prioritized `P2`/`P3` math items** (`{len(checklist_items):,}` items below), grouped by physical `scan_page`. For the **complete, uncapped `{total_items:,}`-item queue**, open [`verification_queue.csv`](verification_queue.csv) or [`volume_tables.xlsx`](volume_tables.xlsx) (`Reviewer_Checklist` worksheet).",
                "",
            ]
        )
    else:
        lines.extend(
            [
                f"> Showing **100% (`{total_items:,} / {total_items:,}`)** of actionable review items grouped by physical `scan_page`.",
                "",
            ]
        )

    items_by_scan: dict[int, list[dict[str, Any]]] = {}
    for item in checklist_items:
        sp_i = int(item["scan_page"]) if str(item.get("scan_page")).isdigit() else 0
        items_by_scan.setdefault(sp_i, []).append(item)

    for sp_i in sorted(items_by_scan):
        page_list = sorted(
            items_by_scan[sp_i],
            key=lambda r: (
                _PRIORITY_RANK.get(str(r.get("priority_tier") or ""), 9),
                str(r.get("table_id") or ""),
                int(r["row_index"]) if str(r.get("row_index")).isdigit() else -1,
            ),
        )
        pp_folio = (
            printed_page_by_scan.get(sp_i)
            or next((str(x.get("printed_page") or "") for x in page_list if x.get("printed_page")), "")
            or "-"
        )
        ttitle = (
            page_title_by_scan.get(sp_i)
            or next((str(x.get("table_title") or "") for x in page_list if x.get("table_title")), "")
            or "Statistical Table"
        )
        surl_i = (
            _resolve_scan_url(sp_i, doc_id, url_by_scan=url_by_scan, item_url=item_url)
            or next((str(x.get("source_page_url") or "") for x in page_list if x.get("source_page_url")), "")
        )
        scan_hdr_link = f" · [Source Scan ↗]({surl_i})" if surl_i else ""

        lines.append(
            f"### Scan Page `n{sp_i:04d}` (Scan `{sp_i}` · Printed Folio: `{pp_folio}`){scan_hdr_link}"
        )
        lines.append(f"*Table:* **{ttitle}**")
        lines.append("")

        for it in page_list:
            tier = str(it.get("priority_tier") or "")
            short_b = "P1" if tier.startswith("P1") else ("P2" if tier.startswith("P2") else "P3")
            tid = str(it.get("table_id") or "")
            gp = str(it.get("group_path") or "").strip()
            rlbl = str(it.get("row_label") or "").strip()
            rtidy = str(it.get("row_label_tidy") or "").strip()
            lbl_disp = f"{rlbl} (expanded: {rtidy})" if (rtidy and rtidy != rlbl) else (rlbl or "-")
            geo_unit = f"`{gp}` -> `{lbl_disp}`" if (gp and gp != rlbl) else f"`{lbl_disp}`"
            r_idx = it.get("row_index")

            crop_links_md: list[str] = []
            c_primary = str(it.get("crop_relpath") or "")
            if c_primary:
                crop_links_md.append(f"[`{c_primary}`]({c_primary})")
            for ex_c in it.get("extra_crop_relpaths") or []:
                if ex_c and ex_c != c_primary:
                    crop_links_md.append(f"[`{ex_c}`]({ex_c})")
            crop_str = ", ".join(crop_links_md) if crop_links_md else "*(no local crop)*"

            if short_b == "P1":
                lines.append(
                    f"- [ ] **[{short_b}]** (`{tier}`) · Table `{tid}` · Unit: {geo_unit} (Row `{r_idx}`)"
                )
                lines.append(
                    f"  - **Cell & Diplomatic Text:** {it.get('suspect_coords_summary', '')}"
                )
                if it.get("paddle_disagreements"):
                    lines.append(
                        f"  - **`PaddleOCR` Witness Reading:** `{it['paddle_disagreements']}`"
                    )
                lines.append(f"  - **What to Verify:** {it.get('what_to_verify', '')}")
                lines.append(f"  - **Zoom Crop(s):** {crop_str}")
            else:
                part_sps = it.get("participating_scan_pages_list") or [sp_i]
                part_sps_txt = ", ".join(f"`n{int(p):04d}`" for p in part_sps)
                lines.append(
                    f"- [ ] **[{short_b}]** (`{tier}`) · Table `{tid}` · Unit: {geo_unit} (Row `{r_idx}`)"
                )
                lines.append(
                    f"  - **Rule & Formula:** `{it.get('rule', '')}` — {it.get('formula', '')}"
                )
                lines.append(
                    f"  - **Extracted LHS vs. Computed RHS:** LHS = `{_fmt_review_num(it.get('printed'))}` · "
                    f"Computed RHS = `{_fmt_review_num(it.get('computed'))}` · **Signed `Δ` = `{it.get('delta_display', '')}`**"
                )
                lines.append(
                    f"  - **Participating Cells ({part_sps_txt}):** {it.get('suspect_coords_summary', '')}"
                )
                if it.get("paddle_disagreements"):
                    lines.append(
                        f"  - **`PaddleOCR` Witness Split:** `{it['paddle_disagreements']}`"
                    )
                lines.append(f"  - **What to Verify:** {it.get('what_to_verify', '')}")
                lines.append(f"  - **Zoom Crop(s):** {crop_str}")
        lines.append("")

    guide_path = out_dir / "HUMAN_REVIEW_GUIDE.md"
    guide_path.write_text("\n".join(lines), encoding="utf-8")
    return guide_path


def _write_indicator_definitions_jsonl(
    out_dir: Path,
    ordered_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    table_ids: list[str],
    ia_id: str,
    url_by_scan: dict[int, str] | None = None,
    item_url: str = "",
) -> Path:
    """Extract prose methodological notes, flyleaves, and table footnotes into `indicator_definitions.jsonl`."""
    entries: list[str] = []
    for rec in ordered_records:
        sp = int(rec.get("scan_page", 0))
        ext = rec.get("extraction") if isinstance(rec.get("extraction"), dict) else {}
        prose = str(ext.get("prose_text") or "").strip()
        pp = str(ext.get("printed_page_number") or "")
        surl = _resolve_scan_url(
            sp,
            ia_id,
            url_by_scan=url_by_scan,
            item_url=item_url,
            fallback=str(rec.get("source_page_url") or ""),
        )
        if prose:
            entries.append(
                json.dumps(
                    {
                        "kind": "page_prose_or_flyleaf",
                        "ia_id": ia_id,
                        "scan_page": sp,
                        "printed_page": pp,
                        "page_class": str(ext.get("page_class") or ""),
                        "table_id": None,
                        "title": str(ext.get("table_title") or ""),
                        "text": prose,
                        "source_page_url": surl,
                    },
                    ensure_ascii=False,
                )
            )
    for tid, tbl in zip(table_ids, assembled_tables, strict=True):
        scans = [int(p) for p in (tbl.get("source_scan_pages") or [])]
        sp0: int | None = scans[0] if scans else None
        surl = _resolve_scan_url(
            sp0,
            ia_id,
            url_by_scan=url_by_scan,
            item_url=item_url,
        )
        for fn_txt in tbl.get("footnotes") or []:
            cleaned = str(fn_txt or "").strip()
            if cleaned:
                entries.append(
                    json.dumps(
                        {
                            "kind": "table_footnote",
                            "ia_id": ia_id,
                            "scan_page": 0 if sp0 is None else sp0,
                            "printed_page": str(tbl.get("printed_page_number") or ""),
                            "page_class": str(tbl.get("page_class") or ""),
                            "table_id": tid,
                            "title": str(tbl.get("table_title") or ""),
                            "text": cleaned,
                            "source_page_url": surl,
                        },
                        ensure_ascii=False,
                    )
                )
    out_path = out_dir / "indicator_definitions.jsonl"
    out_path.write_text(("\n".join(entries) + "\n") if entries else "", encoding="utf-8")
    return out_path


def _write_verification_report_html(
    out_dir: Path,
    volume_meta: dict[str, Any],
    qa_report: dict[str, Any],
    tables_manifest: list[dict[str, Any]],
    errata_rows: list[dict[str, Any]],
    unresolved_failures: list[dict[str, Any]],
    illegible_items: list[dict[str, Any]],
    spread_warnings: list[str],
    page_continuity_warnings: list[dict[str, Any]],
    cross_table_checks: list[dict[str, Any]],
    url_by_scan: dict[int, str] | None = None,
) -> Path:
    """Write self-contained scholarly HTML verification report with zoomed crops & 1-click IA links."""
    bib = volume_meta.get("bibliographic") or {}
    src = volume_meta.get("source") or {}
    rights = volume_meta.get("rights") or {}
    title = html_lib.escape(str(bib.get("title") or qa_report.get("ia_id") or "OpenIndica Census"))
    ia_id = html_lib.escape(str(qa_report.get("ia_id") or ""))
    item_url = html_lib.escape(str(src.get("item_url") or f"https://archive.org/details/{ia_id}"))

    pr = qa_report.get("overall_math_pass_rate")
    pr_disp = "Unchecked" if pr is None else f"{float(pr) * 100:.2f}%"

    def esc(x: Any) -> str:
        return html_lib.escape(str("" if x is None else x))

    def crop_cell_html(rel: str, alt: str) -> str:
        if not rel:
            return '<span class="muted">No local crop</span>'
        safe_rel = esc(rel)
        return (
            f'<a href="{safe_rel}" target="_blank" rel="noopener">'
            f'<img class="crop-thumb" src="{safe_rel}" alt="{esc(alt)}" loading="lazy"/></a>'
        )

    table_rows_html = []
    for t in tables_manifest:
        t_pr = t.get("pass_rate")
        t_status = t.get("status") or ("unchecked" if t_pr is None else ("fail" if t.get("checks_failed", 0) else "pass"))
        badge_cls = "badge-pass" if t_status == "pass" else ("badge-fail" if t_status == "fail" else "badge-muted")
        pr_txt = "Unchecked" if t_pr is None else f"{float(t_pr) * 100:.2f}%"
        raw_item_url = str(src.get("item_url") or "")
        scan_links = " ".join(
            f'<a href="{esc(_resolve_scan_url(int(sp), str(qa_report.get("ia_id") or ""), url_by_scan=url_by_scan, item_url=raw_item_url))}" target="_blank" rel="noopener">n{int(sp):04d}</a>'
            for sp in (t.get("scan_pages") or [])
        )
        table_rows_html.append(
            "<tr>"
            f"<td><code>{esc(t.get('table_id'))}</code></td>"
            f"<td>{esc(t.get('table_title'))}</td>"
            f"<td>{esc(t.get('printed_pages') or '-')}</td>"
            f"<td>{scan_links}</td>"
            f"<td>{esc(t.get('columns'))} × {esc(t.get('rows'))}</td>"
            f"<td>{esc(t.get('checks_passed'))} / {esc(t.get('checks_failed'))}</td>"
            f"<td>{esc(pr_txt)}</td>"
            f"<td><span class='badge {badge_cls}'>{esc(t_status)}</span></td>"
            f"<td>{esc(t.get('illegible_count'))}</td>"
            "</tr>"
        )

    err_rows_html = []
    for e in errata_rows:
        surl = esc(e.get("source_page_url") or "")
        sp_raw = e.get("scan_page")
        sp_disp = f"n{int(sp_raw):04d}" if str(sp_raw).isdigit() else "-"
        err_rows_html.append(
            "<tr>"
            f"<td><code>{esc(e.get('table_id'))}</code><br/><small>{esc(sp_disp)} (p. {esc(e.get('printed_page') or '-')})</small></td>"
            f"<td>{esc(e.get('row_label'))}<br/><small>{esc(e.get('column_header'))}</small></td>"
            f"<td><code>{esc(e.get('rule'))}</code></td>"
            f"<td>{esc(e.get('printed_value'))}</td>"
            f"<td>{esc(e.get('expected_value'))}</td>"
            f"<td>{esc(e.get('diff'))}</td>"
            f"<td>{esc(e.get('evidence'))}</td>"
            f"<td>{crop_cell_html(str(e.get('crop_image_relpath') or ''), 'Erratum crop')}</td>"
            f"<td><a href='{surl}' target='_blank' rel='noopener'>Verify scan ↗</a></td>"
            "</tr>"
        )

    fail_rows_html = []
    for f_item in unresolved_failures[:200]:
        surl = esc(f_item.get("source_page_url") or "")
        fail_rows_html.append(
            "<tr>"
            f"<td><code>{esc(f_item.get('table_id'))}</code><br/><small>n{esc(f_item.get('scan_page'))}</small></td>"
            f"<td>{esc(f_item.get('row_label'))}<br/><small>row {esc(f_item.get('row_index'))} · cols {esc(f_item.get('col_indices'))}</small></td>"
            f"<td><code>{esc(f_item.get('rule'))}</code></td>"
            f"<td>{esc(f_item.get('printed'))}</td>"
            f"<td>{esc(f_item.get('computed'))}</td>"
            f"<td>{esc(f_item.get('diff'))}</td>"
            f"<td><small>{esc(f_item.get('verification_instruction') or '')}</small></td>"
            f"<td>{crop_cell_html(str(f_item.get('crop_relpath') or ''), 'Discrepancy crop')}</td>"
            f"<td><a href='{surl}' target='_blank' rel='noopener'>Verify scan ↗</a></td>"
            "</tr>"
        )

    ill_rows_html = []
    for il in illegible_items[:200]:
        surl = esc(il.get("source_page_url") or "")
        ill_rows_html.append(
            "<tr>"
            f"<td><code>{esc(il.get('table_id'))}</code><br/><small>n{esc(il.get('scan_page'))}</small></td>"
            f"<td>row {esc(il.get('row_index'))}, col {esc(il.get('col_index'))}<br/><small>{esc(il.get('row_label'))}</small></td>"
            f"<td><code>{esc(il.get('raw'))}</code></td>"
            f"<td>{crop_cell_html(str(il.get('crop_relpath') or ''), 'Illegible gutter crop')}</td>"
            f"<td><a href='{surl}' target='_blank' rel='noopener'>Verify scan ↗</a></td>"
            "</tr>"
        )

    warn_items_html = "".join(f"<li>{esc(w)}</li>" for w in spread_warnings)
    cont_items_html = "".join(
        f"<li>{esc(json.dumps(w, ensure_ascii=False))}</li>" for w in page_continuity_warnings
    )
    xt_pass = sum(1 for c in cross_table_checks if c.get("status") == "pass")
    xt_skip = sum(1 for c in cross_table_checks if c.get("status") == "skipped_illegible")
    xt_fails = [c for c in cross_table_checks if c.get("status") == "fail"]
    xt_summary_parts = [
        f"<strong>{xt_pass:,}</strong> pass",
        f"<strong>{len(xt_fails):,}</strong> fail",
        f"<strong>{xt_skip:,}</strong> skipped (illegible)",
    ]
    xt_summary_html = (
        f"<p class='muted'>Summary: {' · '.join(xt_summary_parts)}"
        + (
            f" (showing first 200 of {len(xt_fails):,} failures; see <code>QA_REPORT.json</code> for full list)"
            if len(xt_fails) > 200
            else ""
        )
        + "</p>"
        if cross_table_checks
        else ""
    )
    cross_items_html = "".join(
        f"<li><code>{esc(c.get('rule'))}</code> · {esc(c.get('geography'))} "
        f"({esc(c.get('sex'))}, {esc(c.get('religion'))}, {esc(c.get('age_bucket'))}): "
        f"printed={esc(c.get('printed'))}, computed={esc(c.get('computed'))}, diff={esc(c.get('diff'))} "
        f"<span class='muted'>[{esc(c.get('count_table'))} ↔ {esc(c.get('pct_table'))}]</span></li>"
        for c in xt_fails[:200]
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Verification Report — {title}</title>
<style>
  :root {{ --bg:#f8fafc; --card:#ffffff; --ink:#0f172a; --muted:#475569; --line:#e2e8f0; --accent:#1e3a8a; }}
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background:var(--bg); color:var(--ink); margin:0; padding:2rem; line-height:1.5; }}
  .wrap {{ max-width:1360px; margin:0 auto; }}
  header {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:1.5rem; margin-bottom:1.5rem; }}
  h1 {{ margin:0 0 .4rem; font-size:1.55rem; color:var(--accent); }}
  h2 {{ margin:2rem 0 .75rem; font-size:1.2rem; color:var(--accent); border-bottom:2px solid var(--line); padding-bottom:.35rem; }}
  .meta {{ color:var(--muted); font-size:.92rem; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(170px, 1fr)); gap:.85rem; margin-bottom:1.5rem; }}
  .kpi {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:.9rem 1rem; }}
  .kpi .lbl {{ font-size:.78rem; text-transform:uppercase; color:var(--muted); letter-spacing:.03em; }}
  .kpi .val {{ font-size:1.45rem; font-weight:700; margin-top:.2rem; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); font-size:.88rem; margin-bottom:1.5rem; }}
  th, td {{ border:1px solid var(--line); padding:.55rem .65rem; text-align:left; vertical-align:top; }}
  th {{ background:#f1f5f9; font-weight:600; position:sticky; top:0; }}
  .badge {{ display:inline-block; padding:.15rem .45rem; border-radius:4px; font-size:.76rem; font-weight:600; }}
  .badge-pass {{ background:#dcfce7; color:#166534; }}
  .badge-fail {{ background:#fee2e2; color:#991b1b; }}
  .badge-muted {{ background:#e2e8f0; color:#334155; }}
  .crop-thumb {{ max-width:340px; max-height:160px; border:1px solid #cbd5e1; border-radius:4px; display:block; }}
  .muted {{ color:var(--muted); font-size:.84rem; }}
  a {{ color:#1d4ed8; text-decoration:none; }}
  a:hover {{ text-decoration:underline; }}
  code {{ background:#f1f5f9; padding:.1rem .3rem; border-radius:3px; font-size:.84em; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>OpenIndica-Census Verification &amp; Audit Report: {title}</h1>
    <div class="meta">
      IA Identifier: <code>{ia_id}</code> ·
      <a href="{item_url}" target="_blank" rel="noopener">Original Archive Item ↗</a> ·
      Holding Institution: {esc(src.get('holding_institution'))} ·
      Rights: {esc(rights.get('status'))} ({esc(rights.get('data_license'))})
    </div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="lbl">Pages Processed</div><div class="val">{esc(qa_report.get('pages_processed', 0))}</div></div>
    <div class="kpi"><div class="lbl">Tables Assembled</div><div class="val">{esc(qa_report.get('tables_assembled', 0))}</div></div>
    <div class="kpi"><div class="lbl">Overall Math Pass Rate</div><div class="val">{esc(pr_disp)}</div></div>
    <div class="kpi"><div class="lbl">Checks Passed / Failed</div><div class="val">{esc(qa_report.get('total_math_checks_passed', 0))} / {esc(qa_report.get('total_math_checks_failed', 0))}</div></div>
    <div class="kpi"><div class="lbl">Confirmed Print Errors</div><div class="val">{esc(len(errata_rows))}</div></div>
    <div class="kpi"><div class="lbl">Unresolved Failures</div><div class="val">{esc(len(unresolved_failures))}</div></div>
    <div class="kpi"><div class="lbl">Illegible Cells</div><div class="val">{esc(len(illegible_items))}</div></div>
    <div class="kpi"><div class="lbl">Est. Cost / 1k pp</div><div class="val">${esc(qa_report.get('est_cost_per_1k_pages_usd', 0.0))}</div></div>
  </section>

  <h2>1. Assembled Statistical Tables</h2>
  <table>
    <thead><tr><th>Table ID</th><th>Title</th><th>Printed</th><th>Scans</th><th>Shape</th><th>Pass / Fail</th><th>Pass Rate</th><th>Status</th><th>Illegible</th></tr></thead>
    <tbody>{"".join(table_rows_html) or "<tr><td colspan='9' class='muted'>No statistical tables assembled.</td></tr>"}</tbody>
  </table>

  <h2>2. Confirmed Source Print Errors (Errata Ledger)</h2>
  <table>
    <thead><tr><th>Table / Scan</th><th>Row &amp; Column</th><th>Rule</th><th>Printed</th><th>Expected</th><th>Diff</th><th>Evidence</th><th>Zoomed Crop</th><th>Scan</th></tr></thead>
    <tbody>{"".join(err_rows_html) or "<tr><td colspan='9' class='muted'>No confirmed source print errors logged.</td></tr>"}</tbody>
  </table>

  <h2>3. Unresolved Mathematical Discrepancies (Full list in <code>verification_queue.csv</code>)</h2>
  <table>
    <thead><tr><th>Table / Scan</th><th>Location</th><th>Rule</th><th>Printed</th><th>Computed</th><th>Diff</th><th>Reviewer Instruction</th><th>Zoomed Crop</th><th>Scan</th></tr></thead>
    <tbody>{"".join(fail_rows_html) or "<tr><td colspan='9' class='muted'>Zero unresolved discrepancies.</td></tr>"}</tbody>
  </table>

  <h2>4. Illegible Cells Ledger</h2>
  <table>
    <thead><tr><th>Table / Scan</th><th>Cell</th><th>Raw Transcription</th><th>Gutter / Row Crop</th><th>Scan</th></tr></thead>
    <tbody>{"".join(ill_rows_html) or "<tr><td colspan='5' class='muted'>Zero illegible cells recorded.</td></tr>"}</tbody>
  </table>

  <h2>5. Spread Alignment, Continuity &amp; Cross-Table Diagnostics</h2>
  <p><strong>Facing-spread warnings ({len(spread_warnings)}):</strong></p>
  <ul>{warn_items_html or "<li class='muted'>None</li>"}</ul>
  <p><strong>Printed-page continuity warnings ({len(page_continuity_warnings)}):</strong></p>
  <ul>{cont_items_html or "<li class='muted'>None</li>"}</ul>
  <p><strong>Cross-table algebraic checks ({len(cross_table_checks):,}):</strong></p>
  {xt_summary_html}
  <ul>{cross_items_html or "<li class='muted'>None</li>"}</ul>
</div>
</body>
</html>
"""
    report_path = out_dir / "verification_report.html"
    report_path.write_text(html_doc, encoding="utf-8")
    return report_path


def export_volume_release(
    ia_id: str,
    ordered_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    out_dir: Path,
    volume_meta: dict[str, Any] | None = None,
    spread_warnings: list[str] | None = None,
    errata: list[dict[str, Any]] | None = None,
    scans_dir: Path | None = None,
    paddle_dir: Path | None = None,
    pipeline_version: str = "0.1.0",
    git_commit: str | None = None,
    cross_table_checks: list[dict[str, Any]] | None = None,
    page_continuity_warnings: list[dict[str, Any]] | None = None,
    paddle_2d_healed: list[dict[str, Any]] | None = None,
    reconcile_fn: Any = None,
) -> dict[str, Any]:
    """Export complete scholarly release bundle (CSV, Parquet, DuckDB, SQLite FTS5, Stata, Excel, HTML, 5-layer provenance)."""
    from openindica_census.reconcile import reconcile_table

    out_dir.mkdir(parents=True, exist_ok=True)
    reconciler = reconcile_fn or reconcile_table
    resolved_scans_dir = scans_dir if scans_dir is not None else (
        out_dir.parent / "scans" if (out_dir.parent / "scans").is_dir() else None
    )
    resolved_paddle_dir = paddle_dir if paddle_dir is not None else (
        out_dir.parent / "pages" / "paddle" if (out_dir.parent / "pages" / "paddle").is_dir() else None
    )
    paddle_y_bounds = _load_paddle_table_y_bounds(resolved_paddle_dir)
    meta = normalize_volume_meta(volume_meta, ia_id=ia_id)
    item_url = str((meta.get("source") or {}).get("item_url") or "")
    url_by_scan: dict[int, str] = {}
    page_row_count_by_scan: dict[int, int] = {}
    printed_page_by_scan: dict[int, str] = {}
    page_title_by_scan: dict[int, str] = {}
    page_has_footnotes_by_scan: dict[int, bool] = {}
    for rec in ordered_records:
        rec_sp = int(rec.get("scan_page", 0))
        rec_url = str(
            rec.get("source_page_url")
            or (rec.get("image_provenance") or {}).get("source_page_url")
            or ""
        ).strip()
        if rec_url:
            url_by_scan[rec_sp] = rec_url
        elif item_url and "archive.org" not in item_url:
            url_by_scan[rec_sp] = f"{item_url}#page={rec_sp}"
        rec_ext = rec.get("extraction") if isinstance(rec.get("extraction"), dict) else {}
        rec_pp = str(
            rec_ext.get("printed_page_number")
            or rec.get("printed_page")
            or (rec.get("image_provenance") or {}).get("printed_page")
            or ""
        ).strip()
        if rec_pp:
            printed_page_by_scan[rec_sp] = rec_pp
        rec_tt = str(rec_ext.get("table_title") or rec.get("table_title") or "").strip()
        if rec_tt:
            page_title_by_scan[rec_sp] = rec_tt
        page_has_footnotes_by_scan[rec_sp] = bool(rec_ext.get("footnotes") or rec.get("footnotes"))
        page_row_count_by_scan[rec_sp] = max(
            1,
            sum(1 for rr in (rec_ext.get("rows") or []) if rr.get("row_type") != "section_header"),
        )

    # Layer 1 & Layers 2-4
    write_volume_metadata(out_dir, meta)
    pages_jsonl_path = write_pages_jsonl(out_dir, ordered_records, ia_id)

    raw_errata: list[dict[str, Any]]
    if errata is not None:
        raw_errata = [dict(e) for e in errata]
    else:
        raw_errata = []
        for rec in ordered_records:
            raw_errata.extend(dict(e) for e in (rec.get("confirmed_errata") or []))

    # Assign table IDs first so geography & per-table exports share identical IDs
    start_scan = (
        int(_first_not_none(ordered_records[0].get("scan_page"), 1))
        if ordered_records
        else 1
    )
    end_scan = (
        int(_first_not_none(ordered_records[-1].get("scan_page"), start_scan))
        if ordered_records
        else start_scan
    )
    table_ids: list[str] = []
    for idx, tbl in enumerate(assembled_tables, start=1):
        scan_pages = tbl.get("source_scan_pages") or []
        p_first = int(scan_pages[0]) if scan_pages else start_scan
        tid = str(tbl.get("table_id") or f"{ia_id}_t{idx:03d}_n{p_first:04d}")
        table_ids.append(tid)

    crop_cache: dict[tuple[int, str], tuple[str, str]] = {}
    table_rows_by_scan: dict[int, int] = {}
    table_cols_by_scan: dict[int, int] = {}
    for tbl in assembled_tables:
        n_r = len(tbl.get("rows") or [])
        n_c = len(tbl.get("columns") or [])
        for sp in tbl.get("source_scan_pages") or []:
            table_rows_by_scan[int(sp)] = n_r
            table_cols_by_scan[int(sp)] = n_c

    # Enrich errata with crop thumbnails and canonical fields
    normalized_errata: list[dict[str, Any]] = []
    for er in raw_errata:
        norm_er = _normalize_erratum_row(er)
        sp = None if norm_er["scan_page"] == "" else int(norm_er["scan_page"])
        sp_key = -1 if sp is None else sp
        r_idx_raw = er.get("source_row_index", norm_er["row_index"])
        r_idx = None if r_idx_raw in (None, "") else int(r_idx_raw)
        c_list = _parse_col_indices(norm_er["col_indices"])
        if sp is not None and not norm_er["source_page_url"]:
            norm_er["source_page_url"] = _resolve_scan_url(
                sp, ia_id, url_by_scan=url_by_scan, item_url=item_url
            )
        rel, digest = _ensure_crop_thumbnail(
            out_dir=out_dir,
            scans_dir=resolved_scans_dir,
            scan_page=sp,
            row_index=r_idx,
            total_rows=page_row_count_by_scan.get(sp_key, table_rows_by_scan.get(sp_key, 40)),
            col_index=c_list[0] if c_list else None,
            n_cols=table_cols_by_scan.get(sp_key, 0),
            existing_relpath=norm_er["crop_image_relpath"],
            kind="erratum",
            crop_cache=crop_cache,
            table_y_bounds=paddle_y_bounds.get(sp_key),
        )
        if rel:
            norm_er["crop_image_relpath"] = rel
            norm_er["crop_sha256"] = digest
        normalized_errata.append(norm_er)

    # Write errata_ledger.csv
    errata_path = out_dir / "errata_ledger.csv"
    with errata_path.open("w", newline="", encoding="utf-8") as f:
        ew = csv.DictWriter(f, fieldnames=ERRATA_FIELDNAMES)
        ew.writeheader()
        ew.writerows(normalized_errata)

    # Export every assembled table (without overwriting datapackage/manifest)
    tables_manifest: list[dict[str, Any]] = []
    table_resources: list[dict[str, Any]] = []
    all_tidy_frames: list[pa.Table] = []
    all_tidy_rows_full: list[dict[str, Any]] = []
    all_tidy_rows_clean: list[dict[str, Any]] = []
    expected_dip_names: set[str] = set()
    expected_tidy_names: set[str] = set()
    expected_pq_names: set[str] = set()
    table_export_items: list[dict[str, Any]] = []
    unresolved_failures: list[dict[str, Any]] = []
    illegible_items: list[dict[str, Any]] = []

    errata_sig_set = {
        (
            str(e["scan_page"]),
            str(e["row_index"]),
            str(e["rule"]),
            tuple(_parse_col_indices(e["col_indices"])),
        )
        for e in normalized_errata
        if e["row_index"] != "" and e["rule"] != ""
    }
    errata_label_set = {
        (
            str(e["scan_page"]),
            str(e["row_label"]).strip().lower(),
            str(e["column_header"]).strip().lower(),
            str(e["printed_value"]),
        )
        for e in normalized_errata
        if str(e["column_header"]).strip() != ""
    }

    for tid, tbl in zip(table_ids, assembled_tables, strict=True):
        scan_pages = [int(p) for p in (tbl.get("source_scan_pages") or [])]
        p_first = scan_pages[0] if scan_pages else start_scan
        src_url = _resolve_scan_url(p_first, ia_id, url_by_scan=url_by_scan, item_url=item_url)
        rep = reconciler(tbl)

        artifact_cache: dict[str, Any] = {}
        exp = export_table_bundle(
            table=tbl,
            report=rep,
            out_dir=out_dir,
            table_id=tid,
            source_page_url=src_url,
            errata=normalized_errata,
            write_datapackage=False,
            write_manifest=False,
            write_errata=False,
            url_by_scan=url_by_scan,
            item_url=item_url,
            _artifact_cache=artifact_cache,
        )
        expected_dip_names.add(f"{tid}.csv")
        expected_tidy_names.add(f"{tid}.tidy.csv")
        if exp["parquet"]:
            expected_pq_names.add(f"{tid}.parquet")

        tidy_rows_full = artifact_cache["tidy_rows_full"]
        all_tidy_rows_full.extend(tidy_rows_full)
        all_tidy_rows_clean.extend(artifact_cache["tidy_rows_clean"])
        if artifact_cache.get("arrow_table") is not None:
            all_tidy_frames.append(artifact_cache["arrow_table"])

        passed = int(rep.passed)
        failed = int(rep.failed)
        raw_pr = getattr(rep, "pass_rate", None)
        pass_rate = None if (passed + failed == 0 or raw_pr is None) else round(float(raw_pr), 4)
        rep_status = getattr(rep, "status", None) or (
            "unchecked" if pass_rate is None else ("fail" if failed > 0 else "pass")
        )

        manifest_entry = {
            "table_id": tid,
            "table_title": str(tbl.get("table_title") or ""),
            "printed_pages": str(tbl.get("printed_page_number") or ""),
            "scan_pages": scan_pages,
            "source_url": src_url,
            "columns": int(rep.n_columns),
            "rows": int(rep.n_rows),
            "checks_passed": passed,
            "checks_failed": failed,
            "pass_rate": pass_rate,
            "status": rep_status,
            "illegible_count": len(rep.illegible_cells),
            "tidy_row_count": exp["tidy_row_count"],
        }
        tables_manifest.append(manifest_entry)
        table_export_items.append(
            {
                "table_id": tid,
                "table": tbl,
                "manifest_entry": manifest_entry,
                "tidy_rows_full": tidy_rows_full,
            }
        )

        table_resources.extend(
            [
                {
                    "name": f"{tid}-diplomatic",
                    "path": f"csv_diplomatic/{tid}.csv",
                    "format": "csv",
                    "mediatype": "text/csv",
                },
                {
                    "name": f"{tid}-tidy",
                    "path": f"csv_tidy/{tid}.tidy.csv",
                    "profile": "tabular-data-resource",
                    "format": "csv",
                    "mediatype": "text/csv",
                },
            ]
        )
        if exp["parquet"]:
            table_resources.append(
                {
                    "name": f"{tid}-parquet",
                    "path": f"parquet/{tid}.parquet",
                    "profile": "tabular-data-resource",
                    "format": "parquet",
                    "mediatype": "application/vnd.apache.parquet",
                }
            )

        rows_by_idx = {int(r.get("row_index", i)): r for i, r in enumerate(tbl.get("rows") or [])}
        tbl_cols = tbl.get("columns") or []
        tbl_title_str = str(tbl.get("table_title") or "")
        tbl_default_pp = str(tbl.get("printed_page_number") or "")
        tbl_has_fns = bool(tbl.get("footnotes"))
        blank_coords_set: set[tuple[int, int]] = {
            (int(br), int(bc)) for br, bc in (getattr(rep, "blank_coords", None) or ())
        }
        tidy_label_by_row: dict[int, str] = {}
        tidy_fn_by_coord: set[tuple[int, int]] = set()
        for tr in tidy_rows_full:
            tri = int(tr["row_index"])
            tci = int(tr["col_index"])
            if tri not in tidy_label_by_row:
                tidy_label_by_row[tri] = str(tr.get("row_label_tidy") or "")
            if tr.get("footnote_marker"):
                tidy_fn_by_coord.add((tri, tci))

        page_local_col_info: dict[int, tuple[int, int]] = {}
        for _slot_half, grp_c_idxs in group_columns_by_page_half(tbl_cols):
            half_ncols = max(
                len(grp_c_idxs),
                max(
                    (int(tbl_cols[g].get("source_col_index", pos)) + 1 for pos, g in enumerate(grp_c_idxs)),
                    default=1,
                ),
            )
            for pos, g_ci in enumerate(grp_c_idxs):
                page_local_col_info[g_ci] = (
                    int(tbl_cols[g_ci].get("source_col_index", pos)),
                    half_ncols,
                )

        prov_memo: dict[tuple[int, int, bool], tuple[int | None, int | None]] = {}

        for chk in rep.checks:
            if chk.status != "fail":
                continue
            r_obj = rows_by_idx.get(chk.row_index) if chk.row_index is not None else None
            valid_chk_cols = [ci for ci in (chk.col_indices or []) if 0 <= ci < len(tbl_cols)]
            anchor_ci: int | None = valid_chk_cols[0] if valid_chk_cols else (
                chk.col_indices[0] if chk.col_indices else None
            )
            r_sp = p_first
            crop_ri = chk.row_index
            if r_obj is not None and valid_chk_cols and chk.row_index is not None:
                resolved_pairs = [
                    (
                        ci,
                        *_memoized_cell_provenance(
                            prov_memo, rows_by_idx, tbl_cols, scan_pages, int(chk.row_index), ci, False
                        ),
                    )
                    for ci in valid_chk_cols
                ]
                non_null = [(ci, sp_v, ri_v) for ci, sp_v, ri_v in resolved_pairs if sp_v is not None]
                if not non_null:
                    ci0 = valid_chk_cols[0]
                    sp0_fb, ri0_fb = _memoized_cell_provenance(
                        prov_memo, rows_by_idx, tbl_cols, scan_pages, int(chk.row_index), ci0, True
                    )
                    if sp0_fb is not None:
                        non_null = [(ci0, sp0_fb, ri0_fb)]
                if non_null:
                    anchor_ci, cand_sp, cand_ri = non_null[0]
                    r_sp = int(cand_sp)
                    crop_ri = chk.row_index if cand_ri is None else int(cand_ri)
            elif r_obj is not None:
                r_sp = int(_first_not_none(r_obj.get("source_scan_page"), p_first))
                crop_ri = (
                    int(r_obj["source_row_index"])
                    if r_obj.get("source_row_index") is not None
                    else chk.row_index
                )
            chk_col_hdr = (
                " > ".join(str(x) for x in (tbl_cols[chk.col_indices[0]].get("header_path") or []))
                if (chk.col_indices and 0 <= chk.col_indices[0] < len(tbl_cols))
                else ""
            )
            if (
                str(r_sp),
                "" if chk.row_index is None else str(chk.row_index),
                str(chk.rule),
                tuple(int(c) for c in (chk.col_indices or [])),
            ) in errata_sig_set:
                continue
            if (
                str(r_sp),
                chk.row_label.strip().lower(),
                chk_col_hdr.strip().lower(),
                "" if chk.printed is None else str(chk.printed),
            ) in errata_label_set:
                continue
            if anchor_ci is not None and anchor_ci in page_local_col_info:
                local_fail_ci: int | None = page_local_col_info[anchor_ci][0]
                local_fail_ncols = page_local_col_info[anchor_ci][1]
            else:
                local_fail_ci = anchor_ci
                local_fail_ncols = rep.n_columns
            crop_rel, _ = _ensure_crop_thumbnail(
                out_dir=out_dir,
                scans_dir=resolved_scans_dir,
                scan_page=r_sp,
                row_index=crop_ri,
                total_rows=page_row_count_by_scan.get(r_sp, max(1, len(tbl.get("rows") or []))),
                col_index=local_fail_ci,
                n_cols=local_fail_ncols,
                kind="fail",
                crop_cache=crop_cache,
                table_y_bounds=paddle_y_bounds.get(r_sp),
            )

            # Resolve exact participating cell provenance across multi-spread & vertical-continuation tables
            if str(chk.rule).startswith("vertical_"):
                part_rows = [
                    int(ri)
                    for ri in (
                        getattr(chk, "row_indices", None)
                        or ([chk.row_index] if chk.row_index is not None else [])
                    )
                    if ri is not None
                ]
            else:
                part_rows = [int(chk.row_index)] if chk.row_index is not None else []

            formula_str, target_col_hdr = _build_human_formula_and_target_header(
                rule=str(chk.rule),
                row_index=chk.row_index,
                row_label=str(chk.row_label or ""),
                col_indices=valid_chk_cols,
                participating_rows=part_rows,
                tbl_cols=tbl_cols,
                rows_by_idx=rows_by_idx,
            )

            participating_coords: list[dict[str, Any]] = []
            has_fn_hint = (
                tbl_has_fns
                or page_has_footnotes_by_scan.get(r_sp, False)
                or bool(_GEO_FOOTNOTE_TAIL_RE.search(str(chk.row_label or "")))
            )
            # Order participating coords so summary/LHS cell appears first when present
            ordered_part_rows = (
                [int(chk.row_index), *[ri for ri in part_rows if ri != chk.row_index]]
                if (chk.row_index is not None and int(chk.row_index) in part_rows)
                else part_rows
            )
            ordered_part_cols = (
                [valid_chk_cols[2], valid_chk_cols[0], valid_chk_cols[1]]
                if (chk.rule == "horizontal_m_plus_f" and len(valid_chk_cols) >= 3)
                else valid_chk_cols
            )
            for p_ri in ordered_part_rows:
                p_ro = rows_by_idx.get(p_ri)
                if p_ro is None:
                    continue
                p_cells = p_ro.get("cells") or []
                for p_ci in ordered_part_cols:
                    if (p_ri, p_ci) in blank_coords_set:
                        continue
                    c_sp, c_lri = _memoized_cell_provenance(
                        prov_memo, rows_by_idx, tbl_cols, scan_pages, p_ri, p_ci, False
                    )
                    if c_sp is None:
                        c_sp, c_lri = _memoized_cell_provenance(
                            prov_memo, rows_by_idx, tbl_cols, scan_pages, p_ri, p_ci, True
                        )
                    cell_sp_int = int(c_sp) if c_sp is not None else r_sp
                    if (p_ri, p_ci) in tidy_fn_by_coord or page_has_footnotes_by_scan.get(cell_sp_int, False):
                        has_fn_hint = True
                    l_ci, l_nc = page_local_col_info.get(p_ci, (p_ci, rep.n_columns))
                    c_hdr_p = " > ".join(
                        str(h) for h in (tbl_cols[p_ci].get("header_path") or []) if str(h).strip()
                    )
                    participating_coords.append(
                        {
                            "row_index": p_ri,
                            "col_index": p_ci,
                            "scan_page": cell_sp_int,
                            "local_row_index": p_ri if c_lri is None else int(c_lri),
                            "local_col_index": l_ci,
                            "local_n_cols": l_nc,
                            "col_header": c_hdr_p or f"Col {p_ci}",
                            "row_label": str(p_ro.get("row_label") or ""),
                            "raw_text": str(p_cells[p_ci]) if p_ci < len(p_cells) else "",
                        }
                    )

            gp_str = " > ".join(str(g) for g in ((r_obj or {}).get("group_path") or []) if str(g).strip())
            if gp_str and _GEO_FOOTNOTE_TAIL_RE.search(gp_str):
                has_fn_hint = True
            resolved_pp = (
                printed_page_by_scan.get(r_sp)
                or str((r_obj or {}).get("printed_page") or tbl_default_pp)
            )
            unresolved_failures.append(
                {
                    "table_id": tid,
                    "table_title": tbl_title_str,
                    "table_total_rows": len(tbl.get("rows") or []),
                    "scan_page": r_sp,
                    "printed_page": resolved_pp,
                    "group_path": gp_str,
                    "row_index": chk.row_index,
                    "row_label": chk.row_label,
                    "row_label_tidy": (
                        tidy_label_by_row.get(int(chk.row_index), "")
                        if chk.row_index is not None
                        else ""
                    ),
                    "col_indices": chk.col_indices,
                    "col_header": target_col_hdr or chk_col_hdr,
                    "rule": chk.rule,
                    "formula": formula_str,
                    "participating_coords": participating_coords,
                    "has_footnote_hint": has_fn_hint,
                    "printed": chk.printed,
                    "computed": chk.computed,
                    "diff": chk.diff,
                    "crop_relpath": crop_rel,
                    "source_page_url": _resolve_scan_url(
                        r_sp, ia_id, url_by_scan=url_by_scan, item_url=item_url
                    ),
                }
            )

        # Collect all [illegible] cells (including fallback scan if a custom reconciler omitted rep.illegible_cells)
        ill_tuples: list[tuple[int, int, str]] = [
            (int(ri), int(ci), str(rw)) for ri, ci, rw in rep.illegible_cells
        ]
        seen_ill_coords: set[tuple[int, int]] = {(ri, ci) for ri, ci, _ in ill_tuples}
        for tr in tidy_rows_full:
            if tr.get("is_illegible"):
                t_ri, t_ci = int(tr["row_index"]), int(tr["col_index"])
                if (t_ri, t_ci) not in seen_ill_coords:
                    seen_ill_coords.add((t_ri, t_ci))
                    ill_tuples.append((t_ri, t_ci, str(tr.get("raw_text") or "[illegible]")))

        for r_idx, c_idx, raw_ill in ill_tuples:
            r_obj = rows_by_idx.get(r_idx)
            r_sp = p_first
            crop_ri = r_idx
            if r_obj is not None and 0 <= c_idx < len(tbl_cols):
                cand_sp, cand_ri = _memoized_cell_provenance(
                    prov_memo, rows_by_idx, tbl_cols, scan_pages, r_idx, c_idx, True
                )
                if cand_sp is not None:
                    r_sp = int(cand_sp)
                if cand_ri is not None:
                    crop_ri = int(cand_ri)
            elif r_obj is not None:
                r_sp = int(_first_not_none(r_obj.get("source_scan_page"), p_first))
                crop_ri = (
                    int(r_obj["source_row_index"])
                    if r_obj.get("source_row_index") is not None
                    else r_idx
                )
            if c_idx in page_local_col_info:
                local_ill_ci, local_ill_ncols = page_local_col_info[c_idx]
            else:
                local_ill_ci = c_idx
                local_ill_ncols = rep.n_columns
            crop_rel, _ = _ensure_crop_thumbnail(
                out_dir=out_dir,
                scans_dir=resolved_scans_dir,
                scan_page=r_sp,
                row_index=crop_ri,
                total_rows=page_row_count_by_scan.get(r_sp, max(1, len(tbl.get("rows") or []))),
                col_index=local_ill_ci,
                n_cols=local_ill_ncols,
                kind="gutter",
                crop_cache=crop_cache,
                table_y_bounds=paddle_y_bounds.get(r_sp),
            )
            col_ill_meta = tbl_cols[c_idx] if 0 <= c_idx < len(tbl_cols) else {}
            ill_hdr = " > ".join(
                str(h) for h in (col_ill_meta.get("header_path") or []) if str(h).strip()
            )
            ill_pnum = str(col_ill_meta.get("printed_col_num") or "").strip()
            ill_col_disp = f"{ill_hdr} (#{ill_pnum})" if (ill_hdr and ill_pnum) else (ill_hdr or f"Col {c_idx}")
            gp_ill = " > ".join(str(g) for g in ((r_obj or {}).get("group_path") or []) if str(g).strip())
            pp_ill = (
                printed_page_by_scan.get(r_sp)
                or str((r_obj or {}).get("printed_page") or tbl_default_pp)
            )
            illegible_items.append(
                {
                    "table_id": tid,
                    "table_title": tbl_title_str,
                    "scan_page": r_sp,
                    "printed_page": pp_ill,
                    "group_path": gp_ill,
                    "row_index": r_idx,
                    "col_index": c_idx,
                    "col_header": ill_col_disp,
                    "row_label": str((r_obj or {}).get("row_label") or ""),
                    "row_label_tidy": tidy_label_by_row.get(r_idx, ""),
                    "raw": raw_ill,
                    "crop_relpath": crop_rel,
                    "source_page_url": _resolve_scan_url(
                        r_sp, ia_id, url_by_scan=url_by_scan, item_url=item_url
                    ),
                }
            )

    # Segregated multi-format PaddleOCR secondary verification corpus (release/paddle_ocr/)
    # Run before building review_items so P2 witness-split classification & multi-spread crops use live witness data.
    paddle_bundle = export_paddle_corpus(
        release_dir=out_dir,
        page_records=ordered_records,
        assembled_tables=assembled_tables,
        table_ids=table_ids,
        tidy_rows_full=all_tidy_rows_full,
        ia_id=ia_id,
        volume_meta=meta,
        paddle_dir=resolved_paddle_dir,
        healed_ledger=paddle_2d_healed,
        source_url_by_scan=url_by_scan,
    )

    review_items = _enrich_and_classify_review_items(
        out_dir=out_dir,
        scans_dir=resolved_scans_dir,
        unresolved_failures=unresolved_failures,
        illegible_items=illegible_items,
        paddle_bundle=paddle_bundle,
        page_row_count_by_scan=page_row_count_by_scan,
        paddle_y_bounds=paddle_y_bounds,
        crop_cache=crop_cache,
    )

    # Purge stale per-table CSV/Parquet files and unreferenced crops from earlier exports
    for sub_name, allowed_names in (
        ("csv_diplomatic", expected_dip_names),
        ("csv_tidy", expected_tidy_names),
        ("parquet", expected_pq_names),
    ):
        sub_dir = out_dir / sub_name
        if sub_dir.is_dir():
            for p_cand in sub_dir.iterdir():
                if p_cand.is_file() and p_cand.name not in allowed_names:
                    p_cand.unlink()

    referenced_crops: set[str] = set()
    for er_item in normalized_errata:
        cref = str(er_item.get("crop_image_relpath") or "").strip().lstrip("./")
        if cref:
            referenced_crops.add(cref)
    for r_item in review_items:
        cref = str(r_item.get("crop_relpath") or "").strip().lstrip("./")
        if cref:
            referenced_crops.add(cref)
        for ex_cref in r_item.get("extra_crop_relpaths") or []:
            clean_ex = str(ex_cref or "").strip().lstrip("./")
            if clean_ex:
                referenced_crops.add(clean_ex)
    for tr_item in all_tidy_rows_full:
        cref = str(tr_item.get("crop_provenance_ref") or "").strip().lstrip("./")
        if cref.startswith("crops/"):
            referenced_crops.add(cref)

    crops_root = out_dir / "crops"
    if crops_root.is_dir():
        for p_crop in list(crops_root.rglob("*")):
            if p_crop.is_file():
                rel_crop = p_crop.relative_to(out_dir).as_posix()
                if rel_crop not in referenced_crops:
                    p_crop.unlink()

    # Combined Zstd Parquet
    vol_pq = out_dir / "volume_tidy.parquet"
    tidy_rows_clean = all_tidy_rows_clean
    if all_tidy_frames:
        combined = pa.concat_tables(all_tidy_frames, promote_options="default")
    else:
        combined = pa.Table.from_pylist([], schema=TIDY_ARROW_SCHEMA)
    pq.write_table(combined, vol_pq, compression="zstd")

    # Actionable verification queue CSV & structured indicator definitions/footnotes JSONL
    _write_verification_queue_csv(out_dir, review_items)
    _write_indicator_definitions_jsonl(
        out_dir,
        ordered_records,
        assembled_tables,
        table_ids,
        ia_id,
        url_by_scan=url_by_scan,
        item_url=item_url,
    )

    # Geography crosswalk CSV
    geo_rows = _build_geography_entities(
        assembled_tables, table_ids, ia_id, meta, url_by_scan=url_by_scan
    )
    geo_path = out_dir / "geography_entities.csv"
    with geo_path.open("w", newline="", encoding="utf-8") as f:
        gw = csv.DictWriter(f, fieldnames=GEOGRAPHY_FIELDNAMES)
        gw.writeheader()
        gw.writerows(geo_rows)

    # tables_manifest.json & QA_REPORT.json
    (out_dir / "tables_manifest.json").write_text(
        json.dumps(tables_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    total_cost = round(sum(float(r.get("cost_usd", 0.0) or 0.0) for r in ordered_records), 6)
    band_split_pages = sum(
        1 for r in ordered_records if "tier1b_ember_band_split" in (r.get("tiers_used") or [])
    )
    qwen_pages = sum(
        1 for r in ordered_records if "tier2_qwen4_max_nothink" in (r.get("tiers_used") or [])
    )
    qwen_flash_pages = sum(
        1 for r in ordered_records if "tier2_qwen38_flash" in (r.get("tiers_used") or [])
    )
    flash_pages = sum(
        1 for r in ordered_records if "tier2_gemini_flash" in (r.get("tiers_used") or [])
    )
    hydrogen_pages = sum(
        1 for r in ordered_records if "tier2_gemini_hydrogen" in (r.get("tiers_used") or [])
    )
    helium_pages = sum(
        1 for r in ordered_records if "tier2_gemini_helium" in (r.get("tiers_used") or [])
    )
    backup_pages = sum(
        1
        for r in ordered_records
        if any(
            t in (r.get("tiers_used") or [])
            for t in (
                "tier2_gemini_flash",
                "tier2_gemini_helium",
                "tier2_gemini_hydrogen",
                "tier2_qwen4_max_nothink",
                "tier2_qwen38_flash",
            )
        )
    )
    total_pass = sum(t["checks_passed"] for t in tables_manifest)
    total_fail = sum(t["checks_failed"] for t in tables_manifest)
    overall_pr = None if (total_pass + total_fail == 0) else round(total_pass / (total_pass + total_fail), 4)

    review_tier_counts = {
        "P1_ILLEGIBLE": sum(1 for r in review_items if r.get("priority_tier") == "P1_ILLEGIBLE"),
        "P2_WITNESS_SPLIT_MATH_FAIL": sum(
            1 for r in review_items if r.get("priority_tier") == "P2_WITNESS_SPLIT_MATH_FAIL"
        ),
        "P3_PRINTED_ERRATUM_CANDIDATE": sum(
            1 for r in review_items if r.get("priority_tier") == "P3_PRINTED_ERRATUM_CANDIDATE"
        ),
        "total": len(review_items),
    }

    qa_report: dict[str, Any] = {
        "ia_id": ia_id,
        "page_range": [start_scan, end_scan],
        "pages_processed": len(ordered_records),
        "tables_assembled": len(tables_manifest),
        "band_split_pages": band_split_pages,
        "backup_escalated_pages": backup_pages,
        "flash_escalated_pages": flash_pages,
        "qwen_flash_escalated_pages": qwen_flash_pages,
        "helium_escalated_pages": helium_pages,
        "hydrogen_escalated_pages": hydrogen_pages,
        "qwen_escalated_pages": qwen_pages,
        "confirmed_print_errors": len(normalized_errata),
        "paddle_2d_healed_cells": len(paddle_2d_healed or []),
        "unresolved_discrepancies": len(unresolved_failures),
        "illegible_cells": len(illegible_items),
        "review_tier_counts": review_tier_counts,
        "geography_entities": len(geo_rows),
        "total_math_checks_passed": total_pass,
        "total_math_checks_failed": total_fail,
        "overall_math_pass_rate": overall_pr,
        "total_cost_usd": total_cost,
        "est_cost_per_1k_pages_usd": round((total_cost / max(1, len(ordered_records))) * 1000, 2),
        "spread_warnings": list(spread_warnings or []),
        "page_continuity_warnings": list(page_continuity_warnings or []),
        "cross_table_checks": list(cross_table_checks or []),
        "paddle_corpus": (paddle_bundle or {}).get("summary"),
    }
    (out_dir / "QA_REPORT.json").write_text(
        json.dumps(qa_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    _write_human_review_guide_md(
        out_dir=out_dir,
        volume_meta=meta,
        qa_report=qa_report,
        review_items=review_items,
        total_cells=len(all_tidy_rows_full),
        printed_page_by_scan=printed_page_by_scan,
        page_title_by_scan=page_title_by_scan,
        url_by_scan=url_by_scan,
    )

    # Narrative companion, full Markdown, HTML reader, DuckDB, SQLite FTS5, Stata .dta, Excel .xlsx, HTML QA report
    write_volume_narrative_md(
        out_dir=out_dir,
        ordered_records=ordered_records,
        tables_manifest=tables_manifest,
        ia_id=ia_id,
        volume_meta=meta,
    )
    write_volume_full_md(
        out_dir=out_dir,
        ordered_records=ordered_records,
        assembled_tables=assembled_tables,
        tables_manifest=tables_manifest,
        ia_id=ia_id,
        volume_meta=meta,
    )
    write_volume_reader_html(
        out_dir=out_dir,
        ordered_records=ordered_records,
        assembled_tables=assembled_tables,
        tables_manifest=tables_manifest,
        ia_id=ia_id,
        volume_meta=meta,
        review_items=review_items,
    )
    _write_volume_duckdb(
        out_path=out_dir / "volume.duckdb",
        vol_pq=vol_pq,
        tables_manifest=tables_manifest,
        errata_rows=normalized_errata,
        geo_rows=geo_rows,
        pages_jsonl=pages_jsonl_path,
        paddle_bundle=paddle_bundle,
    )
    _write_volume_sqlite(
        out_path=out_dir / "volume.sqlite",
        tidy_rows=tidy_rows_clean,
        tables_manifest=tables_manifest,
        errata_rows=normalized_errata,
        geo_rows=geo_rows,
        pages_jsonl=pages_jsonl_path,
        paddle_bundle=paddle_bundle,
    )
    _write_volume_stata_dta(
        out_path=out_dir / "volume_tidy.dta",
        tidy_rows_full=all_tidy_rows_full,
        volume_meta=meta,
    )
    _write_volume_excel(
        out_path=out_dir / "volume_tables.xlsx",
        volume_meta=meta,
        qa_report=qa_report,
        tables_manifest=tables_manifest,
        errata_rows=normalized_errata,
        geo_rows=geo_rows,
        table_export_items=table_export_items,
        review_items=review_items,
    )
    _write_verification_report_html(
        out_dir=out_dir,
        volume_meta=meta,
        qa_report=qa_report,
        tables_manifest=tables_manifest,
        errata_rows=normalized_errata,
        unresolved_failures=unresolved_failures,
        illegible_items=illegible_items,
        spread_warnings=list(spread_warnings or []),
        page_continuity_warnings=list(page_continuity_warnings or []),
        cross_table_checks=list(cross_table_checks or []),
        url_by_scan=url_by_scan,
    )

    # Standards metadata packages + release README + final MANIFEST.sha256
    write_citation_cff(
        out_dir=out_dir,
        volume_meta=meta,
        pipeline_version=pipeline_version,
        git_commit=git_commit,
    )
    write_citation_bib(
        out_dir=out_dir,
        volume_meta=meta,
        pipeline_version=pipeline_version,
        git_commit=git_commit,
    )
    write_release_readme(
        out_dir=out_dir,
        volume_meta=meta,
        qa_report=qa_report,
        tables_manifest=tables_manifest,
    )
    write_ddi_codebook_xml(
        out_dir=out_dir,
        volume_meta=meta,
        tables_manifest=tables_manifest,
        tidy_schema_info={"fields": TIDY_SCHEMA_FIELDS},
    )
    extra_resources = [
        {"name": "release-readme", "path": "README.md", "format": "md", "mediatype": "text/markdown"},
        {"name": "human-review-guide", "path": "HUMAN_REVIEW_GUIDE.md", "format": "md", "mediatype": "text/markdown"},
        {"name": "volume-tidy-parquet", "path": "volume_tidy.parquet", "profile": "tabular-data-resource", "format": "parquet", "mediatype": "application/vnd.apache.parquet"},
        {"name": "volume-duckdb", "path": "volume.duckdb", "format": "duckdb", "mediatype": "application/octet-stream"},
        {"name": "volume-sqlite", "path": "volume.sqlite", "format": "sqlite", "mediatype": "application/vnd.sqlite3"},
        {"name": "volume-tidy-stata", "path": "volume_tidy.dta", "format": "dta", "mediatype": "application/x-stata-dta"},
        {"name": "volume-tables-xlsx", "path": "volume_tables.xlsx", "format": "xlsx", "mediatype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        {"name": "pages-jsonl", "path": "pages.jsonl", "format": "jsonl", "mediatype": "application/jsonl"},
        {"name": "volume-narrative-md", "path": "volume_narrative.md", "format": "md", "mediatype": "text/markdown"},
        {"name": "volume-full-md", "path": "volume_full.md", "format": "md", "mediatype": "text/markdown"},
        {"name": "volume-reader-html", "path": "volume_reader.html", "format": "html", "mediatype": "text/html"},
        {"name": "errata-ledger", "path": "errata_ledger.csv", "format": "csv", "mediatype": "text/csv"},
        {"name": "verification-queue", "path": "verification_queue.csv", "format": "csv", "mediatype": "text/csv"},
        {"name": "indicator-definitions", "path": "indicator_definitions.jsonl", "format": "jsonl", "mediatype": "application/jsonl"},
        {"name": "geography-entities", "path": "geography_entities.csv", "format": "csv", "mediatype": "text/csv"},
        {"name": "verification-report-html", "path": "verification_report.html", "format": "html", "mediatype": "text/html"},
        {"name": "volume-metadata", "path": "volume_metadata.json", "format": "json", "mediatype": "application/json"},
        {"name": "tables-manifest", "path": "tables_manifest.json", "format": "json", "mediatype": "application/json"},
        {"name": "qa-report", "path": "QA_REPORT.json", "format": "json", "mediatype": "application/json"},
        {"name": "citation-cff", "path": "CITATION.cff", "format": "yaml", "mediatype": "text/yaml"},
        {"name": "citation-bib", "path": "citation.bib", "format": "bib", "mediatype": "application/x-bibtex"},
        {"name": "ddi-codebook", "path": "ddi_codebook.xml", "format": "xml", "mediatype": "application/xml"},
    ]
    if paddle_bundle is not None:
        extra_resources.extend(
            [
                {"name": "paddle-ocr-readme", "path": "paddle_ocr/README.md", "format": "md", "mediatype": "text/markdown"},
                {"name": "paddle-ocr-pages-jsonl", "path": "paddle_ocr/pages.jsonl", "format": "jsonl", "mediatype": "application/jsonl"},
                {"name": "paddle-ocr-full-md", "path": "paddle_ocr/full_document.md", "format": "md", "mediatype": "text/markdown"},
                {"name": "paddle-ocr-tables-parquet", "path": "paddle_ocr/paddle_tables.parquet", "profile": "tabular-data-resource", "format": "parquet", "mediatype": "application/vnd.apache.parquet"},
                {"name": "paddle-witness-comparison-parquet", "path": "paddle_ocr/witness_comparison.parquet", "profile": "tabular-data-resource", "format": "parquet", "mediatype": "application/vnd.apache.parquet"},
                {"name": "paddle-witness-comparison-csv", "path": "paddle_ocr/witness_comparison.csv", "format": "csv", "mediatype": "text/csv"},
                {"name": "paddle-healed-cells-ledger", "path": "paddle_ocr/healed_cells_ledger.csv", "format": "csv", "mediatype": "text/csv"},
            ]
        )
    write_frictionless_datapackage(
        out_dir=out_dir,
        ia_id=ia_id,
        volume_meta=meta,
        table_resources=table_resources,
        extra_resources=extra_resources,
        qa_report=qa_report,
    )
    write_croissant_jsonld(out_dir=out_dir, volume_meta=meta)
    write_manifest_sha256(out_dir)

    return qa_report
