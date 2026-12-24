"""Wave 2 Partition C tests: atomic stale-file purge, single-pass tidy build,
streaming SQLite Paddle load, >200 Excel sheets, 0-based scan_page=0 support,
structural blank vs explicit nil/unavailable/not-applicable fidelity, witness
token normalization, geography entity cleanup, and tight crop header clamping.
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import openpyxl
import pyarrow as pa
import pyreadstat
import pytest
from PIL import Image

import openindica_census.export as export_mod
import openindica_census.provenance as provenance_mod
from openindica_census.export import (
    TIDY_ARROW_SCHEMA,
    TIDY_FIELDNAMES,
    _build_geography_entities,
    _ensure_crop_thumbnail,
    _write_volume_excel,
    export_volume_release,
)
from openindica_census.paddle_corpus import export_paddle_corpus
from openindica_census.provenance import TIDY_SCHEMA_FIELDS


def _make_scan_jpeg(path: Path, width: int = 800, height: int = 1200) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (width, height), (245, 245, 240))
    im.save(path, format="JPEG", quality=88)


def test_dead_write_paddle_ocr_jsonl_removed_and_schema_updated() -> None:
    """`write_paddle_ocr_jsonl` dead helper is removed and `TIDY_SCHEMA_FIELDS` supports scan_page >= 0 and boolean missingness flags."""
    assert not hasattr(provenance_mod, "write_paddle_ocr_jsonl")

    by_name = {f["name"]: f for f in TIDY_SCHEMA_FIELDS}
    assert by_name["scan_page"]["constraints"]["minimum"] == 0
    assert "is_unavailable" in by_name
    assert by_name["is_unavailable"]["type"] == "boolean"
    assert by_name["is_unavailable"]["constraints"]["required"] is True
    assert "is_not_applicable" in by_name
    assert by_name["is_not_applicable"]["type"] == "boolean"
    assert by_name["is_not_applicable"]["constraints"]["required"] is True

    assert "is_unavailable" in TIDY_FIELDNAMES
    assert "is_not_applicable" in TIDY_FIELDNAMES
    assert TIDY_ARROW_SCHEMA.field("is_unavailable").type == pa.bool_()
    assert TIDY_ARROW_SCHEMA.field("is_not_applicable").type == pa.bool_()


def test_atomic_stale_file_and_orphan_crop_purge_and_single_pass_tidy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-exporting into an existing release dir purges stale CSV/Parquet/Paddle/crop orphans and calls `_build_tidy_rows` once per table."""
    vol_dir = tmp_path / "vol"
    rel_dir = vol_dir / "release"
    scans_dir = vol_dir / "scans"
    paddle_dir = vol_dir / "pages" / "paddle"
    for d in (rel_dir / "csv_diplomatic", rel_dir / "csv_tidy", rel_dir / "parquet", rel_dir / "crops", paddle_dir):
        d.mkdir(parents=True, exist_ok=True)

    _make_scan_jpeg(scans_dir / "n0001.jpg")
    _make_scan_jpeg(scans_dir / "n0002.jpg")

    # Plant stale files from a prior un-stitched run
    (rel_dir / "csv_diplomatic" / "stale_old_t999_n0099.csv").write_text("stale\n", encoding="utf-8")
    (rel_dir / "csv_tidy" / "stale_old_t999_n0099.tidy.csv").write_text("stale\n", encoding="utf-8")
    (rel_dir / "parquet" / "stale_old_t999_n0099.parquet").write_bytes(b"stale")
    (rel_dir / "crops" / "n0099_fail_r12.jpg").write_bytes(b"orphan_crop")
    stale_pad_html = rel_dir / "paddle_ocr" / "tables_html"
    stale_pad_csv = rel_dir / "paddle_ocr" / "tables_csv"
    stale_pad_html.mkdir(parents=True, exist_ok=True)
    stale_pad_csv.mkdir(parents=True, exist_ok=True)
    (stale_pad_html / "n0099_b00.html").write_text("<table></table>", encoding="utf-8")
    (stale_pad_csv / "n0099_b00.csv").write_text("a,b\n", encoding="utf-8")

    cols = [
        {"col_index": 0, "printed_col_num": "1", "header_path": ["Population", "Males"]},
        {"col_index": 1, "printed_col_num": "2", "header_path": ["Population", "Females"]},
        {"col_index": 2, "printed_col_num": "3", "header_path": ["Population", "Total"]},
    ]
    tbl1 = {
        "page_class": "statistical_table_single",
        "table_title": "Table I",
        "printed_page_number": "1",
        "source_scan_pages": [1],
        "columns": cols,
        "rows": [
            # Discrepancy on row 0 triggers one real crop on n0001
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Alpha", "cells": ["10", "15", "20"]},
        ],
        "footnotes": [],
    }
    tbl2 = {
        "page_class": "statistical_table_single",
        "table_title": "Table II",
        "printed_page_number": "2",
        "source_scan_pages": [2],
        "columns": cols,
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Beta", "cells": ["10", "15", "25"]},
        ],
        "footnotes": [],
    }
    records = [
        {"scan_page": 1, "extraction": tbl1, "cost_usd": 0.0},
        {"scan_page": 2, "extraction": tbl2, "cost_usd": 0.0},
    ]
    (paddle_dir / "n0001.paddle.json").write_text(
        json.dumps(
            {
                "model": "PaddleOCR-VL-1.8",
                "image_size": [800, 1200],
                "blocks": [{"block_label": "table", "block_bbox": [50, 180, 750, 900], "block_content": "<table><tr><th>Unit</th><th>Males</th><th>Females</th><th>Total</th></tr><tr><td>Alpha</td><td>10</td><td>15</td><td>20</td></tr></table>"}],
                "table_blocks": [{"block_label": "table", "block_bbox": [50, 180, 750, 900], "block_content": "<table><tr><th>Unit</th><th>Males</th><th>Females</th><th>Total</th></tr><tr><td>Alpha</td><td>10</td><td>15</td><td>20</td></tr></table>"}],
                "markdown_text": "Alpha",
            }
        ),
        encoding="utf-8",
    )

    real_build_tidy = export_mod._build_tidy_rows
    call_count = 0

    def spy_build_tidy(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        nonlocal call_count
        call_count += 1
        return real_build_tidy(*args, **kwargs)

    monkeypatch.setattr(export_mod, "_build_tidy_rows", spy_build_tidy)

    qa = export_volume_release(
        ia_id="purge_test",
        ordered_records=records,
        assembled_tables=[tbl1, tbl2],
        out_dir=rel_dir,
        scans_dir=scans_dir,
        paddle_dir=paddle_dir,
    )
    assert qa["tables_assembled"] == 2
    assert call_count == 2, f"Expected _build_tidy_rows once per table (2), got {call_count}"

    assert not (rel_dir / "csv_diplomatic" / "stale_old_t999_n0099.csv").exists()
    assert not (rel_dir / "csv_tidy" / "stale_old_t999_n0099.tidy.csv").exists()
    assert not (rel_dir / "parquet" / "stale_old_t999_n0099.parquet").exists()
    assert not (rel_dir / "crops" / "n0099_fail_r12.jpg").exists()
    assert not (stale_pad_html / "n0099_b00.html").exists()
    assert not (stale_pad_csv / "n0099_b00.csv").exists()
    assert (rel_dir / "crops" / "n0001_fail_r0.jpg").is_file()

    # Now re-export with ONLY tbl2 (0 discrepancies -> 0 referenced crops, 1 table)
    call_count = 0
    qa2 = export_volume_release(
        ia_id="purge_test",
        ordered_records=[records[1]],
        assembled_tables=[tbl2],
        out_dir=rel_dir,
        scans_dir=scans_dir,
        paddle_dir=paddle_dir,
    )
    assert qa2["tables_assembled"] == 1
    assert call_count == 1
    assert [p.name for p in (rel_dir / "csv_diplomatic").glob("*.csv")] == ["purge_test_t001_n0002.csv"]
    assert [p.name for p in (rel_dir / "csv_tidy").glob("*.csv")] == ["purge_test_t001_n0002.tidy.csv"]
    assert [p.name for p in (rel_dir / "parquet").glob("*.parquet")] == ["purge_test_t001_n0002.parquet"]
    assert list((rel_dir / "crops").rglob("*.jpg")) == []
    assert not (rel_dir / "paddle_ocr").exists()

    # MANIFEST.sha256 matches every remaining file 1-to-1
    manifest_entries: dict[str, str] = {}
    for line in (rel_dir / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, relp = line.split("  ", 1)
            manifest_entries[relp] = digest
    actual_files = {
        p.relative_to(rel_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in rel_dir.rglob("*")
        if p.is_file() and p.name != "MANIFEST.sha256"
    }
    assert manifest_entries == actual_files


def test_streaming_sqlite_paddle_and_zero_based_scan_page_and_witness_norm(
    tmp_path: Path,
) -> None:
    """`scan_page=0` works end-to-end; `paddle_bundle` frees cell lists; witness normalizes `∞`/`$\\infty$` & `1–2`/`1-2` with 0-based `col_index`."""
    vol_dir = tmp_path / "vol0"
    rel_dir = vol_dir / "release"
    scans_dir = vol_dir / "scans"
    paddle_dir = vol_dir / "pages" / "paddle"
    paddle_dir.mkdir(parents=True, exist_ok=True)
    _make_scan_jpeg(scans_dir / "n0000.jpg")

    pdf_url = "https://censusindia.gov.in/nada/index.php/catalog/9999"
    # Intentionally supply 1-based col_index in raw dict to verify 0-based canonicalization in export + witness
    tbl0 = {
        "page_class": "statistical_table_single",
        "table_title": "District Primary Census Abstract",
        "printed_page_number": "iv",
        "source_scan_pages": [0],
        "columns": [
            {"col_index": 1, "printed_col_num": "1", "header_path": ["Class Range"]},
            {"col_index": 2, "printed_col_num": "2", "header_path": ["Growth Ratio"]},
            {"col_index": 3, "printed_col_num": "3", "header_path": ["Persons"]},
        ],
        "rows": [
            {
                "row_index": 0,
                "row_type": "data",
                "source_scan_page": 0,
                "group_path": [],
                "row_label": "Chittoor",
                "cells": ["1\u20132", "\u221e", "450"],
            }
        ],
        "footnotes": ["* Flyleaf footnote on scan 0."],
    }
    rec0 = {
        "scan_page": 0,
        "source_page_url": f"{pdf_url}#page=0",
        "extraction": {
            **tbl0,
            "prose_text": "Explanatory note on scan zero.",
        },
        "cost_usd": 0.0,
    }
    html_p0 = (
        "<table><tr><th>District</th><th>Class Range</th><th>Growth Ratio</th><th>Persons</th></tr>"
        "<tr><td>Chittoor</td><td>1-2</td><td>$\\infty$</td><td>450</td></tr></table>"
    )
    (paddle_dir / "n0000.paddle.json").write_text(
        json.dumps(
            {
                "model": "PaddleOCR-VL-1.8",
                "image_size": [800, 1200],
                "blocks": [{"block_label": "table", "block_bbox": [40, 150, 760, 800], "block_content": html_p0}],
                "table_blocks": [{"block_label": "table", "block_bbox": [40, 150, 760, 800], "block_content": html_p0}],
                "markdown_text": html_p0,
            }
        ),
        encoding="utf-8",
    )

    vol_meta = {
        "doc_id": "zero_scan_vol",
        "bibliographic": {"title": "Census 1991 Zero Scan Test"},
        "source": {"repository": "Census Digital Library", "identifier": "zero_scan_vol", "item_url": pdf_url},
    }

    qa = export_volume_release(
        ia_id="zero_scan_vol",
        ordered_records=[rec0],
        assembled_tables=[tbl0],
        out_dir=rel_dir,
        volume_meta=vol_meta,
        scans_dir=scans_dir,
        paddle_dir=paddle_dir,
    )

    # Witness normalization: '1–2' vs '1-2' and '∞' vs '$\\infty$' must agree (0 digit_disagreements!)
    p_summary = qa["paddle_corpus"]
    assert p_summary["primary_cells_compared"] == 3
    assert p_summary["cells_agreeing"] == 3
    assert p_summary["digit_disagreements"] == 0
    assert p_summary["comparable_agreement_rate"] == 1.0

    # Verify export_paddle_corpus does NOT retain large in-memory row lists
    pb = export_paddle_corpus(
        release_dir=rel_dir,
        page_records=[rec0],
        assembled_tables=[tbl0],
        table_ids=["zero_scan_vol_t001_n0000"],
        tidy_rows_full=[],
        ia_id="zero_scan_vol",
        volume_meta=vol_meta,
        paddle_dir=paddle_dir,
    )
    assert pb is not None
    assert "table_cell_rows" not in pb
    assert "comparison_rows" not in pb

    # Verify scan_page == 0 across SQLite, DuckDB, geography_entities.csv, indicator_definitions.jsonl, and narrative
    scon = sqlite3.connect(rel_dir / "volume.sqlite")
    try:
        cell_rows = scon.execute(
            "SELECT scan_page, col_index, raw_text, is_not_applicable, source_page_url FROM census_cells ORDER BY col_index"
        ).fetchall()
        assert cell_rows == [
            (0, 0, "1\u20132", 0, f"{pdf_url}#page=0"),
            (0, 1, "\u221e", 1, f"{pdf_url}#page=0"),
            (0, 2, "450", 0, f"{pdf_url}#page=0"),
        ]
        comp_sq = scon.execute(
            "SELECT scan_page, col_index, comparison_status FROM paddle_witness_comparison ORDER BY col_index"
        ).fetchall()
        assert comp_sq == [
            (0, 0, "numeric_match"),
            (0, 1, "numeric_match"),
            (0, 2, "exact_match"),
        ]
        pt_cnt = scon.execute("SELECT COUNT(*) FROM paddle_tables WHERE scan_page = 0").fetchone()[0]
        assert pt_cnt == 3
    finally:
        scon.close()

    geo_rows = list(csv.DictReader((rel_dir / "geography_entities.csv").open(encoding="utf-8")))
    assert len(geo_rows) == 1
    assert geo_rows[0]["scan_pages"] == "0"
    assert geo_rows[0]["source_page_urls"] == f"{pdf_url}#page=0"

    ind_entries = [
        json.loads(line)
        for line in (rel_dir / "indicator_definitions.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(ind_entries) == 2
    for ie in ind_entries:
        assert ie["scan_page"] == 0
        assert ie["source_page_url"] == f"{pdf_url}#page=0"

    narr_txt = (rel_dir / "volume_narrative.md").read_text(encoding="utf-8")
    assert "n0000" in narr_txt
    assert f"{pdf_url}#page=0" in narr_txt


def test_blank_cell_vs_explicit_nil_and_missingness_booleans_across_stores(
    tmp_path: Path,
) -> None:
    """Structural blank `""` has `value_numeric=None, is_nil=False`, whereas explicit nil/N.A./N.App. preserve exact flags across Parquet/DuckDB/SQLite/Stata."""
    rel_dir = tmp_path / "rel_missing"
    tokens = ["", "..", "\u2014", "Nil", "0", "N.A.", "N.App.", "[illegible]", "[spanned]"]
    tbl = {
        "page_class": "statistical_table_single",
        "table_title": "Missingness Semantics Matrix",
        "printed_page_number": "10",
        "source_scan_pages": [5],
        "columns": [
            {"col_index": i, "printed_col_num": str(i + 1), "header_path": [f"Col_{i}"]}
            for i in range(len(tokens))
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Poona", "cells": tokens}
        ],
        "footnotes": [],
    }
    rec = {"scan_page": 5, "extraction": tbl, "cost_usd": 0.0}
    export_volume_release(
        ia_id="missing_test",
        ordered_records=[rec],
        assembled_tables=[tbl],
        out_dir=rel_dir,
    )

    dcon = duckdb.connect(str(rel_dir / "volume.duckdb"), read_only=True)
    try:
        rows = dcon.execute(
            """
            SELECT col_index, raw_text, value_numeric, is_nil, is_illegible, is_straddled,
                   is_unavailable, is_not_applicable
            FROM census_cells
            ORDER BY col_index
            """
        ).fetchall()
    finally:
        dcon.close()

    by_raw = {r[1]: r for r in rows}
    # Structural empty string "": value_numeric is None, is_nil is False!
    assert by_raw[""][2] is None and by_raw[""][3] is False and by_raw[""][6] is False and by_raw[""][7] is False
    # Explicit printed nil leaders "..", "—", "Nil": value_numeric == 0.0, is_nil is True!
    for nil_tok in ("..", "\u2014", "Nil"):
        assert by_raw[nil_tok][2] == 0.0 and by_raw[nil_tok][3] is True
    # Explicit digit "0": value_numeric == 0.0
    assert by_raw["0"][2] == 0.0
    # Unavailable "N.A.": value_numeric is None, is_unavailable is True
    assert by_raw["N.A."][2] is None and by_raw["N.A."][6] is True and by_raw["N.A."][3] is False
    # Not applicable "N.App.": value_numeric is None, is_not_applicable is True
    assert by_raw["N.App."][2] is None and by_raw["N.App."][7] is True and by_raw["N.App."][3] is False
    # Illegible & spanned
    assert by_raw["[illegible]"][2] is None and by_raw["[illegible]"][4] is True
    assert by_raw["[spanned]"][2] is None and by_raw["[spanned]"][5] is True

    # SQLite parity
    scon = sqlite3.connect(rel_dir / "volume.sqlite")
    try:
        sq_blank = scon.execute(
            "SELECT value_numeric, is_nil, is_unavailable, is_not_applicable FROM census_cells WHERE col_index = 0"
        ).fetchone()
        assert sq_blank == (None, 0, 0, 0)
        sq_na = scon.execute(
            "SELECT value_numeric, is_nil, is_unavailable, is_not_applicable FROM census_cells WHERE raw_text = 'N.A.'"
        ).fetchone()
        assert sq_na == (None, 0, 1, 0)
        sq_napp = scon.execute(
            "SELECT value_numeric, is_nil, is_unavailable, is_not_applicable FROM census_cells WHERE raw_text = 'N.App.'"
        ).fetchone()
        assert sq_napp == (None, 0, 0, 1)
    finally:
        scon.close()

    # Stata .dta extended missing codes: "" -> system missing (NaN/None), ".." -> "a", "N.A." -> "d", "N.App." -> "e"
    df_dta, _ = pyreadstat.read_dta(str(rel_dir / "volume_tidy.dta"), user_missing=True)
    import pandas as pd

    assert pd.isna(df_dta.loc[0, "value_numeric"])
    assert df_dta.loc[1, "value_numeric"] == "a"
    assert df_dta.loc[2, "value_numeric"] == "a"
    assert df_dta.loc[3, "value_numeric"] == "a"
    assert df_dta.loc[4, "value_numeric"] == 0.0
    assert df_dta.loc[5, "value_numeric"] == "d"
    assert df_dta.loc[6, "value_numeric"] == "e"
    assert df_dta.loc[7, "value_numeric"] == "b"
    assert df_dta.loc[8, "value_numeric"] == "c"
    assert int(df_dta.loc[5, "is_unavailable"]) == 1
    assert int(df_dta.loc[6, "is_not_applicable"]) == 1


def test_excel_sheet_cap_supports_over_200_tables(tmp_path: Path) -> None:
    """`_write_volume_excel` defaults to `max_table_sheets=500` so >200-table volumes do not silently drop tables 201+."""
    xlsx_path = tmp_path / "big_vol.xlsx"
    n_tables = 205
    manifests: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    for i in range(1, n_tables + 1):
        tid = f"vol1872_t{i:03d}_n{i:04d}"
        tbl = {
            "table_title": f"Table {i}",
            "printed_page_number": str(i),
            "source_scan_pages": [i],
            "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Persons"]}],
            "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Unit", "cells": ["10"]}],
        }
        m_entry = {
            "table_id": tid,
            "table_title": f"Table {i}",
            "printed_pages": str(i),
            "scan_pages": [i],
            "columns": 1,
            "rows": 1,
            "checks_passed": 0,
            "checks_failed": 0,
            "pass_rate": None,
            "status": "unchecked",
            "illegible_count": 0,
            "tidy_row_count": 1,
            "source_url": f"https://archive.org/details/vol1872/page/n{i}",
        }
        manifests.append(m_entry)
        items.append(
            {
                "table_id": tid,
                "table": tbl,
                "manifest_entry": m_entry,
                "tidy_rows_full": [
                    {"row_index": 0, "col_index": 0, "verification_status": "unchecked"}
                ],
            }
        )

    _write_volume_excel(
        out_path=xlsx_path,
        volume_meta={"bibliographic": {"title": "339-Table Scale Test"}, "source": {}},
        qa_report={"ia_id": "vol1872", "pages_processed": n_tables, "tables_assembled": n_tables},
        tables_manifest=manifests,
        errata_rows=[],
        geo_rows=[],
        table_export_items=items,
    )
    wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    try:
        # 3 summary sheets (Overview_QA, Errata_Ledger, Geography_Crosswalk) + all 205 table sheets = 208
        assert len(wb.sheetnames) == 3 + n_tables
    finally:
        wb.close()


