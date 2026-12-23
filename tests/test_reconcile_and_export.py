"""Unit tests for historical number parsing, ditto expansion, reconciliation, stitching, and export."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from pathlib import Path

import openpyxl
import pyarrow.parquet as pq
import pyreadstat
from PIL import Image, ImageDraw

from openindica_census.export import export_table_bundle
from openindica_census.pipeline import _detect_confirmed_print_errors, assemble_volume
from openindica_census.prompts import prompt_provenance, validate_and_coerce_extraction
from openindica_census.reconcile import (
    check_printed_page_continuity,
    expand_ditto_label,
    parse_census_number,
    reconcile_cross_tables,
    reconcile_table,
)
from openindica_census.stitch import (
    can_pair_facing_spread,
    detect_spread_mismatch_or_merged_rows,
    merge_band_tables,
    stitch_facing_spread,
    stitch_vertical_continuations,
)
from openindica_census.tiling import make_col_row_tiles, merge_col_row_tiles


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


def test_parse_currency_and_straddled_variants() -> None:
    cur = parse_census_number("12,487 12 6")
    assert cur.currency_unit == "Rs.a.p."
    assert cur.value is not None
    assert abs(cur.value - (12487 + 12 / 16 + 6 / 192)) < 1e-6

    st1 = parse_census_number("[unsexed]")
    st2 = parse_census_number("[spanned]")
    assert st1.is_straddled is True and st1.value is None
    assert st2.is_straddled is True and st2.value is None

    table = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Charges", "Rs. a. p."]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Males"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Females"]},
            {"col_index": 3, "printed_col_num": "4", "header_path": ["Hindoos", "Total"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Unit A", "cells": ["10 8 6", "100", "90", "190"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Unit B", "cells": ["2 9 6", "45 [unsexed]", "[spanned]", "45"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["13 2 0", "145 [unsexed]", "90", "235"]},
        ],
    }
    rep = reconcile_table(table)
    assert rep.failed == 0
    assert rep.passed == 6
    assert any(r.row_index == 1 and r.status == "pass" for r in rep.checks)


def test_reconcile_empty_prefix_multiblock_sex_stratified_and_unchecked() -> None:
    # Unprefixed Males/Females/Total must NOT match an adjacent unrelated column ("General Percentage")
    no_super_tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Females"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Total"]},
            {"col_index": 3, "printed_col_num": "4", "header_path": ["General Percentage"]},
        ],
        "rows": [
            # Two data blocks terminated cleanly by row_type="total" (must reset accumulator per block)
            {"row_index": 0, "row_type": "data", "group_path": ["Poona"], "row_label": "Div 1", "cells": ["10", "12", "22", "4·5"]},
            {"row_index": 1, "row_type": "total", "group_path": ["Poona"], "row_label": "Total", "cells": ["10", "12", "22", "4·5"]},
            {"row_index": 2, "row_type": "data", "group_path": ["Satara"], "row_label": "Div 2", "cells": ["5", "7", "12", "2·5"]},
            {"row_index": 3, "row_type": "total", "group_path": ["Satara"], "row_label": "Total", "cells": ["5", "7", "12", "2·5"]},
        ],
    }
    rep = reconcile_table(no_super_tbl)
    assert rep.failed == 0
    assert rep.passed >= 10

    # Sex-stratified vertical blocks (n0137 Total Males / Total Females / Grand Total + n0333 M/F/Total)
    sex_tbl = {
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Population"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Talooka A"], "row_label": "Males", "cells": ["60"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Talooka A"], "row_label": "Females", "cells": ["40"]},
            {"row_index": 2, "row_type": "subtotal", "group_path": ["Talooka A"], "row_label": "Total", "cells": ["100"]},
            {"row_index": 3, "row_type": "total", "group_path": [], "row_label": "Total Males", "cells": ["60"]},
            {"row_index": 4, "row_type": "total", "group_path": [], "row_label": "Total Females", "cells": ["40"]},
            {"row_index": 5, "row_type": "grand_total", "group_path": [], "row_label": "Grand Total", "cells": ["100"]},
        ],
    }
    rep_sex = reconcile_table(sex_tbl)
    assert rep_sex.failed == 0
    assert rep_sex.passed >= 2

    unchecked = reconcile_table(
        {
            "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["District"]}],
            "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Single", "cells": ["99"]}],
        }
    )
    assert unchecked.pass_rate is None
    assert unchecked.status == "unchecked"


def test_reconcile_cross_religion_cross_tables_and_continuity() -> None:
    rel_tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Mahomedans", "Males"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Total All Religions", "Males"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Poona", "cells": ["100", "25", "125"]},
        ],
    }
    assert reconcile_table(rel_tbl).failed == 0

    # Partial subset check: if an orphaned single-level column shares subheader (e.g. split superheader
    # dropped 'Others.'), do NOT assert incomplete 2-of-3 religion sum against Total All Religions
    rel_partial = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Mahomedans", "Males"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Males"]},  # orphaned 'Others > Males'
            {"col_index": 3, "printed_col_num": "4", "header_path": ["Total All Religions", "Males"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Poona", "cells": ["100", "25", "10", "135"]},
        ],
    }
    assert reconcile_table(rel_partial).failed == 0

    ii_a = {
        "table_title": "Table II.A Age Counts",
        "source_scan_pages": [341],
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Under 1 year"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "1 to 6 years"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "6 to 12 years"]},
            {"col_index": 3, "printed_col_num": "4", "header_path": ["Hindoos", "12 to 20 years"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Poona Males", "cells": ["100", "200", "300", "400"]},
        ],
    }
    ii_b_ok = {
        "table_title": "Table II.B Age Percentages",
        "source_scan_pages": [347],
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Percentage", "Under 1 year"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Percentage", "1 to 6 years"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Percentage", "6 to 12 years"]},
            {"col_index": 3, "printed_col_num": "4", "header_path": ["Hindoos", "Percentage", "12 to 20 years"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Poona Males", "cells": ["10·00", "20·00", "30·00", "40·00"]},
        ],
    }
    cross_ok = reconcile_cross_tables([ii_a, ii_b_ok])
    assert len(cross_ok) == 4 and all(c["status"] == "pass" for c in cross_ok)

    cont_warns = check_printed_page_continuity(
        [
            {"scan_page": 321, "extraction": {"printed_page_number": "288"}},
            {"scan_page": 322, "extraction": {"printed_page_number": "239"}},
            {"scan_page": 323, "extraction": {"printed_page_number": "290"}},
        ]
    )
    assert len(cont_warns) == 1
    assert cont_warns[0]["scan_page"] == 322
    assert cont_warns[0]["expected_printed_page"] == 289


def test_stitch_overlap_diff_and_structural_spread_pairing() -> None:
    top = {
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Bársi", "cells": ["120"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Karmála.", "cells": ["......"]},
        ],
        "footnotes": [],
    }
    bot = {
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Karmála", "cells": ["..."]},
            {"row_index": 1, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["120"]},
        ],
        "footnotes": [],
    }
    merged = merge_band_tables(top, bot)
    assert [r["row_label"] for r in merged["rows"]] == ["Bársi", "Karmála.", "Total"]

    # Column-alignment when bottom band omits an edge column (e.g. 26 vs 27 cols)
    top_wide = {
        "columns": [
            {"col_index": 0, "printed_col_num": "29", "header_path": ["C", "Col29"]},
            {"col_index": 1, "printed_col_num": "30", "header_path": ["C", "Col30"]},
        ],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["5", "10"]}],
        "footnotes": [],
    }
    bot_narrow = {
        "columns": [{"col_index": 0, "printed_col_num": "30", "header_path": ["C", "Col30"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["10"]},
            {"row_index": 1, "row_type": "total", "group_path": [], "row_label": "", "cells": ["20"]},
        ],
        "footnotes": [],
    }
    merged_wide = merge_band_tables(top_wide, bot_narrow)
    assert len(merged_wide["columns"]) == 2
    assert merged_wide["rows"][-1]["cells"] == ["", "20"]

    verso = {
        "page_class": "statistical_table_single",
        "is_facing_spread_half": "none",
        "table_title": "No. IX.—Population by",
        "columns": [{"col_index": 0, "printed_col_num": "3", "header_path": ["Total"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Poona", "cells": ["100"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Satara", "cells": ["200"]},
        ],
    }
    recto = {
        "page_class": "statistical_table_single",
        "is_facing_spread_half": "none",
        "table_title": "Age and Religion",
        "columns": [{"col_index": 0, "printed_col_num": "4", "header_path": ["Christians", "Total"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["12 / 14"]},
        ],
    }
    assert can_pair_facing_spread(verso, recto) is True
    diag = detect_spread_mismatch_or_merged_rows(verso, recto)
    assert diag is not None and diag["recto_slash_merged_cells"] >= 1

    # Independent standalone recto starting at col 1 must NOT pair
    recto_bad = dict(recto, columns=[{"col_index": 0, "printed_col_num": "1", "header_path": ["Total"]}])
    assert can_pair_facing_spread(verso, recto_bad) is False

    # Mislabeled verso_left recto continuing printed_col_num with empty labels MUST still pair
    verso27 = dict(verso, columns=[{"col_index": i, "printed_col_num": str(i + 2), "header_path": ["H", f"A{i}"]} for i in range(26)])
    recto_mis = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "table_title": "of Age and Religion",
        "columns": [{"col_index": 0, "printed_col_num": "29", "header_path": ["C", "Total"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["10"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["20"]},
        ],
    }
    assert can_pair_facing_spread(verso27, recto_mis) is True

    # Unnumbered verso/recto with >=85% empty labels on recto and populated verso MUST still pair
    verso_unnum = dict(
        verso,
        columns=[{"col_index": 0, "printed_col_num": "", "header_path": ["Bullocks"]}],
    )
    recto_unnum_mis = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "table_title": "Cattle Return",
        "columns": [{"col_index": 0, "printed_col_num": "", "header_path": ["Carts"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["2"]},
        ],
    }
    assert can_pair_facing_spread(verso_unnum, recto_unnum_mis) is True


def test_prompt_coercion_and_synthetic_col_row_tiling(tmp_path: Path) -> None:
    prov = prompt_provenance("census_system_v2")
    assert len(prov["prompt_sha256"]) == 64
    assert len(prov["schema_sha256"]) == 64

    raw_in = {
        "page_class": "table",
        "printed_page_number": "10",
        "table_title": "Demo",
        "is_facing_spread_half": "none",
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]}],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "A", "cells": ["5"]}],
        "footnotes": [],
    }
    coerced, log = validate_and_coerce_extraction(raw_in)
    assert raw_in["page_class"] == "table"  # Never mutates caller input
    assert coerced["page_class"] == "statistical_table_single"
    assert "prose_text" in coerced
    assert any(entry.get("rule") == "coerce_page_class" for entry in log)

    # Create synthetic grid image (800x600) with dark header bar, vertical column rules, and data rows
    img_path = tmp_path / "synthetic_grid.png"
    im = Image.new("RGB", (800, 600), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([40, 60, 760, 560], outline=(0, 0, 0), width=3)
    draw.line([40, 140, 760, 140], fill=(0, 0, 0), width=3)
    for vx in (200, 340, 480, 620):
        draw.line([vx, 60, vx, 560], fill=(0, 0, 0), width=2)
    for ry in range(180, 540, 50):
        draw.line([40, ry, 760, ry], fill=(80, 80, 80), width=1)
    im.save(img_path)

    tiles = make_col_row_tiles(
        img_path,
        n_col_groups=2,
        n_row_bands=2,
        out_dir=tmp_path / "crops",
        crop_id_prefix="syn",
    )
    assert len(tiles) == 4
    assert all(Path(spec.crop_image_path).is_file() for _, spec in tiles)

    tile_exts = {
        (0, 0): {
            "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["C1"]}],
            "rows": [
                {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "R1", "cells": ["10"]},
                {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "R2", "cells": ["20"]},
            ],
            "footnotes": [],
        },
        (0, 1): {
            "columns": [{"col_index": 0, "printed_col_num": "2", "header_path": ["C2"]}],
            "rows": [
                {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "R1", "cells": ["30"]},
                {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "R2", "cells": ["40"]},
            ],
            "footnotes": [],
        },
        (1, 0): {
            "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["C1"]}],
            "rows": [
                {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "R2", "cells": ["20"]},
                {"row_index": 1, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["30"]},
            ],
            "footnotes": [],
        },
        (1, 1): {
            "columns": [{"col_index": 0, "printed_col_num": "2", "header_path": ["C2"]}],
            "rows": [
                {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "R2", "cells": ["40"]},
                {"row_index": 1, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["70"]},
            ],
            "footnotes": [],
        },
    }
    merged = merge_col_row_tiles(tile_exts, n_row_bands=2, n_col_groups=2)
    assert len(merged["columns"]) == 2
    assert [r["row_label"] for r in merged["rows"]] == ["R1", "R2", "Total"]


def test_stage2_offline_assemble_volume_and_scholarly_formats(tmp_path: Path) -> None:
    scans_dir = tmp_path / "scans"
    pages_dir = tmp_path / "pages"
    paddle_dir = pages_dir / "paddle"
    scans_dir.mkdir(parents=True)
    paddle_dir.mkdir(parents=True)
    (paddle_dir / "n0003.paddle.json").write_text(
        json.dumps(
            {
                "model": "PaddleOCR-VL-1.8",
                "image_size": [600, 800],
                "latency_s": 1.2,
                "markdown_text": "<table><tr><th>Taluka</th><th>Males</th><th>Females</th><th>Total</th></tr><tr><td>Poona</td><td>10</td><td>20</td><td>30</td></tr></table>",
                "blocks": [
                    {
                        "block_label": "table",
                        "block_bbox": [10, 20, 590, 780],
                        "block_content": "<table><tr><th>Taluka</th><th>Males</th><th>Females</th><th>Total</th></tr><tr><td>Poona</td><td>10</td><td>20</td><td>30</td></tr></table>",
                    }
                ],
                "table_blocks": [
                    {
                        "block_label": "table",
                        "block_bbox": [10, 20, 590, 780],
                        "block_content": "<table><tr><th>Taluka</th><th>Males</th><th>Females</th><th>Total</th></tr><tr><td>Poona</td><td>10</td><td>20</td><td>30</td></tr></table>",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    for sp in (3, 4):
        im = Image.new("RGB", (600, 800), (245, 240, 230))
        im.save(scans_dir / f"n{sp:04d}.jpg")

    (tmp_path / "volume_metadata.json").write_text(
        json.dumps({"ia_id": "synthetic_census", "bibliographic": {"title": "Census 1872 Demo", "year": "1875"}}),
        encoding="utf-8",
    )

    page_payloads = [
        {
            "ia_id": "synthetic_census",
            "scan_page": 1,
            "source_page_url": "https://archive.org/details/synthetic_census/page/n1",
            "extraction": {
                "page_class": "front_matter_toc_or_map",
                "printed_page_number": "i",
                "table_title": "INDEX",
                "is_facing_spread_half": "none",
                "prose_text": "Index to Part III.",
                "columns": [],
                "rows": [],
                "footnotes": [],
            },
            "tiers_used": ["tier1_ember"],
            "cost_usd": 0.001,
        },
        {
            "ia_id": "synthetic_census",
            "scan_page": 2,
            "source_page_url": "https://archive.org/details/synthetic_census/page/n2",
            "extraction": {
                "page_class": "prose_only",
                "printed_page_number": "ii",
                "table_title": "",
                "is_facing_spread_half": "none",
                "prose_text": "Remarks on the Poona Collectorate Census Returns.",
                "columns": [],
                "rows": [],
                "footnotes": [],
            },
            "tiers_used": ["tier1_ember"],
            "cost_usd": 0.001,
        },
        {
            "ia_id": "synthetic_census",
            "scan_page": 3,
            "source_page_url": "https://archive.org/details/synthetic_census/page/n3",
            "extraction": {
                "page_class": "table",  # Deliberately test Stage 2 coercion
                "printed_page_number": "1",
                "table_title": "Table I.—Population",
                "is_facing_spread_half": "verso_left",
                "columns": [
                    {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
                    {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
                    {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
                ],
                "rows": [
                    {"row_index": 0, "row_type": "data", "group_path": ["DECCAN"], "row_label": "Poona", "cells": ["10", "20", "35"], "healed_cols": [0]},
                ],
                "footnotes": [],
            },
            "confirmed_errata": [
                {
                    "scan_page": 3,
                    "source_row_index": 0,
                    "row_label": "Poona",
                    "rule": "horizontal_m_plus_f",
                    "col_indices": [0, 1, 2],
                    "printed_value": "35",
                    "computed_value": "30",
                    "classification": "confirmed_source_print_error",
                }
            ],
            "tiers_used": ["tier1_ember"],
            "cost_usd": 0.002,
        },
        {
            "ia_id": "synthetic_census",
            "scan_page": 4,
            "source_page_url": "https://archive.org/details/synthetic_census/page/n4",
            "extraction": {
                "page_class": "statistical_table_spread_recto",
                "printed_page_number": "2",
                "table_title": "Table I.—contd.",
                "is_facing_spread_half": "recto_right",
                "columns": [
                    {"col_index": 0, "printed_col_num": "4", "header_path": ["Nil Col"]},
                    {"col_index": 1, "printed_col_num": "5", "header_path": ["Damaged Col"]},
                    {"col_index": 2, "printed_col_num": "6", "header_path": ["Spanned Col"]},
                ],
                "rows": [
                    {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["......", "[illegible]", "[spanned]"]},
                ],
                "footnotes": [],
            },
            "tiers_used": ["tier1_ember"],
            "cost_usd": 0.002,
        },
    ]
    for p in page_payloads:
        (pages_dir / f"n{p['scan_page']:04d}.json").write_text(
            json.dumps(p, ensure_ascii=False), encoding="utf-8"
        )

    # Seed a stale top-level paddle_ocr.jsonl to ensure segregated export cleans up loose clutter
    (tmp_path / "release").mkdir(parents=True, exist_ok=True)
    (tmp_path / "release" / "paddle_ocr.jsonl").write_text("stale\n", encoding="utf-8")

    qa = assemble_volume("synthetic_census", tmp_path)
    rel = tmp_path / "release"
    assert qa["tables_assembled"] == 1
    assert not (rel / "paddle_ocr.jsonl").exists(), "Loose paddle_ocr.jsonl must not clutter top-level release/"
    for fn in (
        "README.md",
        "pages.jsonl",
        "paddle_ocr/README.md",
        "paddle_ocr/pages.jsonl",
        "paddle_ocr/full_document.md",
        "paddle_ocr/tables_html/n0003_b00.html",
        "paddle_ocr/tables_csv/n0003_b00.csv",
        "paddle_ocr/paddle_tables.parquet",
        "paddle_ocr/witness_comparison.parquet",
        "paddle_ocr/witness_comparison.csv",
        "volume_narrative.md",
        "volume_full.md",
        "volume_reader.html",
        "volume_metadata.json",
        "datapackage.json",
        "CITATION.cff",
        "citation.bib",
        "croissant.json",
        "ddi_codebook.xml",
        "geography_entities.csv",
        "volume.duckdb",
        "volume.sqlite",
        "volume_tidy.dta",
        "volume_tables.xlsx",
        "verification_report.html",
        "MANIFEST.sha256",
    ):
        assert (rel / fn).is_file(), f"Missing release artifact {fn}"

    assert "Poona Collectorate Census Returns" in (rel / "volume_narrative.md").read_text(encoding="utf-8")
    full_md = (rel / "volume_full.md").read_text(encoding="utf-8")
    assert "| Poona |" in full_md and "| 35 |" in full_md
    reader_html = (rel / "volume_reader.html").read_text(encoding="utf-8")
    assert "<table" in reader_html and "Poona" in reader_html
    assert "@dataset{openindica_census_synthetic_census," in (rel / "citation.bib").read_text(encoding="utf-8")
    assert "volume_reader.html" in (rel / "README.md").read_text(encoding="utf-8")
    pages_lines = [json.loads(line) for line in (rel / "pages.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(pages_lines) == 4
    assert pages_lines[2]["page_class"] == "statistical_table_spread_verso"

    # SQLite FTS5 query + segregated paddle_ocr / paddle_tables / paddle_witness_comparison tables
    con = sqlite3.connect(rel / "volume.sqlite")
    try:
        fts_hits = con.execute("SELECT scan_page FROM pages_fts WHERE pages_fts MATCH 'Poona'").fetchall()
        assert len(fts_hits) >= 1
        paddle_rows = con.execute("SELECT scan_page, table_blocks_count FROM paddle_ocr").fetchall()
        assert paddle_rows == [(3, 1)]
        ptbl_rows = con.execute("SELECT row_label, value_raw FROM paddle_tables ORDER BY col_index").fetchall()
        assert ("Poona", "10") in ptbl_rows and ("Poona", "30") in ptbl_rows
        comp_rows = con.execute(
            "SELECT col_index, primary_raw, paddle_raw, comparison_status FROM paddle_witness_comparison ORDER BY col_index"
        ).fetchall()
        assert (0, "10", "10", "exact_match") in comp_rows
        assert (1, "20", "20", "exact_match") in comp_rows
        assert (2, "35", "30", "digit_disagreement") in comp_rows
    finally:
        con.close()

    import duckdb

    dcon = duckdb.connect(str(rel / "volume.duckdb"), read_only=True)
    try:
        dcomp = dcon.execute(
            "SELECT comparison_status, COUNT(*) FROM paddle_witness_comparison GROUP BY 1"
        ).fetchall()
        dmap = dict(dcomp)
        assert dmap.get("exact_match") == 2
        assert dmap.get("digit_disagreement") == 1
    finally:
        dcon.close()

    # Stata .dta extended missing values roundtrip (.a nil, .b illegible, .c straddled)
    df_dta, meta_dta = pyreadstat.read_dta(str(rel / "volume_tidy.dta"), user_missing=True)
    assert len(df_dta) == 6
    assert all(len(c) <= 32 for c in df_dta.columns)
    val_col = "value_numeric"
    assert df_dta.loc[3, val_col] == "a"
    assert df_dta.loc[4, val_col] == "b"
    assert df_dta.loc[5, val_col] == "c"
    assert "value_numeric" in meta_dta.missing_user_values

    # Excel multi-sheet readability
    wb = openpyxl.load_workbook(rel / "volume_tables.xlsx", read_only=True)
    assert len(wb.sheetnames) >= 2
    wb.close()

    # Verification HTML + errata crop reference
    html_text = (rel / "verification_report.html").read_text(encoding="utf-8")
    assert "Census 1872 Demo" in html_text
    assert "crops/" in html_text

    # Every MANIFEST.sha256 entry verifies bit-for-bit
    manifest_lines = [line for line in (rel / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(manifest_lines) >= 10
    for line in manifest_lines:
        expected_hex, rel_path = line.split("  ", 1)
        actual_hex = hashlib.sha256((rel / rel_path).read_bytes()).hexdigest()
        assert actual_hex == expected_hex, f"SHA-256 mismatch for {rel_path}"


def test_hydrogen_client_thinking_config_and_backup_routing() -> None:
    import pytest

    from openindica_census.llm_clients import GeminiHeliumClient, GeminiHydrogenClient
    from openindica_census.pipeline import _is_better_table, _resolve_backup_model
    from openindica_census.reconcile import CheckResult, ReconciliationReport

    # Default backup is hydrogen; helium/qwen/none supported; legacy enable_qwen_escalation=False disables
    assert _resolve_backup_model(None, True) == "hydrogen"
    assert _resolve_backup_model(None, False) == "none"
    assert _resolve_backup_model("FLASH", True) == "flash"
    assert _resolve_backup_model("qwen-flash", True) == "qwen-flash"
    assert _resolve_backup_model("HELIUM", True) == "helium"
    assert _resolve_backup_model("HYDROGEN", True) == "hydrogen"
    assert _resolve_backup_model("qwen", True) == "qwen"
    assert _resolve_backup_model("none", True) == "none"
    with pytest.raises(ValueError, match="Unsupported backup_model"):
        _resolve_backup_model("invalid", True)

    # GeminiHydrogenClient & GeminiHeliumClient pass key via header (not URL) and strip additionalProperties
    for cls, expected_model in (
        (GeminiHydrogenClient, "gemini-4-hydrogen"),
        (GeminiHeliumClient, "gemini-helium"),
    ):
        with cls(api_key="test-key") as client:
            assert client.model == expected_model
            assert client.thinking_level == "low"
            assert client.use_batch_pricing is False
            assert client._client.headers.get("x-goog-api-key") == "test-key"
            payload = client._build_payload(
                b64_webp="AAAA",
                system_prompt="sys",
                user_prompt="usr",
                json_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"page_class": {"type": "string"}},
                },
            )
            gen_cfg = payload["generationConfig"]
            assert gen_cfg["thinkingConfig"] == {"thinkingLevel": "low"}
            assert gen_cfg["responseMimeType"] == "application/json"
            assert "additionalProperties" not in gen_cfg["responseSchema"]

    # _is_better_table protects full row count (n0348 regression: 51r @ 82.2% must not replace 62r @ 75.2%)
    def _mk_tbl(n_rows: int) -> dict:
        return {
            "columns": [{"col_index": i} for i in range(27)],
            "rows": [{"row_type": "data", "cells": ["1"] * 27} for _ in range(n_rows)],
        }

    def _mk_rep(n_rows: int, passed: int, failed: int, wm: int = 0) -> ReconciliationReport:
        checks = [CheckResult(rule="r", status="pass") for _ in range(passed)] + [
            CheckResult(rule="r", status="fail") for _ in range(failed)
        ]
        return ReconciliationReport(
            n_columns=27,
            n_rows=n_rows,
            width_mismatches=list(range(wm)),
            illegible_cells=[],
            checks=checks,
        )

    assert _is_better_table(_mk_tbl(51), _mk_rep(51, 83, 18), _mk_tbl(62), _mk_rep(62, 106, 35)) is False
    # Allowing replacement when current table has severe width mismatches (>3) fixed to 0
    assert _is_better_table(_mk_tbl(51), _mk_rep(51, 83, 18, wm=0), _mk_tbl(62), _mk_rep(62, 106, 35, wm=5)) is True


def test_errata_col_sig_and_disk_cache_roundtrip(tmp_path: Path) -> None:
    from openindica_census.pipeline import _errata_col_sig, _load_cached_raw_extraction
    from openindica_census.prompts import load_schema

    sig_a = _errata_col_sig([10], [0, 1, 2])
    sig_b = _errata_col_sig([10], [3, 4, 5])
    assert sig_a != sig_b
    assert len(sig_a) == 8

    schema = load_schema()
    found_missing, tbl_missing, _ = _load_cached_raw_extraction(tmp_path, 346, f"errata_e_10_{sig_a}", schema)
    assert found_missing is False
    assert tbl_missing is None

    raw_payload = {
        "model": "gemini-helium",
        "content": json.dumps(
            {
                "page_class": "statistical_table_single",
                "printed_page_number": "313",
                "table_title": "Test",
                "is_facing_spread_half": "none",
                "prose_text": "",
                "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]}],
                "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "A", "cells": ["12"]}],
                "footnotes": [],
            }
        ),
    }
    (tmp_path / f"n0346.errata_ind_10_{sig_a}.raw.json").write_text(json.dumps(raw_payload), encoding="utf-8")
    found, tbl, model = _load_cached_raw_extraction(tmp_path, 346, f"errata_ind_10_{sig_a}", schema)
    assert found is True
    assert model == "gemini-helium"
    assert tbl is not None
    assert tbl["rows"][0]["cells"] == ["12"]

    from openindica_census.export import _clean_geo_text

    assert _clean_geo_text("Dharwar ........ { Males") == "Dharwar"
    assert _clean_geo_text("Dharwar ........ { Females") == "Dharwar"
    assert _clean_geo_text("DECCAN—(continued)") == "DECCAN"


def test_parse_and_reconcile_area_aga() -> None:
    # 1 Acre = 40 Gunthas, 1 Guntha = 16 Annas
    pc = parse_census_number("485,873 15 8", is_area_aga=True)
    assert pc.currency_unit == "A.G.A."
    assert pc.value is not None
    assert abs(pc.value - (485873 + 15 / 40.0 + 8 / 640.0)) < 1e-6

    table = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Total Area in Square Acres.", "A. G. A."]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Talooka A", "cells": ["100 25 10"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Talooka B", "cells": ["50 20 6"]},
            # 100+50 = 150 A; 25+20 = 45 G (+1 from 10+6=16 A) = 46 G = 1 A 6 G 0 A -> 151 6 0
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["151 6 0"]},
        ],
    }
    rep = reconcile_table(table)
    assert rep.passed == 1
    assert rep.failed == 0


def test_reconcile_stacked_counts_and_percentages() -> None:
    table = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["No. II. A"], "row_label": "Mhow", "cells": ["100", "80", "180"]},
            {"row_index": 1, "row_type": "section_header", "group_path": ["No. II. B.—PERCENTAGES"], "row_label": "No. II. B.—PERCENTAGES", "cells": []},
            # Percentage rows do NOT satisfy Males% + Females% == Total%
            {"row_index": 2, "row_type": "data", "group_path": ["No. II. B.—PERCENTAGES"], "row_label": "Mhow", "cells": ["3·45", "13·94", "13·68"]},
            {"row_index": 3, "row_type": "total", "group_path": ["No. II. B.—PERCENTAGES"], "row_label": "Total", "cells": ["4·10", "12·80", "13·10"]},
        ],
    }
    rep = reconcile_table(table)
    assert rep.passed == 1
    assert rep.failed == 0


def test_can_pair_facing_spread_multi_spread_recto_tagged() -> None:
    verso_spread2 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "24",
        "table_title": "No. II. A.—General Statement",
        "columns": [
            {"col_index": 0, "printed_col_num": "29", "header_path": ["Christians", "Under 1"]},
            {"col_index": 1, "printed_col_num": "41", "header_path": ["Christians", "Above 60"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Kurveer", "cells": ["1", "2"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Panhala", "cells": ["3", "4"]},
        ],
    }
    recto_spread2 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "25",
        "table_title": "of Population according to Age.",
        "columns": [
            {"col_index": 0, "printed_col_num": "42", "header_path": ["Others", "Under 1"]},
            {"col_index": 1, "printed_col_num": "55", "header_path": ["Others", "Above 60"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["5", "6"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["7", "8"]},
        ],
    }
    assert can_pair_facing_spread(verso_spread2, recto_spread2) is True
    # Negative test: a real recto (empty labels) must NEVER pair with the next spread's verso (populated labels)
    assert can_pair_facing_spread(recto_spread2, verso_spread2) is False


