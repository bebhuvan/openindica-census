"""Unit tests for historical number parsing, ditto expansion, reconciliation, stitching, and export."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pyarrow.parquet as pq

from openindica_census.export import export_table_bundle
from openindica_census.llm_clients import merge_band_tables
from openindica_census.pipeline import _detect_confirmed_print_errors
from openindica_census.reconcile import (
    expand_ditto_label,
    parse_census_number,
    reconcile_table,
)
from openindica_census.stitch import stitch_facing_spread, stitch_vertical_continuations


def test_parse_census_number_victorian_variants() -> None:
    assert parse_census_number("13,746").value == 13746.0
    assert parse_census_number("4·88").value == 4.88
    assert parse_census_number("......").is_nil is True
    assert parse_census_number("..").value == 0.0
    fn = parse_census_number("57,597‖")
    assert fn.value == 57597.0
    assert fn.footnote_marker == "‖"
    ill = parse_census_number("1[illegible]0")
    assert ill.is_illegible is True
    assert ill.value is None


def test_expand_ditto_label() -> None:
    lbl, pref = expand_ditto_label("Nipáli, unspecified", None)
    assert lbl == "Nipáli, unspecified"
    assert pref == "Nipáli"

    lbl2, pref2 = expand_ditto_label(",, Múrmi", pref)
    assert lbl2 == "Nipáli, Múrmi"
    assert pref2 == "Nipáli"


def test_reconcile_mf_total_and_vertical_sum() -> None:
    table = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Dádu"], "row_label": "Johi", "cells": ["974", "808", "1,782"]},
            # Deliberate 1872-style print error: 42 + 24 = 66 printed as 61
            {"row_index": 1, "row_type": "data", "group_path": ["Dádu"], "row_label": "Kámál Khán", "cells": ["42", "24", "61"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["1,016", "832", "1,848"]},
        ],
    }
    rep = reconcile_table(table)
    # Row 0 M+F passes, Row 1 M+F fails (diff +5), Row 2 M+F passes;
    # Vertical Col 0 passes, Col 1 passes, Col 2 fails (diff -5)
    assert rep.passed == 4
    assert rep.failed == 2
    rules = {c.rule for c in rep.checks if c.status == "fail"}
    assert rules == {"horizontal_m_plus_f", "vertical_col_sum"}


def test_reconcile_1951_livelihood_split() -> None:
    table = {
        "columns": [
            {"col_index": 0, "printed_col_num": "44", "header_path": ["Other services", "Total", "Males"]},
            {"col_index": 1, "printed_col_num": "45", "header_path": ["Other services", "Total", "Females"]},
            {"col_index": 2, "printed_col_num": "46", "header_path": ["Other services", "Self-supporting", "Males"]},
            {"col_index": 3, "printed_col_num": "47", "header_path": ["Other services", "Self-supporting", "Females"]},
            {"col_index": 4, "printed_col_num": "48", "header_path": ["Other services", "Earning dependants", "Males"]},
            {"col_index": 5, "printed_col_num": "49", "header_path": ["Other services", "Earning dependants", "Females"]},
        ],
        "rows": [
            {
                "row_index": 0,
                "row_type": "data",
                "group_path": ["NORTH INDIA"],
                "row_label": "Uttar Pradesh",
                "cells": ["38,394", "54,341", "25,090", "5,916", "13,304", "48,425"],
            }
        ],
    }
    rep = reconcile_table(table)
    assert rep.passed == 2
    assert rep.failed == 0


def test_stitch_facing_spread_and_export(tmp_path: Path) -> None:
    verso = {
        "printed_page_number": "288",
        "table_title": "No. IX.—Statement showing",
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["SIND"], "row_label": "Kurrachee", "cells": ["13,746", "8,867", "22,613"]},
        ],
        "footnotes": [],
    }
    recto = {
        "printed_page_number": "289",
        "table_title": "Population by Religion",
        "columns": [
            {"col_index": 0, "printed_col_num": "4", "header_path": ["Christians", "Males"]},
            {"col_index": 1, "printed_col_num": "5", "header_path": ["Christians", "Females"]},
            {"col_index": 2, "printed_col_num": "6", "header_path": ["Christians", "Total"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1,200", "800", "2,000"]},
        ],
        "footnotes": ["* Provisional."],
    }
    stitched, warnings = stitch_facing_spread(verso, recto)
    assert warnings == []
    assert len(stitched["columns"]) == 6
    assert stitched["printed_page_number"] == "288-289"

    rep = reconcile_table(stitched)
    assert rep.passed == 2
    assert rep.failed == 0

    res = export_table_bundle(
        table=stitched,
        report=rep,
        out_dir=tmp_path,
        table_id="1872_bombay_tbl09",
        source_page_url="https://archive.org/details/variouscensusin05unkngoog/page/n321",
    )
    assert res["tidy_row_count"] == 6
    assert Path(res["diplomatic_csv"]).exists()
    assert Path(res["tidy_csv"]).exists()
    assert Path(res["parquet"]).exists()
    assert Path(res["manifest"]).exists()

    # Verify Parquet readability & Frictionless datapackage
    pq_tbl = pq.read_table(res["parquet"])
    assert pq_tbl.num_rows == 6
    dp = json.loads(Path(res["datapackage"]).read_text())
    assert dp["reconciliation"]["checks_passed"] == 2

    with Path(res["tidy_csv"]).open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["verification_status"] == "verified_exact"


def test_reconcile_pct_100_and_group_subtotals() -> None:
    pct_table = {
        "columns": [
            {"col_index": i, "printed_col_num": str(i + 2), "header_path": ["Hindoos", "Percentage on Total Hindoo Population", f"Age {i}"]}
            for i in range(9)
        ],
        "rows": [
            {
                "row_index": 0,
                "row_type": "data",
                "group_path": ["KOLAPUR"],
                "row_label": "Kurveer Males",
                "cells": ["4·88", "14·96", "16·62", "13·94", "18·84", "14·10", "9·42", "5·14", "2·20"],
            },
            {
                "row_index": 1,
                "row_type": "data",
                "group_path": ["KOLAPUR"],
                "row_label": "Broken Row",
                "cells": ["4·88", "14·96", "16·62", "13·94", "18·84", "14·10", "9·42", "5·14", "8·20"],
            },
        ],
    }
    rep = reconcile_table(pct_table)
    assert rep.passed == 1
    assert rep.failed == 1

    sub_table = {
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Population"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Thibetan", "cells": ["20,544"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Kanáwari", "cells": ["9,265"]},
            {"row_index": 2, "row_type": "subtotal", "group_path": [], "row_label": "Total, Himalayan", "cells": ["29,809"]},
        ],
    }
    rep_sub = reconcile_table(sub_table)
    assert rep_sub.passed == 1
    assert rep_sub.failed == 0


def test_merge_band_tables_deduplicates_overlap() -> None:
    top = {
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Row A", "cells": ["10"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Row B", "cells": ["20"]},
        ],
        "footnotes": ["* note 1"],
    }
    bot = {
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Row B", "cells": ["20"]},
            {"row_index": 1, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["30"]},
        ],
        "footnotes": ["* note 1", "† note 2"],
    }
    merged = merge_band_tables(top, bot)
    assert [r["row_label"] for r in merged["rows"]] == ["Row A", "Row B", "Total"]
    assert merged["footnotes"] == ["* note 1", "† note 2"]


def test_stitch_vertical_continuations_and_print_error_detection() -> None:
    cols = [
        {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
        {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
        {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
    ]
    t1 = {
        "table_title": "Table IX",
        "printed_page_number": "288",
        "source_scan_pages": [321],
        "columns": cols,
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Kámál Khán", "cells": ["42", "24", "61"]}],
        "footnotes": [],
    }
    t2 = {
        "table_title": "Table IX—contd.",
        "printed_page_number": "290",
        "source_scan_pages": [323],
        "columns": cols,
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Sewan", "cells": ["997", "959", "1,956"]}],
        "footnotes": [],
    }
    stitched = stitch_vertical_continuations([t1, t2])
    assert len(stitched) == 1
    assert len(stitched[0]["rows"]) == 2
    assert stitched[0]["source_scan_pages"] == [321, 323]

    errata = _detect_confirmed_print_errors("t1", t1, t1, "https://archive.org/details/x/page/n321")
    assert len(errata) == 1
    assert errata[0]["row_label"] == "Kámál Khán"
    assert errata[0]["classification"] == "confirmed_source_print_error"