def test_geography_entities_strips_pca_sectors_and_skips_non_geographic_rows() -> None:
    """`_build_geography_entities` strips trailing T/R/U/Total/Rural/Urban suffixes and skips bare sectors, livelihood classes, Do.*, and age bands."""
    tbl = {
        "table_title": "Union Primary Census Abstract",
        "source_scan_pages": [58],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Andhra Pradesh"], "row_label": "9. Chittoor . . T", "cells": ["100"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Andhra Pradesh"], "row_label": "R", "cells": ["80"]},
            {"row_index": 2, "row_type": "data", "group_path": ["Andhra Pradesh"], "row_label": "U", "cells": ["20"]},
            {"row_index": 3, "row_type": "data", "group_path": ["Andhra Pradesh"], "row_label": "Guntur (M) . . U", "cells": ["50"]},
            {"row_index": 4, "row_type": "data", "group_path": ["Andhra Pradesh"], "row_label": "(a) Vijayawada (M) U", "cells": ["60"]},
            {"row_index": 5, "row_type": "data", "group_path": ["Punjab"], "row_label": "Sangrur District Total", "cells": ["90"]},
            {"row_index": 6, "row_type": "data", "group_path": ["Punjab"], "row_label": "Sangrur District Rural", "cells": ["70"]},
            {"row_index": 7, "row_type": "data", "group_path": ["Punjab"], "row_label": "Sangrur District Urban", "cells": ["20"]},
            {"row_index": 8, "row_type": "data", "group_path": ["Tamil Nadu"], "row_label": "Madras U.A.", "cells": ["500"]},
            {"row_index": 9, "row_type": "data", "group_path": ["Gujarat"], "row_label": "Dohad", "cells": ["30"]},
            # Non-geographic rows that MUST be excluded:
            {"row_index": 10, "row_type": "data", "group_path": [], "row_label": "T", "cells": ["10"]},
            {"row_index": 11, "row_type": "data", "group_path": [], "row_label": "Rural", "cells": ["10"]},
            {"row_index": 12, "row_type": "data", "group_path": [], "row_label": "Urban", "cells": ["10"]},
            {"row_index": 13, "row_type": "data", "group_path": [], "row_label": "LIVELIHOOD CLASS I", "cells": ["10"]},
            {"row_index": 14, "row_type": "section_header", "group_path": [], "row_label": "Reset Prefix", "cells": []},
            {"row_index": 15, "row_type": "data", "group_path": [], "row_label": "Do. II", "cells": ["10"]},
            {"row_index": 16, "row_type": "data", "group_path": [], "row_label": "Do, IV", "cells": ["10"]},
            {"row_index": 17, "row_type": "data", "group_path": [], "row_label": "Under 1 year", "cells": ["10"]},
            {"row_index": 18, "row_type": "data", "group_path": [], "row_label": "15\u201319", "cells": ["10"]},
            {"row_index": 19, "row_type": "data", "group_path": [], "row_label": "Above 60", "cells": ["10"]},
            {"row_index": 20, "row_type": "data", "group_path": [], "row_label": "Age not stated", "cells": ["10"]},
        ],
    }
    geos = _build_geography_entities(
        assembled_tables=[tbl],
        table_ids=["t001"],
        ia_id="pca_geo_test",
        volume_meta={"bibliographic": {"title": "Census of India 1971"}, "source": {}},
    )
    labels = {g["row_label_canonical"] for g in geos}
    assert labels == {
        "Andhra Pradesh",
        "9. Chittoor",
        "Guntur (M)",
        "(a) Vijayawada (M)",
        "Sangrur District",
        "Madras U.A",
        "Dohad",
    } or labels == {
        "Andhra Pradesh",
        "9. Chittoor",
        "Guntur (M)",
        "(a) Vijayawada (M)",
        "Sangrur District",
        "Madras U.A.",
        "Dohad",
    }


def test_multispread_provenance_witness_crops_geo_promotion_and_blank_status(
    tmp_path: Path,
) -> None:
    """Regression suite for Wave-3 verifier findings (#23 Defects 1, 2, 3, 4):
    1. 3-spread horizontally chained table preserves exact per-(spread_slot, spread_half) `scan_page`
       across `census_cells`, `paddle_witness_comparison` (all 6 pages compared at 100% agreement),
       `heal_tables_with_2d_paddle_witness` (2D heal on Spread 3 recto n0059), and failure/illegible crops
       (`n0057_fail_*.jpg` and `n0058_gutter_*.jpg`, never misrouted to Spread 1 `n0054`).
    2. `_build_geography_entities` promotes `group_path[-1]` when `row_label` is bare `T/R/U/Total/Rural/Urban`
       (`1981 PCA` / `1991 Religion`), strips `' U'` after `'Divn.'`, and protects `'N. S. T.'`.
    3. `_build_tidy_rows` resets `prev_prefix` across outer `group_path` changes, passes `row_type`, and handles
       `1872` sex-brace / blank-brace ditto continuations cleanly.
    4. Structural blank `""` cells never receive `verification_status == 'verified_exact'`.
    """
    from openindica_census.paddle_corpus import heal_tables_with_2d_paddle_witness
    from openindica_census.reconcile import CheckResult, ReconciliationReport
    from openindica_census.stitch import (
        stitch_facing_spread,
        stitch_horizontal_spread_chain,
    )

    vol_dir = tmp_path / "ms_vol"
    rel_dir = vol_dir / "release"
    scans_dir = vol_dir / "scans"
    paddle_dir = vol_dir / "pages" / "paddle"
    paddle_dir.mkdir(parents=True, exist_ok=True)
    for sp in range(54, 60):
        _make_scan_jpeg(scans_dir / f"n{sp:04d}.jpg")

    def _make_half(
        sp: int,
        half: str,
        pnum_start: int,
        cat_name: str,
        rows_cells: list[tuple[str, str, list[str]]],
    ) -> dict[str, Any]:
        is_verso = half == "verso"
        cols: list[dict[str, Any]] = []
        if is_verso:
            cols.append({"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]})
        for off, sub in enumerate(("Persons", "Males", "Females")):
            cols.append(
                {
                    "col_index": len(cols),
                    "printed_col_num": str(pnum_start + off),
                    "header_path": [cat_name, sub],
                }
            )
        rows = []
        for ri, (lbl, tru, nums) in enumerate(rows_cells):
            rows.append(
                {
                    "row_index": ri,
                    "row_type": "total" if tru == "T" else "data",
                    "source_scan_page": sp,
                    "group_path": ["1 Andhra Pradesh"],
                    "row_label": lbl if is_verso else "",
                    "cells": ([tru, *nums] if is_verso else nums),
                }
            )
        return {
            "page_class": f"statistical_table_spread_{half}",
            "is_facing_spread_half": half,
            "table_title": "UNION PRIMARY CENSUS ABSTRACT",
            "printed_page_number": str(sp),
            "source_scan_pages": [sp],
            "columns": cols,
            "rows": rows,
            "footnotes": [],
        }

    # Build 3 facing spreads (pages 54..59):
    # - Spread 1 (54, 55): Total Pop (3..5), Scheduled Castes (6..8)
    # - Spread 2 (56, 57): Scheduled Tribes (9..11), Literates (12..14) -> intentional unhealed fail on n0057 row 1 ('25' vs '20')
    # - Spread 3 (58, 59): Cultivators (15..17) -> [illegible] on n0058 row 2, Agri Labourers (18..20) -> 2D healable slip on n0059 row 1 ('19' -> '15')
    p54 = _make_half(54, "verso", 3, "Total Population", [("(i) Hyderabad Divn. T", "T", ["100", "60", "40"]), ("R", "R", ["70", "40", "30"]), ("U", "U", ["30", "20", "10"])])
    p55 = _make_half(55, "recto", 6, "Scheduled Castes", [("", "T", ["50", "30", "20"]), ("", "R", ["35", "20", "15"]), ("", "U", ["15", "10", "5"])])
    p56 = _make_half(56, "verso", 9, "Scheduled Tribes", [("(i) Hyderabad Divn. T", "T", ["20", "12", "8"]), ("R", "R", ["14", "8", "6"]), ("U", "U", ["6", "4", "2"])])
    p57 = _make_half(57, "recto", 12, "Literates", [("", "T", ["40", "25", "15"]), ("", "R", ["25", "15", "15"]), ("", "U", ["15", "10", "5"])])
    p58 = _make_half(58, "verso", 15, "Cultivators", [("(i) Hyderabad Divn. T", "T", ["30", "18", "12"]), ("R", "R", ["20", "12", "8"]), ("U", "U", ["[illegible]", "6", "4"])])
    p59 = _make_half(59, "recto", 18, "Agricultural Labourers", [("", "T", ["40", "24", "16"]), ("", "R", ["25", "19", "10"]), ("", "U", ["15", "9", "6"])])

    sp1, _ = stitch_facing_spread(p54, p55)
    sp2, _ = stitch_facing_spread(p56, p57)
    sp3, _ = stitch_facing_spread(p58, p59)
    chained, _ = stitch_horizontal_spread_chain([sp1, sp2, sp3])
    assert len(chained) == 1

    # Write matching per-page Paddle sidecars (right-hand stub on recto pages 55, 57, 59; true '15' on n0059 row 1!)
    paddle_specs = [
        (54, True, [["(i) Hyderabad Divn. T", "T", "100", "60", "40"], ["R", "R", "70", "40", "30"], ["U", "U", "30", "20", "10"]]),
        (55, False, [["50", "30", "20", "T", "Hyderabad Divn."], ["35", "20", "15", "R", ""], ["15", "10", "5", "U", ""]]),
        (56, True, [["(i) Hyderabad Divn. T", "T", "20", "12", "8"], ["R", "R", "14", "8", "6"], ["U", "U", "6", "4", "2"]]),
        (57, False, [["40", "25", "15", "T", "Hyderabad Divn."], ["25", "15", "15", "R", ""], ["15", "10", "5", "U", ""]]),
        (58, True, [["(i) Hyderabad Divn. T", "T", "30", "18", "12"], ["R", "R", "20", "12", "8"], ["U", "U", "10", "6", "4"]]),
        (59, False, [["40", "24", "16", "T", "Hyderabad Divn."], ["25", "15", "10", "R", ""], ["15", "9", "6", "U", ""]]),
    ]
    for sp, is_v, body_rows in paddle_specs:
        hdr = (
            "<tr><th>Unit</th><th>T/R/U</th><th>P</th><th>M</th><th>F</th></tr>"
            if is_v
            else "<tr><th>P</th><th>M</th><th>F</th><th>T/R/U</th><th>Unit</th></tr>"
        )
        trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in br) + "</tr>" for br in body_rows)
        html_s = f"<table>{hdr}{trs}</table>"
        (paddle_dir / f"n{sp:04d}.paddle.json").write_text(
            json.dumps(
                {
                    "model": "PaddleOCR-VL-1.8",
                    "image_size": [800, 1200],
                    "blocks": [{"block_label": "table", "block_bbox": [40, 160, 760, 960], "block_content": html_s}],
                    "table_blocks": [{"block_label": "table", "block_bbox": [40, 160, 760, 960], "block_content": html_s}],
                    "markdown_text": html_s,
                }
            ),
            encoding="utf-8",
        )

    # 2D Paddle witness heal MUST heal Spread 3 recto (n0059) row 1 ('19' -> '15')!
    healed = heal_tables_with_2d_paddle_witness(chained, paddle_dir)
    assert len(healed) == 1
    assert healed[0]["scan_page"] == 59
    assert healed[0]["old_raw"] == "19" and healed[0]["healed_raw"] == "15"

    records = [
        {"scan_page": sp, "extraction": half_tbl, "cost_usd": 0.0}
        for sp, half_tbl in ((54, p54), (55, p55), (56, p56), (57, p57), (58, p58), (59, p59))
    ]
    qa = export_volume_release(
        ia_id="ms1971",
        ordered_records=records,
        assembled_tables=chained,
        out_dir=rel_dir,
        scans_dir=scans_dir,
        paddle_dir=paddle_dir,
        paddle_2d_healed=healed,
    )
    # Every single one of the 6 pages (54..59) must appear in census_cells AND paddle_witness_comparison!
    dcon = duckdb.connect(str(rel_dir / "volume.duckdb"), read_only=True)
    try:
        cell_sps = {r[0] for r in dcon.execute("SELECT DISTINCT scan_page FROM census_cells").fetchall()}
        assert cell_sps == {54, 55, 56, 57, 58, 59}
        comp_by_sp = dict(
            dcon.execute(
                "SELECT scan_page, COUNT(*) FROM paddle_witness_comparison WHERE comparison_status IN ('exact_match', 'numeric_match') GROUP BY 1"
            ).fetchall()
        )
        assert set(comp_by_sp.keys()) == {54, 55, 56, 57, 58, 59}
        assert qa["paddle_corpus"]["comparable_agreement_rate"] >= 0.95
    finally:
        dcon.close()

    # Crops for Spread 2 recto fail (n0057) and Spread 3 verso [illegible] (n0058) must route to n0057 & n0058!
    vq = list(csv.DictReader((rel_dir / "verification_queue.csv").open(encoding="utf-8")))
    fail_crops = {r["crop_relpath"] for r in vq if r["item_type"] == "math_discrepancy"}
    ill_crops = {r["crop_relpath"] for r in vq if r["item_type"] == "illegible_cell"}
    assert any("n0057_fail_" in c for c in fail_crops), f"Expected n0057 crop, got {fail_crops}"
    assert any("n0058_gutter_" in c for c in ill_crops), f"Expected n0058 crop, got {ill_crops}"

    # Geography entities: '1 Andhra Pradesh' promoted from group_path on R/U rows, '(i) Hyderabad Divn. T' stripped to '(i) Hyderabad Divn'
    geo_rows = list(csv.DictReader((rel_dir / "geography_entities.csv").open(encoding="utf-8")))
    geo_names = {g["row_label_canonical"] for g in geo_rows}
    assert "1 Andhra Pradesh" in geo_names
    assert "(i) Hyderabad Divn" in geo_names

    # Pure 1981-PCA-style group_path promotion + 'N. S. T.' single-initial preservation
    pca81_tbl = {
        "table_title": "PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [82],
        "rows": [
            {"row_index": 0, "row_type": "total", "group_path": ["INDIA"], "row_label": "Total", "cells": ["100"]},
            {"row_index": 1, "row_type": "data", "group_path": ["INDIA"], "row_label": "Rural", "cells": ["80"]},
            {"row_index": 2, "row_type": "data", "group_path": ["INDIA"], "row_label": "Urban", "cells": ["20"]},
            {"row_index": 3, "row_type": "data", "group_path": ["31 Pondicherry"], "row_label": "Total", "cells": ["10"]},
            {"row_index": 4, "row_type": "data", "group_path": ["31 Pondicherry"], "row_label": "N. S. T.", "cells": ["5"]},
        ],
    }
    geos81 = _build_geography_entities([pca81_tbl], ["t81"], "pca81", {"bibliographic": {"title": "Census 1981"}, "source": {}})
    assert {g["row_label_canonical"] for g in geos81} == {"INDIA", "31 Pondicherry", "N. S. T"} or {
        g["row_label_canonical"] for g in geos81
    } == {"INDIA", "31 Pondicherry", "N. S. T."}

    # Defect 3 & 4: 1872 sex-brace / blank-brace dittos + outer group_path reset + blank cell never verified_exact
    ditto_tbl = {
        "table_title": "1872 Towns",
        "source_scan_pages": [53],
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Remarks"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Ahmedabad"], "row_label": "1. Ahmedabad City { Males ..", "cells": ["10", ""]},
            {"row_index": 1, "row_type": "data", "group_path": ["Ahmedabad"], "row_label": "{ Females", "cells": ["8", ""]},
            {"row_index": 2, "row_type": "data", "group_path": ["Ahmedabad"], "row_label": "Do. Cantonment* { Males ..", "cells": ["5", ""]},
            {"row_index": 3, "row_type": "data", "group_path": ["Ahmedabad"], "row_label": "", "cells": ["4", ""]},
            {"row_index": 4, "row_type": "data", "group_path": ["Ahmedabad"], "row_label": "Do. Town", "cells": ["3", ""]},
            {"row_index": 5, "row_type": "data", "group_path": ["Hyderabad"], "row_label": "Do. Orphan", "cells": ["2", ""]},
            {"row_index": 6, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["32", ""]},
        ],
    }
    # Deliberately mark col 1 (blank Remarks) in checked_coords via a synthetic check to prove _build_tidy_rows blocks verified_exact on blanks
    syn_rep = ReconciliationReport(
        n_columns=2,
        n_rows=7,
        width_mismatches=[],
        illegible_cells=[],
        checks=[
            CheckResult(rule="vertical_col_sum", status="pass", row_index=6, col_indices=[0], row_indices=[0, 1, 2, 3, 4, 5, 6]),
            CheckResult(rule="vertical_col_sum", status="pass", row_index=6, col_indices=[1], row_indices=[0, 1, 2, 3, 4, 5, 6]),
        ],
    )
    trows = export_mod._build_tidy_rows(ditto_tbl, syn_rep, "t1872", "https://archive.org/details/b1872/page/n53")
    by_rc = {(r["row_index"], r["col_index"]): r for r in trows}
    assert by_rc[(2, 0)]["row_label_tidy"] == "1. Ahmedabad, Cantonment* { Males .."
    assert by_rc[(4, 0)]["row_label_tidy"] == "1. Ahmedabad, Town"
    # Outer group_path switched from Ahmedabad -> Hyderabad, so 'Do. Orphan' did NOT inherit '1. Ahmedabad'!
    assert by_rc[(5, 0)]["row_label_tidy"] == "Do. Orphan"
    # Col 0 ('10') is verified_exact, whereas Col 1 (structural blank '') is NEVER verified_exact!
    assert by_rc[(0, 0)]["verification_status"] == "verified_exact"
    assert all(by_rc[(ri, 1)]["verification_status"] == "unchecked" for ri in range(7))

    # Inner-taluka group_path change within same collectorate ('Khandesh') preserves 'Kusba' ditto (#30 Defect 2),
    # while 'Carried forward' / 'Brought forward' are excluded from geography_entities.
    khandesh_tbl = {
        "table_title": "Khandesh Towns",
        "source_scan_pages": [297],
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Persons"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Khandesh", "1. Dhúlia"], "row_label": "Kusba, Dhúlia", "cells": ["100"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Khandesh", "2. Amalner"], "row_label": ",, Amalner......", "cells": ["80"]},
            {"row_index": 2, "row_type": "data", "group_path": ["Khandesh"], "row_label": "Carried forward", "cells": ["180"]},
            {"row_index": 3, "row_type": "data", "group_path": ["Khandesh"], "row_label": "Brought forward", "cells": ["180"]},
            {"row_index": 4, "row_type": "data", "group_path": ["Poona", "1. Haveli"], "row_label": ",, CrossCollectorate", "cells": ["50"]},
        ],
    }
    kh_tidy = export_mod._build_tidy_rows(
        khandesh_tbl,
        ReconciliationReport(n_columns=1, n_rows=5, width_mismatches=[], illegible_cells=[], checks=[]),
        "t125",
        "https://archive.org/details/b1872/page/n297",
    )
    assert kh_tidy[1]["row_label_tidy"] == "Kusba, Amalner......"
    assert kh_tidy[4]["row_label_tidy"] == ",, CrossCollectorate"
    kh_geos = _build_geography_entities(
        [khandesh_tbl], ["t125"], "b1872", {"bibliographic": {"title": "Census of the Bombay Presidency 1872"}, "source": {}}
    )
    kh_geo_names = {g["row_label_canonical"] for g in kh_geos}
    assert "Kusba, Amalner" in kh_geo_names
    assert "Carried forward" not in kh_geo_names
    assert "Brought forward" not in kh_geo_names


def test_crop_thumbnail_header_clamping_excludes_top_data_rows(tmp_path: Path) -> None:
    """`_ensure_crop_thumbnail` clamps `hdr_strip` at the header bottom rule so top-of-page data rows do not leak into mid-page crops."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True)
    out_dir = tmp_path / "rel"

    w, h = 1400, 2000
    arr = np.full((h, w, 3), 245, dtype=np.uint8)
    # Table starts at y=300 (yt_frac=0.15) to y=1800 (yb_frac=0.90)
    # Header text band: y=310..420 (dark gray)
    arr[320:330, 120:1280] = (40, 40, 40)
    # Thin horizontal header bottom rule at y=430..434 (yt + 6.5% of h)
    arr[430:434, 100:1300] = (20, 20, 20)
    # Top data rows (e.g. `INDIA * @ T, R`): y=470..560 painted bright BLUE (must NOT appear in mid-page crop!)
    arr[470:560, 120:1280] = (10, 20, 230)
    # Target mid-page row 12 of 25 (~y=1100): painted bright GREEN
    arr[1080:1140, 120:1280] = (20, 210, 20)
    # Bottom row 24 (~y=1760): dark ink so bottom trimmer preserves full table height
    arr[1755:1765, 120:1280] = (30, 30, 30)

    Image.fromarray(arr).save(scans_dir / "n0030.jpg", quality=92)

    rel_path, _ = _ensure_crop_thumbnail(
        out_dir=out_dir,
        scans_dir=scans_dir,
        scan_page=30,
        row_index=12,
        total_rows=25,
        col_index=2,
        n_cols=10,
        kind="fail",
        table_y_bounds=(0.15, 0.90),
    )
    with Image.open(out_dir / rel_path) as cim:
        c_arr = np.asarray(cim.convert("RGB"))

    blue_dominance = (c_arr[:, :, 2].astype(int) - c_arr[:, :, 0].astype(int)).max()
    green_dominance = (c_arr[:, :, 1].astype(int) - c_arr[:, :, 0].astype(int)).max()
    assert green_dominance > 80, f"Expected mid-page target green row in crop (max G-R={green_dominance})"
    assert blue_dominance < 50, f"Top-of-page data rows leaked into header strip (max B-R={blue_dominance})"
