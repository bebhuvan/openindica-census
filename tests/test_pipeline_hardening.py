"""Deterministic regression tests for multi-era PCA/colonial reconciliation, stitching, and 2D witness."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pyreadstat

from openindica_census.pipeline import assemble_volume
from openindica_census.reconcile import (
    detect_mf_total_triples,
    detect_percentage_groups,
    is_non_additive_column,
    parse_census_number,
    reconcile_table,
)
from openindica_census.stitch import (
    can_pair_facing_spread,
    stitch_facing_spread,
    stitch_vertical_continuations,
)


def test_pmf_persons_first_and_tru_stacked_pca_reconciliation() -> None:
    """1961-1981 Primary Census Abstract layout: (Persons, Males, Females) + stacked T/R/U rows."""
    columns = [
        {"col_index": 0, "printed_col_num": "4", "header_path": ["Total Population", "Persons"]},
        {"col_index": 1, "printed_col_num": "5", "header_path": ["Total Population", "Males"]},
        {"col_index": 2, "printed_col_num": "6", "header_path": ["Total Population", "Females"]},
        {"col_index": 3, "printed_col_num": "7", "header_path": ["Scheduled Castes", "Persons"]},
        {"col_index": 4, "printed_col_num": "8", "header_path": ["Scheduled Castes", "Males"]},
        {"col_index": 5, "printed_col_num": "9", "header_path": ["Scheduled Castes", "Females"]},
    ]
    triples = detect_mf_total_triples(columns)
    assert (1, 2, 0) in triples
    assert (4, 5, 3) in triples

    table = {
        "columns": columns,
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Sangrur", "Jind Tehsil"], "row_label": "Total", "cells": ["1000", "520", "480", "200", "110", "90"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Sangrur", "Jind Tehsil"], "row_label": "Rural", "cells": ["800", "415", "385", "170", "94", "76"]},
            {"row_index": 2, "row_type": "data", "group_path": ["Sangrur", "Jind Tehsil"], "row_label": "Urban", "cells": ["200", "105", "95", "30", "16", "14"]},
            {"row_index": 3, "row_type": "data", "group_path": ["Sangrur", "Narwana Tehsil"], "row_label": "Total", "cells": ["600", "310", "290", "120", "65", "55"]},
            {"row_index": 4, "row_type": "data", "group_path": ["Sangrur", "Narwana Tehsil"], "row_label": "Rural", "cells": ["500", "258", "242", "105", "57", "48"]},
            {"row_index": 5, "row_type": "data", "group_path": ["Sangrur", "Narwana Tehsil"], "row_label": "Urban", "cells": ["100", "52", "48", "15", "8", "7"]},
            {"row_index": 6, "row_type": "subtotal", "group_path": ["Sangrur"], "row_label": "Sangrur District Total", "cells": ["1600", "830", "770", "320", "175", "145"]},
            {"row_index": 7, "row_type": "subtotal", "group_path": ["Sangrur"], "row_label": "Sangrur District Rural", "cells": ["1300", "673", "627", "275", "151", "124"]},
            {"row_index": 8, "row_type": "subtotal", "group_path": ["Sangrur"], "row_label": "Sangrur District Urban", "cells": ["300", "157", "143", "45", "24", "21"]},
        ],
    }
    rep = reconcile_table(table)
    assert rep.failed == 0
    rules_ran = {c.rule for c in rep.checks if c.status == "pass"}
    assert "horizontal_m_plus_f" in rules_ran
    assert "vertical_tru_total" in rules_ran


def test_four_way_missingness_semantics_and_stata_codes(tmp_path: Path) -> None:
    """Distinguish true zero/nil (0.0/.a), unavailable N.A. (.d), not-applicable (.e), illegible (.b)."""
    pc_nil = parse_census_number("Nil")
    assert pc_nil.is_nil is True and pc_nil.value == 0.0

    pc_na = parse_census_number("N.A.")
    assert pc_na.is_unavailable is True and pc_na.value is None

    pc_napp = parse_census_number("N.App.")
    assert pc_napp.is_not_applicable is True and pc_napp.value is None

    pages_dir = tmp_path / "pages"
    pages_dir.mkdir(parents=True)
    (tmp_path / "volume_metadata.json").write_text(
        json.dumps({"ia_id": "pca_missing_demo", "bibliographic": {"title": "Census 1961 PCA Demo"}}),
        encoding="utf-8",
    )
    (pages_dir / "n0001.json").write_text(
        json.dumps(
            {
                "ia_id": "pca_missing_demo",
                "scan_page": 1,
                "extraction": {
                    "page_class": "statistical_table_single",
                    "printed_page_number": "1",
                    "table_title": "PCA Missingness Test",
                    "is_facing_spread_half": "none",
                    "prose_text": "",
                    "columns": [
                        {"col_index": 0, "printed_col_num": "1", "header_path": ["Col A"]},
                        {"col_index": 1, "printed_col_num": "2", "header_path": ["Col B"]},
                        {"col_index": 2, "printed_col_num": "3", "header_path": ["Col C"]},
                        {"col_index": 3, "printed_col_num": "4", "header_path": ["Col D"]},
                    ],
                    "rows": [
                        {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Unit 1", "cells": ["Nil", "N.A.", "N.App.", "[illegible]"]},
                    ],
                    "footnotes": ["N.A. denotes data not available for 1961."],
                },
            }
        ),
        encoding="utf-8",
    )
    assemble_volume("pca_missing_demo", tmp_path)
    df_dta, _ = pyreadstat.read_dta(str(tmp_path / "release" / "volume_tidy.dta"), user_missing=True)
    assert list(df_dta["value_numeric"]) == ["a", "d", "e", "b"]


def test_spine_straddling_superheader_and_alternating_sex_spread_pairing() -> None:
    """Fix spine-straddling superheaders (n0135-136 Buddhist.) & alternating-sex verso pairing (n0087-88)."""
    verso = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "104",
        "table_title": "No. III. A.—General Statement of Population",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Hindoos.", "Under 12", "Number of persons."]},
            {"col_index": 1, "printed_col_num": "8", "header_path": ["Mahomedans.", "Under 12", "Number of persons."]},
            # Orphan right-edge verso column whose 'Buddhist.' superheader is printed on recto
            {"col_index": 2, "printed_col_num": "14", "header_path": ["Under 12", "Number of persons."]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. Dahana", "cells": ["100", "20", "61"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["90", "15", "42"]},
        ],
    }
    recto = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "105",
        "table_title": "according to Education—continued.",
        "columns": [
            {"col_index": 0, "printed_col_num": "16", "header_path": ["Buddhist.", "Above 12", "Number of persons."]},
            {"col_index": 1, "printed_col_num": "20", "header_path": ["Christians.", "Under 12", "Number of persons."]},
            {"col_index": 2, "printed_col_num": "32", "header_path": ["Total Population.", "Number of persons."]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["9", "10", "200"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["8", "5", "160"]},
        ],
    }
    stitched, _ = stitch_facing_spread(verso, recto)
    assert stitched["columns"][2]["header_path"][0] == "Buddhist."
    rep = reconcile_table(stitched)
    assert rep.passed == 2 and rep.failed == 0

    # Multi-spread verso mis-tagged recto_right with alternating empty female labels (~45% non-empty labels)
    v_alt = dict(verso, page_class="statistical_table_spread_recto", is_facing_spread_half="recto_right")
    v_alt["rows"] = [
        {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. Dhulia", "cells": ["1", "2", "3"]},
        {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1", "2", "3"]},
        {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "2. Amalner", "cells": ["1", "2", "3"]},
        {"row_index": 3, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1", "2", "3"]},
        {"row_index": 4, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1", "2", "3"]},
    ]
    r_alt = dict(recto)
    r_alt["columns"] = [
        {"col_index": 0, "printed_col_num": "15", "header_path": ["Buddhist.", "Above 12", "Number of persons."]},
        {"col_index": 1, "printed_col_num": "20", "header_path": ["Christians.", "Under 12", "Number of persons."]},
        {"col_index": 2, "printed_col_num": "32", "header_path": ["Total Population.", "Number of persons."]},
    ]
    r_alt["rows"] = [
        {"row_index": i, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1", "1", "1"]}
        for i in range(5)
    ]
    assert can_pair_facing_spread(v_alt, r_alt) is True


def test_headerless_vertical_continuation_inherits_columns() -> None:
    """Continuation pages without repeated column titles inherit the active table's column schema."""
    p1 = {
        "page_class": "statistical_table_single",
        "printed_page_number": "10",
        "table_title": "Primary Census Abstract",
        "source_scan_pages": [10],
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Population", "Persons"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Population", "Males"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Population", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "District A", "cells": ["100", "52", "48"]},
        ],
        "footnotes": [],
    }
    p2_headerless = {
        "page_class": "statistical_table_single",
        "printed_page_number": "11",
        "table_title": "",
        "source_scan_pages": [11],
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["1"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["2"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["3"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "District B", "cells": ["200", "105", "95"]},
            {"row_index": 1, "row_type": "grand_total", "group_path": [], "row_label": "State Total", "cells": ["300", "157", "143"]},
        ],
        "footnotes": [],
    }
    stitched = stitch_vertical_continuations([p1, p2_headerless])
    assert len(stitched) == 1
    assert len(stitched[0]["rows"]) == 3
    rep = reconcile_table(stitched[0])
    assert rep.failed == 0 and rep.passed >= 4


def test_unlabelled_two_row_total_brace_and_non_additive_rate_and_split_pct100() -> None:
    """Verify n0040 rate headers, n0032 separate 100% partitions, and n0051 2-row unlabelled Total braces."""
    assert is_non_additive_column({"header_path": ["Blind.", "Blind on total population."]}) is True
    assert is_non_additive_column({"header_path": ["Lepers.", "Leper males on total male population."]}) is True

    # n0032: 5 religion % columns (summing to 100%) + 2 sex % columns (summing to 100%) under flat 'Percentage'
    pct_cols = [
        {"col_index": 0, "header_path": ["Percentage", "Of Hindoos on total population."]},
        {"col_index": 1, "header_path": ["Percentage", "Of Mahomedans on total population."]},
        {"col_index": 2, "header_path": ["Percentage", "Of Buddhists on total population."]},
        {"col_index": 3, "header_path": ["Percentage", "Of Christians on total population."]},
        {"col_index": 4, "header_path": ["Percentage", "Of others on total population."]},
        {"col_index": 5, "header_path": ["Percentage", "Of males on total population."]},
        {"col_index": 6, "header_path": ["Percentage", "Of females on total population."]},
    ]
    pg = detect_percentage_groups(pct_cols)
    assert pg == [[0, 1, 2, 3, 4]]

    # n0051: Two collectorates, each with alternating [Males (labelled), Females ('')] taluka rows,
    # followed by 2-row Total.. { [Males], [Females ('')] } and per-collectorate 'Grand [Total]'
    table = {
        "columns": [{"col_index": 0, "printed_col_num": "29", "header_path": ["Christians", "Under 1"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["KHANDESH"], "row_label": "1. Dhulia", "cells": ["2"]},
            {"row_index": 1, "row_type": "data", "group_path": ["KHANDESH"], "row_label": "", "cells": ["4"]},
            {"row_index": 2, "row_type": "data", "group_path": ["KHANDESH"], "row_label": "2. Amalner", "cells": ["3"]},
            {"row_index": 3, "row_type": "data", "group_path": ["KHANDESH"], "row_label": "", "cells": ["2"]},
            {"row_index": 4, "row_type": "total", "group_path": ["KHANDESH"], "row_label": "Total..", "cells": ["5"]},
            {"row_index": 5, "row_type": "total", "group_path": ["KHANDESH"], "row_label": "", "cells": ["6"]},
            {"row_index": 6, "row_type": "grand_total", "group_path": ["KHANDESH"], "row_label": "Gran", "cells": ["11"]},
            {"row_index": 7, "row_type": "data", "group_path": ["NASIK"], "row_label": "1. Nasik", "cells": ["7"]},
            {"row_index": 8, "row_type": "data", "group_path": ["NASIK"], "row_label": "", "cells": ["3"]},
            {"row_index": 9, "row_type": "data", "group_path": ["NASIK"], "row_label": "2. Sinnar", "cells": ["4"]},
            {"row_index": 10, "row_type": "data", "group_path": ["NASIK"], "row_label": "", "cells": ["4"]},
            {"row_index": 11, "row_type": "total", "group_path": ["NASIK"], "row_label": "Total..", "cells": ["11"]},
            {"row_index": 12, "row_type": "total", "group_path": ["NASIK"], "row_label": "", "cells": ["7"]},
            {"row_index": 13, "row_type": "grand_total", "group_path": ["NASIK"], "row_label": "Grand", "cells": ["18"]},
        ],
    }
    rep = reconcile_table(table)
    assert rep.failed == 0
    assert rep.passed == 6


def test_anti_goodhart_2d_orthogonal_paddle_witness_healing(tmp_path: Path) -> None:
    """2D witness heals ONLY when horizontal + vertical equations intersect AND Paddle agrees; never alters genuine source typos."""
    pages_dir = tmp_path / "pages"
    paddle_dir = pages_dir / "paddle"
    paddle_dir.mkdir(parents=True)
    (tmp_path / "volume_metadata.json").write_text(
        json.dumps({"ia_id": "witness_2d_test", "bibliographic": {"title": "2D Witness Anti-Goodhart Test"}}),
        encoding="utf-8",
    )

    # Row 0 (Wullah): Primary misread Males as '12' instead of '15' -> breaks BOTH M+F==T (12+20!=35) AND vertical Males sum (12+42!=57).
    # Row 1 (Kamal Khan): Authentic 1872 print error '42 + 24 = 61' (vertical Total is 35+61=96, AND Paddle ALSO reads '61'!) -> MUST NOT be altered!
    (pages_dir / "n0001.json").write_text(
        json.dumps(
            {
                "ia_id": "witness_2d_test",
                "scan_page": 1,
                "extraction": {
                    "page_class": "statistical_table_single",
                    "printed_page_number": "1",
                    "table_title": "Table I",
                    "is_facing_spread_half": "none",
                    "prose_text": "Note: Literacy excludes children aged 0-4 years.",
                    "columns": [
                        {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
                        {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
                        {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
                    ],
                    "rows": [
                        {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Wullah", "cells": ["12", "20", "35"]},
                        {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Kamal Khan", "cells": ["42", "24", "61"]},
                        {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["57", "44", "96"]},
                    ],
                    "footnotes": ["* Includes cantonment population."],
                },
            }
        ),
        encoding="utf-8",
    )
    html_tbl = (
        "<table>"
        "<tr><th>Town</th><th>Males</th><th>Females</th><th>Total</th></tr>"
        "<tr><td>Wullah</td><td>15</td><td>20</td><td>35</td></tr>"
        "<tr><td>Kamal Khan</td><td>42</td><td>24</td><td>61</td></tr>"
        "<tr><td>Total</td><td>57</td><td>44</td><td>96</td></tr>"
        "</table>"
    )
    (paddle_dir / "n0001.paddle.json").write_text(
        json.dumps(
            {
                "model": "PaddleOCR-VL-1.8",
                "blocks": [{"block_label": "table", "block_bbox": [0, 0, 500, 500], "block_content": html_tbl}],
                "table_blocks": [{"block_label": "table", "block_bbox": [0, 0, 500, 500], "block_content": html_tbl}],
                "markdown_text": html_tbl,
            }
        ),
        encoding="utf-8",
    )

    qa = assemble_volume("witness_2d_test", tmp_path)
    rel = tmp_path / "release"

    # Wullah Males ('12' -> '15') healed via 2D orthogonal intersection; Kamal Khan ('61') preserved verbatim!
    assert qa["paddle_2d_healed_cells"] == 1
    tidy_rows = list(csv.DictReader((rel / "csv_tidy" / "witness_2d_test_t001_n0001.tidy.csv").open(encoding="utf-8")))
    wullah_m = next(r for r in tidy_rows if r["row_label_tidy"] == "Wullah" and int(r["col_index"]) == 0)
    assert wullah_m["raw_text"] == "15"
    assert wullah_m["verification_status"] == "extraction_error_healed"

    kamal_t = next(r for r in tidy_rows if r["row_label_tidy"] == "Kamal Khan" and int(r["col_index"]) == 2)
    assert kamal_t["raw_text"] == "61"
    assert kamal_t["verification_status"] == "flagged_discrepancy"

    # Actionable verification_queue.csv & indicator_definitions.jsonl emitted
    assert (rel / "verification_queue.csv").is_file()
    vq_rows = list(csv.DictReader((rel / "verification_queue.csv").open(encoding="utf-8")))
    assert len(vq_rows) >= 1
    assert vq_rows[0]["verification_instruction"] != ""

    assert (rel / "indicator_definitions.jsonl").is_file()
    defs = [json.loads(line) for line in (rel / "indicator_definitions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any("0-4 years" in d["text"] or "cantonment" in d["text"] for d in defs)


def test_local_pdf_client_metadata_jbig2_detection_and_page_render(tmp_path: Path) -> None:
    """Verify JBIG2-aware local PDF ingestion for Census of India Digital Library PDFs."""
    from PIL import Image, ImageDraw

    from openindica_census.pdf_client import LocalPDFClient, parse_census_library_keywords
    from openindica_census.pipeline import _ensure_highres_scan

    kw_meta = parse_census_library_keywords(
        "Description = Union Primary Census Abstract; Publisher = Registrar General, India; "
        "Year of Publication = 1962; Census Year = 1961; India/State = Punjab; = 52737;"
    )
    assert kw_meta["publication_year"] == 1962
    assert kw_meta["census_year"] == 1961
    assert kw_meta["state_or_region"] == "Punjab"
    assert kw_meta["publisher"] == "Registrar General, India"

    # Build a synthetic 2-page PDF + test JBIG2 filter marker detection
    pages = []
    for idx in (1, 2):
        im = Image.new("RGB", (1200, 1600), (255, 255, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle([80, 100, 1120, 1500], outline=(0, 0, 0), width=4)
        draw.text((140, 160), f"Census 1961 PCA Page {idx}", fill=(0, 0, 0))
        pages.append(im)
    pdf_path = tmp_path / "census_1961_pca_demo.pdf"
    pages[0].save(pdf_path, "PDF", resolution=300.0, save_all=True, append_images=pages[1:])

    client = LocalPDFClient(pdf_path, doc_id="census_1961_pca_demo", source_url="https://censusindia.gov.in/nada/index.php/catalog/1234")
    info = client.inspect_pdf()
    assert info["total_pages"] == 2
    assert info["jbig2_detected"] is False

    vmeta = client.build_volume_custodial_metadata()
    assert vmeta["doc_id"] == "census_1961_pca_demo"
    assert vmeta["source"]["total_scan_pages"] == 2
    assert len(vmeta["source"]["source_sha256"]) == 64
    assert vmeta["source"]["jbig2_detected"] is False

    scans_dir = tmp_path / "scans"
    scan1 = client.render_page_image(scan_page=1, dest_dir=scans_dir, width=2000)
    assert scan1.local_path.is_file()
    assert scan1.dims_px[0] == 2000
    assert scan1.render_method == "local_pdf_pdftoppm"

    # Save volume_metadata.json with local_pdf_path so _ensure_highres_scan renders _w3000 offline
    (tmp_path / "volume_metadata.json").write_text(json.dumps(vmeta), encoding="utf-8")
    hi_path = _ensure_highres_scan("census_1961_pca_demo", 1, scans_dir, scan1.local_path)
    assert hi_path.name == "n0001_w3000.jpg"
    assert hi_path.is_file()
    with Image.open(hi_path) as him:
        assert him.size[0] == 3000

    # Verify raw `/JBIG2Decode` stream detection flags lossy 1-bit digit-swap warning
    jbig_pdf = tmp_path / "jbig2_sample.pdf"
    jbig_pdf.write_bytes(pdf_path.read_bytes() + b"\n% /Filter /JBIG2Decode\n")
    j_info = LocalPDFClient(jbig_pdf).inspect_pdf()
    assert j_info["jbig2_detected"] is True
    assert "JBIG2" in j_info["jbig2_warning"]


def test_phase_a_audit_fixes_non_additive_aga_tru_cross_table() -> None:
    """Regression tests for Location Code/Serial cols, A.G.A. half-annas, mixed-row_type T/R/U, and partial age denominators."""
    from openindica_census.reconcile import reconcile_cross_tables

    # Non-additive code/serial headers must NOT be summed, while 'No. of Persons'/'Houses' stay additive
    assert is_non_additive_column({"header_path": ["Location Code"]}) is True
    assert is_non_additive_column({"header_path": ["Sl. No."]}) is True
    assert is_non_additive_column({"header_path": ["Sr. No."]}) is True
    assert is_non_additive_column({"header_path": ["Serial Number"]}) is True
    assert is_non_additive_column({"header_path": ["Town/Village Code"]}) is True
    assert is_non_additive_column({"header_path": ["Code"]}) is True
    assert is_non_additive_column({"header_path": ["No. of Persons"]}) is False
    assert is_non_additive_column({"header_path": ["Occupied Residential Houses", "No. of Houses"]}) is False

    # A.G.A. fractional half-annas (e.g. '61,890 35 12½')
    pc_half = parse_census_number("61,890 35 12½", is_area_aga=True)
    assert pc_half.currency_unit == "A.G.A."
    assert pc_half.value is not None
    assert abs(pc_half.value - (61890 + 35 / 40.0 + 12.5 / 640.0)) < 1e-6

    # Stacked T/R/U where VLM labels Total as 'total' and Rural/Urban as 'data'
    tru_mixed = {
        "columns": [
            {"col_index": 0, "printed_col_num": "1", "header_path": ["Location Code"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Total Population", "Persons"]},
            {"col_index": 2, "printed_col_num": "3", "header_path": ["Total Population", "Males"]},
            {"col_index": 3, "printed_col_num": "4", "header_path": ["Total Population", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "total", "group_path": ["District A"], "row_label": "Total", "cells": ["01", "1000", "520", "480"]},
            {"row_index": 1, "row_type": "data", "group_path": ["District A"], "row_label": "Rural", "cells": ["01", "800", "415", "385"]},
            {"row_index": 2, "row_type": "data", "group_path": ["District A"], "row_label": "Urban", "cells": ["01", "200", "105", "95"]},
        ],
    }
    rep = reconcile_table(tru_mixed)
    assert rep.failed == 0
    assert any(c.rule == "vertical_tru_total" and c.status == "pass" for c in rep.checks)
    assert all(0 not in c.col_indices for c in rep.checks if c.rule.startswith("vertical_"))

    # Partial age distribution missing upper buckets (like n0049 vs n0085 Mahome 5/9 cols) must NOT divide by partial sum
    partial_cnt = {
        "table_title": "No. II.A",
        "source_scan_pages": [49],
        "columns": [
            {"col_index": 0, "printed_col_num": "11", "header_path": ["Mahomedans", "Not exceeding 1 year."]},
            {"col_index": 1, "printed_col_num": "12", "header_path": ["Mahomedans", "Above 1 and not exceeding 6 years."]},
            {"col_index": 2, "printed_col_num": "13", "header_path": ["Mahomedans", "Above 6 and not exceeding 12 years."]},
            {"col_index": 3, "printed_col_num": "14", "header_path": ["Mahomedans", "Above 12 and not exceeding 20 years."]},
            {"col_index": 4, "printed_col_num": "15", "header_path": ["Mahomedans", "Above 20 and not exceeding 30 years."]},
        ],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Dhulia Males", "cells": ["100", "380", "390", "370", "485"]}],
    }
    partial_pct = {
        "table_title": "No. II.B",
        "source_scan_pages": [85],
        "columns": [
            {"col_index": 0, "printed_col_num": "11", "header_path": ["Mahomedans", "Percentage", "Not exceeding 1 year."]},
            {"col_index": 1, "printed_col_num": "12", "header_path": ["Mahomedans", "Percentage", "Above 1 and not exceeding 6 years."]},
            {"col_index": 2, "printed_col_num": "13", "header_path": ["Mahomedans", "Percentage", "Above 6 and not exceeding 12 years."]},
            {"col_index": 3, "printed_col_num": "14", "header_path": ["Mahomedans", "Percentage", "Above 12 and not exceeding 20 years."]},
            {"col_index": 4, "printed_col_num": "15", "header_path": ["Mahomedans", "Percentage", "Above 20 and not exceeding 30 years."]},
        ],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Dhulia Males", "cells": ["3·36", "15·02", "15·43", "14·59", "19·25"]}],
    }
    assert reconcile_cross_tables([partial_cnt, partial_pct]) == []


def test_merge_band_tables_sex_label_prefix_and_vertical_cont_guard() -> None:
    """Fix G2 band2x 12-row duplication ('Females..' vs '2. Sangli .. Females.') & unsafe contd stitching."""
    from openindica_census.stitch import can_continue_vertically, merge_band_tables

    cols = [{"col_index": i, "printed_col_num": str(i + 1), "header_path": ["Hindoos", f"A{i}"]} for i in range(4)]
    top = {
        "columns": cols,
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["1. Miraj"], "row_label": "1. Miraj .. { Males ..", "cells": ["4·65", "17·95", "16·80", "14·00"]},
            {"row_index": 1, "row_type": "data", "group_path": ["1. Miraj"], "row_label": "Females..", "cells": ["5·42", "17·28", "14·45", "13·98"]},
            {"row_index": 2, "row_type": "data", "group_path": ["2. Sangli"], "row_label": "2. Sangli .. .. { Males ..", "cells": ["4·47", "12·88", "14·87", "14·67"]},
            {"row_index": 3, "row_type": "data", "group_path": ["2. Sangli"], "row_label": "Females..", "cells": ["4·15", "12·81", "13·94", "13·97"]},
        ],
    }
    bot = {
        "columns": cols,
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. Miraj .. Females..", "cells": ["5·42", "17·28", "14·45", "13·98"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "2. Sangli .. Males ..", "cells": ["4·47", "12·88", "14·87", "14·67"]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "2. Sangli .. Females.", "cells": ["4·15", "12·81", "13·94", "13·97"]},
            {"row_index": 3, "row_type": "total", "group_path": [], "row_label": "Total..", "cells": ["18·69", "60·92", "60·06", "56·62"]},
        ],
    }
    merged = merge_band_tables(top, bot)
    assert len(merged["rows"]) == 5

    # Distinct column schemas must NOT stitch just because next_title mentions 'contd'
    t_a = {
        "table_title": "Table A",
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["Population"]}],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "X", "cells": ["10"]}],
    }
    t_b = {
        "table_title": "Table B—contd.",
        "columns": [{"col_index": 0, "printed_col_num": "9", "header_path": ["Revenue Rs."]}],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Y", "cells": ["20"]}],
    }
    assert can_continue_vertically(t_a, t_b) is False

    # Headerless continuation with a distinct non-continuation title must NOT stitch onto previous table
    t_headerless_titled = {
        "table_title": "Summary of Cattle",
        "columns": [{"col_index": 0, "printed_col_num": "1", "header_path": ["1"]}],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Z", "cells": ["30"]}],
    }
    assert can_continue_vertically(t_a, t_headerless_titled) is False


def test_local_pdf_urls_healed_ledger_ddi_and_stitched_crop_coords(tmp_path: Path) -> None:
    """Ensure local --pdf volumes never emit archive.org URLs, export healed_cells_ledger, document .d/.e, and crop page-local rows."""
    import duckdb
    from PIL import Image, ImageDraw

    from openindica_census.paddle_client import _norm_cell_val

    assert _norm_cell_val("") == ""
    assert _norm_cell_val("..") == "0"

    pdf_url = "https://censusindia.gov.in/nada/index.php/catalog/1234"
    pages_dir = tmp_path / "pages"
    paddle_dir = pages_dir / "paddle"
    scans_dir = tmp_path / "scans"
    for d in (pages_dir, paddle_dir, scans_dir):
        d.mkdir(parents=True)

    # Create two 400x600 synthetic scans with top-vs-bottom visual markers to verify crop Y offset
    for sp in (1, 2):
        im = Image.new("RGB", (400, 600), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        dr.rectangle([20, 120, 380, 380], fill=(20, 200, 20))  # green in upper/middle of page
        dr.rectangle([20, 420, 380, 560], fill=(200, 20, 20))  # red near bottom of page
        im.save(scans_dir / f"n{sp:04d}.jpg")

    (tmp_path / "volume_metadata.json").write_text(
        json.dumps(
            {
                "doc_id": "pca_local_1961",
                "bibliographic": {"title": "Census 1961 PCA Local Test"},
                "source": {"repository": "Census Digital Library", "identifier": "pca_local_1961", "item_url": pdf_url},
            }
        ),
        encoding="utf-8",
    )

    cols = [
        {"col_index": 0, "printed_col_num": "1", "header_path": ["Hindoos", "Males"]},
        {"col_index": 1, "printed_col_num": "2", "header_path": ["Hindoos", "Females"]},
        {"col_index": 2, "printed_col_num": "3", "header_path": ["Hindoos", "Total"]},
    ]
    # Page 1: 29 dummy rows + subtotal so Page 2's row 0 starts a fresh block at stitched row_index=30!
    p1_rows = [
        {"row_index": i, "row_type": "data", "group_path": [], "row_label": f"Town {i}", "cells": ["10", "10", "20"]}
        for i in range(29)
    ] + [
        {"row_index": 29, "row_type": "subtotal", "group_path": [], "row_label": "Page 1 Subtotal", "cells": ["290", "290", "580"]}
    ]
    # Page 2: row 0 has an OCR slip (12 vs 15) healable by 2D Paddle witness; row 1 has unhealed mismatch at TOP of page 2
    p2_rows = [
        {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Wullah", "cells": ["12", "20", "35"]},
        {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Alpha", "cells": ["40", "20", "55"]},
        {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["55", "40", "90"]},
    ]
    for sp, pp, rlist in ((1, "1", p1_rows), (2, "2", p2_rows)):
        (pages_dir / f"n{sp:04d}.json").write_text(
            json.dumps(
                {
                    "ia_id": "pca_local_1961",
                    "scan_page": sp,
                    "source_page_url": f"{pdf_url}#page={sp}",
                    "tiers_used": ["tier1_ember", "tier2_gemini_flash"] if sp == 2 else ["tier1_ember"],
                    "extraction": {
                        "page_class": "statistical_table_single",
                        "printed_page_number": pp,
                        "table_title": "Table I" if sp == 1 else "Table I—contd.",
                        "is_facing_spread_half": "none",
                        "prose_text": "",
                        "columns": cols,
                        "rows": rlist,
                        "footnotes": ["* Local note."],
                    },
                }
            ),
            encoding="utf-8",
        )
    html_p2 = (
        "<table><tr><th>Town</th><th>Males</th><th>Females</th><th>Total</th></tr>"
        "<tr><td>Wullah</td><td>15</td><td>20</td><td>35</td></tr>"
        "<tr><td>Alpha</td><td>40</td><td>20</td><td>55</td></tr>"
        "<tr><td>Total</td><td>55</td><td>40</td><td>90</td></tr></table>"
    )
    (paddle_dir / "n0002.paddle.json").write_text(
        json.dumps(
            {
                "model": "PaddleOCR-VL-1.8",
                "blocks": [{"block_label": "table", "block_bbox": [0, 0, 400, 600], "block_content": html_p2}],
                "table_blocks": [{"block_label": "table", "block_bbox": [0, 0, 400, 600], "block_content": html_p2}],
                "markdown_text": html_p2,
            }
        ),
        encoding="utf-8",
    )

    qa = assemble_volume("pca_local_1961", tmp_path)
    rel = tmp_path / "release"

    assert qa["backup_escalated_pages"] == 1
    assert qa["flash_escalated_pages"] == 1
    assert qa["paddle_2d_healed_cells"] == 1

    # No archive.org URLs leaked anywhere on local PDF outputs
    for fname in ("volume_full.md", "volume_narrative.md", "volume_reader.html", "verification_report.html", "verification_queue.csv", "indicator_definitions.jsonl", "geography_entities.csv", "paddle_ocr/witness_comparison.csv"):
        txt = (rel / fname).read_text(encoding="utf-8")
        assert "archive.org/details/pca_local_1961" not in txt, f"Hardcoded archive.org URL leaked into {fname}"

    # 2D Paddle healed ledger exists and records old_raw -> healed_raw
    hl_path = rel / "paddle_ocr" / "healed_cells_ledger.csv"
    assert hl_path.is_file()
    hl_rows = list(csv.DictReader(hl_path.open(encoding="utf-8")))
    assert len(hl_rows) == 1
    assert hl_rows[0]["old_raw"] == "12" and hl_rows[0]["healed_raw"] == "15"
    assert "archive.org" not in hl_rows[0]["source_page_url"]

    con = duckdb.connect(str(rel / "volume.duckdb"), read_only=True)
    try:
        assert con.execute("SELECT COUNT(*) FROM paddle_healed_cells").fetchone()[0] == 1
    finally:
        con.close()

    # DDI & README document .d and .e extended missing codes
    ddi_txt = (rel / "ddi_codebook.xml").read_text(encoding="utf-8")
    assert ".d" in ddi_txt and ".e" in ddi_txt
    readme_txt = (rel / "README.md").read_text(encoding="utf-8")
    assert ".d" in readme_txt and ".e" in readme_txt

    # Verification queue crop for Alpha (stitched row_index=31, page-local row 1 of 3 on n0002)
    # must hit near the TOP of page 2 (green marker), NOT bottom (red marker)!
    vq_rows = list(csv.DictReader((rel / "verification_queue.csv").open(encoding="utf-8")))
    alpha_item = next(r for r in vq_rows if r["row_label"] == "Alpha")
    assert alpha_item["crop_relpath"] == "crops/n0002_fail_r1.jpg"
    with Image.open(rel / alpha_item["crop_relpath"]) as cim:
        px = cim.convert("RGB").getpixel((cim.width // 2, int(cim.height * 0.65)))
    assert px[1] > px[0] + 50, f"Crop sampled wrong Y region (expected green top, got RGB={px})"


def test_parent_only_summary_cols_errata_col_isolation_and_stale_errata_pruning(
    tmp_path: Path,
) -> None:
    """Regression test for 1951 multi-era discoveries:
    1. Top-down tables must check `row_type in ('subtotal', 'total', 'grand_total')` header blocks,
       while skipping parent-only summary columns whose child cells are 100% blank `""` (no bogus `0.0` fails).
    2. An erratum on column A of `(scan_page, row_index, rule)` must NOT suppress an unresolved
       math failure on column B of the same row from `verification_queue.csv`.
    3. `_remap_errata_to_assembled_tables` must prune stale Stage-1 errata that no longer fail reconciliation.
    """
    from openindica_census.export import export_volume_release
    from openindica_census.pipeline import _remap_errata_to_assembled_tables

    tbl = {
        "page_class": "statistical_table_single",
        "printed_page_number": "234",
        "table_title": "ANNEXURE II — Livelihood Classes 1951 & 1931",
        "is_facing_spread_half": "none",
        "prose_text": "",
        "source_scan_pages": [241],
        "columns": [
            {"col_index": 0, "printed_col_num": 2, "header_path": ["1951 Census", "Total number"]},
            {"col_index": 1, "printed_col_num": 4, "header_path": ["1951 Census", "Self-supporting"]},
            {"col_index": 2, "printed_col_num": 7, "header_path": ["1931 Census", "Total number"]},
        ],
        "rows": [
            {
                "row_index": 0,
                "source_scan_page": 241,
                "source_row_index": 0,
                "row_type": "total",
                "group_path": ["EAST INDIA"],
                "row_label": "EAST INDIA",
                # col 0 has genuine OCR discrepancy (1000 vs 600+500=1100), col 1 has confirmed print err (300 vs 198),
                # col 2 is a 1931 parent-only summary attribute (69,726,495) with blank "" children!
                "cells": ["1,000", "300", "69,726,495"],
            },
            {
                "row_index": 1,
                "source_scan_page": 241,
                "source_row_index": 1,
                "row_type": "data",
                "group_path": ["EAST INDIA"],
                "row_label": "LIVELIHOOD CLASS I",
                "cells": ["600", "120", ""],
            },
            {
                "row_index": 2,
                "source_scan_page": 241,
                "source_row_index": 2,
                "row_type": "data",
                "group_path": ["EAST INDIA"],
                "row_label": "Do. II",
                "cells": ["500", "78", ""],
            },
        ],
        "footnotes": [],
    }

    rep = reconcile_table(tbl)
    col2_checks = [c for c in rep.checks if c.col_indices == [2]]
    assert col2_checks == [], f"Parent-only blank-child summary col should not fail against 0.0: {col2_checks}"
    failed_cols = sorted(c.col_indices[0] for c in rep.checks if c.status == "fail")
    assert failed_cols == [0, 1], f"Top-down `row_type='total'` block should check cols 0 and 1: {rep.checks}"

    raw_errata = [
        {
            "scan_page": 241,
            "printed_page": "234",
            "row_index": 0,
            "source_row_index": 0,
            "row_label": "EAST INDIA",
            "col_indices": [1],
            "column_header": "1951 Census > Self-supporting",
            "rule": "vertical_group_subtotal",
            "printed_value": 300.0,
            "expected_value": 198.0,
            "diff": -102.0,
            "classification": "confirmed_source_print_error",
            "evidence": "Corroborated +102 print error on col 1",
            "source_page_url": "https://censusindia.gov.in/nada/index.php/catalog/28409#page=241",
        },
        {
            "scan_page": 241,
            "printed_page": "234",
            "row_index": 0,
            "source_row_index": 0,
            "row_label": "EAST INDIA",
            "col_indices": [2],
            "column_header": "1931 Census > Total number",
            "rule": "vertical_group_subtotal",
            "printed_value": 69726495.0,
            "expected_value": 0.0,
            "diff": -69726495.0,
            "classification": "confirmed_source_print_error",
            "evidence": "Stale bogus 0.0 erratum from blank children",
            "source_page_url": "https://censusindia.gov.in/nada/index.php/catalog/28409#page=241",
        },
    ]

    remapped = _remap_errata_to_assembled_tables(
        raw_errata, [tbl], ia_id="census_1951", start_scan=241
    )
    assert len(remapped) == 1
    assert remapped[0]["col_indices"] == [1]

    out_rel = tmp_path / "release"
    qa = export_volume_release(
        ia_id="census_1951",
        ordered_records=[
            {
                "ia_id": "census_1951",
                "scan_page": 241,
                "source_page_url": "https://censusindia.gov.in/nada/index.php/catalog/28409#page=241",
                "extraction": tbl,
            }
        ],
        assembled_tables=[tbl],
        out_dir=out_rel,
        volume_meta={
            "source": {
                "identifier": "census_1951",
                "item_url": "https://censusindia.gov.in/nada/index.php/catalog/28409",
            }
        },
        errata=remapped,
    )
    assert qa["confirmed_print_errors"] == 1
    assert qa["unresolved_discrepancies"] == 1, (
        "Erratum on col [1] must not suppress unresolved failure on col [0]!"
    )


def test_pca_non_exhaustive_headers_codex_parity_tru_topdown_and_gutter_alignment() -> None:
    """Regression test for 1961 & 1981 Union PCA discoveries:
    1. `detect_cross_religion_groups` must NOT sum non-exhaustive PCA indicators
       (`Scheduled Castes + Scheduled Tribes + Literate & educated persons`) or financial columns
       (`Gross Municipal Income`) against `Total Population`, while still matching real religion partitions.
    2. Top-down State `T/R/U` header triples (`ASSAM`, `BIHAR`) must NOT roll up the *preceding*
       State's districts backwards in `vertical_group_subtotal`.
    3. `parse_census_number` must parse period-before-comma thousands typos (`38.116,082` -> `38116082.0`).
    4. `can_pair_facing_spread` must reject odd->even overleaf pairs (`(5)` + `(6)`) and accept
       even->odd spreads (`(4)` + `(5)`, `(18)` + `(19)`) with `v_first_col=4` or right-margin labels.
    5. `pair_facing_spread` must align recto `T/R/U` rows 1-to-1 onto spine-populated verso rows
       when auxiliary `(a)` area rows leave trailing verso gutter columns blank.
    """
    from openindica_census.reconcile import detect_cross_religion_groups
    from openindica_census.stitch import can_pair_facing_spread, stitch_facing_spread

    # 1. Non-exhaustive PCA columns vs real religion partition
    pca_cols = [
        {"col_index": 0, "header_path": ["Total Population", "Persons"]},
        {"col_index": 1, "header_path": ["Scheduled Castes", "Persons"]},
        {"col_index": 2, "header_path": ["Scheduled Tribes", "Persons"]},
        {"col_index": 3, "header_path": ["Literate & educated persons", "Persons"]},
    ]
    assert detect_cross_religion_groups(pca_cols) == []

    town_cols = [
        {"col_index": 0, "header_path": ["Total Population", "Males"]},
        {"col_index": 1, "header_path": ["Christians", "Males"]},
        {"col_index": 2, "header_path": ["Others", "Males"]},
        {"col_index": 3, "header_path": ["Gross Municipal Income", "Males"]},
    ]
    assert detect_cross_religion_groups(town_cols) == []

    rel_cols = [
        {"col_index": 0, "header_path": ["Total Population", "Persons"]},
        {"col_index": 1, "header_path": ["Hindus", "Persons"]},
        {"col_index": 2, "header_path": ["Muslims", "Persons"]},
        {"col_index": 3, "header_path": ["Christians", "Persons"]},
    ]
    assert detect_cross_religion_groups(rel_cols) == [(0, [1, 2, 3])]

    # 2. Top-down State T/R/U header must not sum preceding State's districts backwards
    tru_tbl = {
        "columns": [{"col_index": 0, "header_path": ["Total Population", "Persons"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["ASSAM"], "row_label": "9 Khasi T", "cells": ["100"]},
            {"row_index": 1, "row_type": "data", "group_path": ["ASSAM"], "row_label": "9 Khasi R", "cells": ["80"]},
            {"row_index": 2, "row_type": "data", "group_path": ["ASSAM"], "row_label": "9 Khasi U", "cells": ["20"]},
            {"row_index": 3, "row_type": "subtotal", "group_path": ["BIHAR"], "row_label": "BIHAR T", "cells": ["5000"]},
            {"row_index": 4, "row_type": "data", "group_path": ["BIHAR"], "row_label": "BIHAR R", "cells": ["4500"]},
            {"row_index": 5, "row_type": "data", "group_path": ["BIHAR"], "row_label": "BIHAR U", "cells": ["500"]},
        ],
    }
    rep_tru = reconcile_table(tru_tbl)
    assert rep_tru.failed == 0, f"BIHAR T must not sum ASSAM districts backwards: {rep_tru.checks}"
    assert rep_tru.passed == 2

    # 3. Period-before-comma thousands separator typo (`38.116,082` on 1981 West Bengal)
    pc_wb = parse_census_number("38.116,082")
    assert pc_wb.value == 38116082.0

    # 4. Codex parity law: (4)+(5) and (18)+(19) pair; (5)+(6) overleaf NEVER pairs
    p4 = {
        "page_class": "statistical_table_single",
        "is_facing_spread_half": "none",
        "printed_page_number": "( 4 )",
        "table_title": "UNION PRIMARY",
        "columns": [{"col_index": 0, "printed_col_num": "4", "header_path": ["Area"]}],
        "rows": [{"row_index": 0, "row_type": "data", "row_label": "Total", "cells": ["100"]}],
    }
    p5 = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "( 5 )",
        "table_title": "CENSUS ABSTRACT",
        "columns": [{"col_index": 0, "printed_col_num": "7", "header_path": ["Persons"]}],
        "rows": [{"row_index": 0, "row_type": "data", "row_label": "INDIA", "cells": ["500"]}],
    }
    p6 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "( 6 )",
        "table_title": "UNION PRIMARY",
        "columns": [{"col_index": 0, "printed_col_num": "13", "header_path": ["Workers"]}],
        "rows": [{"row_index": 0, "row_type": "data", "row_label": "", "cells": ["200"]}],
    }
    assert can_pair_facing_spread(p4, p5) is True
    assert can_pair_facing_spread(p5, p6) is False

    p18 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "( 18 )",
        "table_title": "UNION PRIMARY",
        "columns": [{"col_index": 0, "printed_col_num": "13", "header_path": ["Workers"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "row_label": "Total", "cells": ["300"]},
            {"row_index": 1, "row_type": "data", "row_label": "Rural", "cells": ["200"]},
            {"row_index": 2, "row_type": "data", "row_label": "Urban", "cells": ["100"]},
        ],
    }
    p19 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "( 19 )",
        "table_title": "CENSUS ABSTRACT",
        "columns": [{"col_index": 0, "printed_col_num": "16", "header_path": ["Cultivators"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "row_label": "16 Rajasthan", "cells": ["150"]},
            {"row_index": 1, "row_type": "data", "row_label": "", "cells": ["120"]},
            {"row_index": 2, "row_type": "data", "row_label": "", "cells": ["30"]},
        ],
    }
    assert can_pair_facing_spread(p18, p19) is True

    # 5. Gutter-populated row alignment when auxiliary (a) rows leave trailing verso cols blank
    verso_61 = {
        "page_class": "statistical_table_single",
        "printed_page_number": "14",
        "table_title": "UNION PRIMARY",
        "columns": [
            {"col_index": 0, "printed_col_num": "3", "header_path": ["Area"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
            {"col_index": 2, "printed_col_num": "7", "header_path": ["Total Population", "Males"]},
            {"col_index": 3, "printed_col_num": "8", "header_path": ["Total Population", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "row_label": "9 Khasi T", "cells": ["(a) 5,546", "462", "240", "222"]},
            {"row_index": 1, "row_type": "data", "row_label": "9 Khasi R", "cells": ["(b) 5,554", "354", "180", "174"]},
            {"row_index": 2, "row_type": "data", "row_label": "9 Khasi U", "cells": ["5,543", "108", "60", "48"]},
            {"row_index": 3, "row_type": "data", "row_label": "9 Khasi U", "cells": ["11", "", "", ""]},
            {"row_index": 4, "row_type": "data", "row_label": "BIHAR T", "cells": ["(a) 67,196", "46455", "23301", "23154"]},
        ],
    }
    recto_61 = {
        "page_class": "statistical_table_spread_recto",
        "printed_page_number": "15",
        "table_title": "CENSUS ABSTRACTS",
        "columns": [
            {"col_index": 0, "printed_col_num": "9", "header_path": ["Scheduled Castes", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "row_label": "", "cells": ["415"]},
            {"row_index": 1, "row_type": "data", "row_label": "", "cells": ["261"]},
            {"row_index": 2, "row_type": "data", "row_label": "", "cells": ["154"]},
            {"row_index": 3, "row_type": "data", "row_label": "", "cells": ["6536875"]},
        ],
    }
    stitched_61, _ = stitch_facing_spread(verso_61, recto_61)
    assert stitched_61["rows"][3]["cells"][-1] == ""
    assert stitched_61["rows"][4]["cells"][-1] == "6536875"


def test_layer1_tru_cell_col_ab_stagger_dot_speck_and_integer_period_thousands() -> None:
    """Regression test for Layer 1 multi-era structural parsers:
    1. `(a) 1,232,561` / `(b) 5,554` parse numeric value + `(a)`/`(b)` footnote_marker.
    2. Stray leading dot-speck before space/comma-grouped integer (`. 2,938` on 1951 Ajmer) parses as `2938.0`.
    3. Period-for-comma thousands (`55.157`, `2,907.911`) parses as integer ONLY when `is_integer_count=True`
       (never on area/rate/% columns where `55.157` stays `55.157`).
    4. `_tru_sector_token` inspects the `Total Rural Urban` column (`cells[0]`) when `row_label` lacks `T/R/U`.
    5. `validate_and_coerce_extraction` realigns 4-row staggered `(a)`/`(b)` area blocks so `(a)` stays on
       its own row and `T, R, U` align across Area, Houses, and Population.
    """
    from openindica_census.prompts import validate_and_coerce_extraction

    pc_b = parse_census_number("(b) 5,554")
    assert pc_b.value == 5554.0 and pc_b.footnote_marker == "(b)"

    pc_speck = parse_census_number(". 2,938")
    assert pc_speck.value == 2938.0

    # Integer count vs area decimal preservation
    assert parse_census_number("55.157", is_integer_count=True).value == 55157.0
    assert parse_census_number("2,907.911", is_integer_count=True).value == 2907911.0
    assert parse_census_number("55.157", is_integer_count=False).value == 55.157

    # T/R/U token in cells[0] under 'Total Rural Urban' column (e.g. 1961 n0090 / n0094)
    tru_cell_tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "36", "header_path": ["Workers", "In Construction", "Persons"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Area in Km2"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "total", "group_path": ["INDIA"], "row_label": "INDIA", "cells": ["T", "2,059.479", "55.157"]},
            {"row_index": 1, "row_type": "data", "group_path": ["INDIA"], "row_label": "", "cells": ["R", "1,095,138", "50.000"]},
            {"row_index": 2, "row_type": "data", "group_path": ["INDIA"], "row_label": "", "cells": ["U", "964,341", "5.157"]},
            {"row_index": 3, "row_type": "subtotal", "group_path": ["ANDHRA PRADESH"], "row_label": "ANDHRA PRADESH", "cells": ["T", "220,250", "10.0"]},
            {"row_index": 4, "row_type": "data", "group_path": ["ANDHRA PRADESH"], "row_label": "", "cells": ["R", "130,129", "8.0"]},
            {"row_index": 5, "row_type": "data", "group_path": ["ANDHRA PRADESH"], "row_label": "", "cells": ["U", "90,121", "2.0"]},
        ],
    }
    rep_cell_tru = reconcile_table(tru_cell_tbl)
    assert rep_cell_tru.failed == 0, f"Expected 0 failures with cells[0] T/R/U & integer/area distinction: {rep_cell_tru.checks}"
    assert rep_cell_tru.passed == 4

    # 4-row staggered (a)/(b) area block realignment (1961 n0098)
    raw_staggered = {
        "page_class": "statistical_table_single",
        "printed_page_number": "14",
        "table_title": "UNION PRIMARY",
        "is_facing_spread_half": "none",
        "prose_text": "",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Area in Sq. miles"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["No. of houses"]},
            {"col_index": 3, "printed_col_num": "5", "header_path": ["No. of households"]},
            {"col_index": 4, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
            {"col_index": 5, "printed_col_num": "7", "header_path": ["Total Population", "Males"]},
            {"col_index": 6, "printed_col_num": "8", "header_path": ["Total Population", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "subtotal", "group_path": ["BIHAR"], "row_label": "9 Khasi Hills . . T", "cells": ["T", "(a) 5,546", "", "", "462,152", "240,548", "221,604"]},
            {"row_index": 1, "row_type": "data", "group_path": ["BIHAR"], "row_label": "9 Khasi Hills . . R", "cells": ["R", "(b) 5,554", "95,923", "100,118", "353,557", "179,384", "174,173"]},
            {"row_index": 2, "row_type": "data", "group_path": ["BIHAR"], "row_label": "9 Khasi Hills . . U", "cells": ["U", "5,543", "74,514", "77,750", "108,595", "61,164", "47,431"]},
            {"row_index": 3, "row_type": "data", "group_path": ["BIHAR"], "row_label": "9 Khasi Hills . . U", "cells": ["U", "11", "21,409", "22,368", "", "", ""]},
        ],
        "footnotes": [],
    }
    coerced_st, pp_log = validate_and_coerce_extraction(raw_staggered)
    assert any(entry.get("rule") == "realign_staggered_area_ab_block" for entry in pp_log)
    assert coerced_st["rows"][0]["row_type"] == "data"
    assert coerced_st["rows"][1]["row_type"] == "subtotal"
    assert coerced_st["rows"][0]["cells"] == ["", "(a) 5,546", "", "", "", "", ""]
    assert coerced_st["rows"][1]["cells"] == ["T", "(b) 5,554", "95,923", "100,118", "462,152", "240,548", "221,604"]
    assert coerced_st["rows"][3]["cells"] == ["U", "11", "21,409", "22,368", "108,595", "61,164", "47,431"]
    rep_st = reconcile_table(coerced_st)
    assert rep_st.failed == 0 and rep_st.passed == 10


def test_layer3_stitched_recto_and_stage_b_blind_witness_crop_healing(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Regression test for Layer 3 blind high-res crop adjudication on stitched spreads:
    1. Prompts sent to Stage A (Ember) and Stage B (Flash) are 100% blind (never contain expected values).
    2. Label-less recto half (`n0002`) heals when Stage A Ember repeats its 1-digit bias (`908,354`)
       and Stage B blind Flash witness reads the true digit (`908,254`), reducing stitched-table failures
       and preserving `pre_heal_cells`.
    3. Candidate witness readings that do NOT strictly reduce stitched math failures (`9,999`) are rejected
       and never falsely stamped as `confirmed_source_print_error`.
    4. When BOTH Ember and Stage B Flash independently confirm all participating cells of a real printer
       slip (`16,726 != 14,805 + 1,127`), `confirmed_source_print_error` is emitted.
    """
    from PIL import Image

    from openindica_census.llm_clients import ExtractionResult, GeminiFlashClient, MuseEmberClient
    from openindica_census.pipeline import SCHEMA_PATH, _verify_errata_with_zoomed_crops
    from openindica_census.prompts import load_schema

    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key")
    monkeypatch.setenv("OPENINDICA_API_KEY", "test-fake-ember-key")

    scans_dir = tmp_path / "scans"
    pages_dir = tmp_path / "pages"
    crops_dir = tmp_path / "stage1" / "crops"
    raw_dir = tmp_path / "stage1" / "raw"
    for d in (scans_dir, pages_dir, crops_dir, raw_dir):
        d.mkdir(parents=True, exist_ok=True)

    for sp in (1, 2):
        im_sp = Image.new("RGB", (1200, 1600), (250, 250, 250))
        im_sp.save(scans_dir / f"n{sp:04d}.jpg", quality=90)
        im_sp.save(scans_dir / f"n{sp:04d}_w3000.jpg", quality=90)

    verso_ext = {
        "page_class": "statistical_table_spread_verso",
        "printed_page_number": "16",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "is_facing_spread_half": "verso_left",
        "prose_text": "",
        "source_scan_pages": [1],
        "columns": [
            {"col_index": 0, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["ANDHRA"], "row_label": "10 Anantapur T", "cells": ["1,767,464"]},
            {"row_index": 1, "row_type": "data", "group_path": ["ANDHRA"], "row_label": "10 Anantapur R", "cells": ["1,459,837"]},
            {"row_index": 2, "row_type": "data", "group_path": ["ANDHRA"], "row_label": "10 Anantapur U", "cells": ["307,627"]},
            {"row_index": 3, "row_type": "data", "group_path": ["BIHAR"], "row_label": "1 Patna R", "cells": ["2,500,000"]},
            {"row_index": 4, "row_type": "data", "group_path": ["BIHAR"], "row_label": "2 Gaya R", "cells": ["3,100,000"]},
        ],
        "footnotes": [],
    }
    recto_ext = {
        "page_class": "statistical_table_spread_recto",
        "printed_page_number": "17",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "is_facing_spread_half": "recto_right",
        "prose_text": "",
        "source_scan_pages": [2],
        "columns": [
            {"col_index": 0, "printed_col_num": "33", "header_path": ["In Manufacturing", "Persons"]},
            {"col_index": 1, "printed_col_num": "34", "header_path": ["In Manufacturing", "Males"]},
            {"col_index": 2, "printed_col_num": "35", "header_path": ["In Manufacturing", "Females"]},
        ],
        "rows": [
            # Row 0: col 0 has 1-digit Ember OCR slip "908,354" (true on scan is "908,254" = 600,000 + 308,254, and 708,254 + 200,000)
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["908,354", "600,000", "308,254"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["708,254", "470,000", "238,254"]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "", "cells": ["200,000", "130,000", "70,000"]},
            # Row 3: genuine 1961 Patna printer error (16,726 != 14,805 + 1,127) -> both witnesses confirm!
            {"row_index": 3, "row_type": "data", "group_path": [], "row_label": "", "cells": ["16,726", "14,805", "1,127"]},
            # Row 4: discrepancy (20,000 != 15,000 + 4,000) where Stage B proposes wrong digit "9,999" -> MUST REJECT!
            {"row_index": 4, "row_type": "data", "group_path": [], "row_label": "", "cells": ["20,000", "15,000", "4,000"]},
        ],
        "footnotes": [],
    }

    records = [
        {"ia_id": "pca_1961", "scan_page": 1, "cost_usd": 0.01, "image_provenance": {"crops": []}, "extraction": verso_ext},
        {"ia_id": "pca_1961", "scan_page": 2, "cost_usd": 0.01, "image_provenance": {"crops": []}, "extraction": recto_ext},
    ]
    for rec in records:
        (pages_dir / f"n{rec['scan_page']:04d}.json").write_text(json.dumps(rec), encoding="utf-8")

    seen_prompts: list[str] = []

    def _fake_ember_extract(self: Any, img: Any, **kwargs: Any) -> ExtractionResult:
        seen_prompts.append(f"{kwargs.get('system_prompt', '')}\n{kwargs.get('user_prompt', '')}")
        # Stage A Ember repeats its own full-page reading (bias on row 0: still "908,354")
        payload = json.loads(json.dumps(recto_ext))
        return ExtractionResult(
            content=json.dumps(payload),
            parsed_json=payload,
            model="muse-ember-1.1",
            finish_reason="stop",
            input_tokens=100,
            output_tokens=50,
            cached_tokens=0,
            reasoning_tokens=0,
            cost_usd=0.001,
            latency_s=0.1,
            raw_response={},
        )

    def _fake_flash_extract(self: Any, img: Any, **kwargs: Any) -> ExtractionResult:
        seen_prompts.append(f"{kwargs.get('system_prompt', '')}\n{kwargs.get('user_prompt', '')}")
        payload = json.loads(json.dumps(recto_ext))
        # Row 0: independent Flash witness reads true digit "908,254"!
        payload["rows"][0]["cells"][0] = "908,254"
        # Row 3: independent Flash witness confirms real printer error ("16,726", "14,805", "1,127")
        # Row 4: independent Flash witness hallucinates "9,999" (15,000 + 9,999 = 24,999 != 20,000 -> must be rejected!)
        payload["rows"][4]["cells"][2] = "9,999"
        return ExtractionResult(
            content=json.dumps(payload),
            parsed_json=payload,
            model="gemini-3.8-flash",
            finish_reason="STOP",
            input_tokens=100,
            output_tokens=50,
            cached_tokens=0,
            reasoning_tokens=0,
            cost_usd=0.002,
            latency_s=0.1,
            raw_response={},
        )

    monkeypatch.setattr(MuseEmberClient, "extract_pil_image", _fake_ember_extract)
    monkeypatch.setattr(GeminiFlashClient, "extract_pil_image", _fake_flash_extract)

    schema = load_schema(SCHEMA_PATH)
    _verify_errata_with_zoomed_crops(
        ia_id="pca_1961",
        ordered_records=records,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        crops_dir=crops_dir,
        raw_dir=raw_dir,
        schema=schema,
        backup_model="flash",
        workers=1,
    )

    # 1. Anti-Goodharting blind prompt check: expected numbers never leaked into any VLM prompt
    assert seen_prompts, "Expected zoomed crop VLM calls"
    for pr in seen_prompts:
        assert "908,254" not in pr and "908254" not in pr
        assert "15,932" not in pr and "19,000" not in pr

    # 2. Label-less recto row 0 col 0 healed via Stage B blind Flash witness & pre_heal_cells recorded!
    r0 = records[1]["extraction"]["rows"][0]
    assert r0["cells"][0] == "908,254"
    assert r0.get("healed_cols") == [0]
    assert r0.get("pre_heal_cells") == {"0": "908,354"}

    # 3. Anti-Goodharting rejection: bogus "9,999" on row 4 rejected; "4,000" preserved verbatim!
    r4 = records[1]["extraction"]["rows"][4]
    assert r4["cells"][2] == "4,000"
    assert not r4.get("healed_cols")

    # 4. Row 3 corroborated by both Ember and Flash -> 1 confirmed_source_print_error (and row 4 NOT marked print error)
    errs = records[1].get("confirmed_errata") or []
    assert len(errs) == 1
    assert errs[0]["source_row_index"] == 3
    assert errs[0]["classification"] == "confirmed_source_print_error"

    # 5. Spine-split "Number per" / "10,000 of General Population" non-additive rate headers & 15+ col crop mapping
    from openindica_census.pipeline import _map_crop_cols_to_table

    assert is_non_additive_column({"header_path": ["1931", "Number per", "Total classified population"]})
    assert is_non_additive_column({"header_path": ["Population", "Census", "10,000 of General Population", "Earners"]})
    assert not is_non_additive_column({"header_path": ["1951 Census", "Total number"]})

    wide_cols = [
        {"col_index": i, "printed_col_num": str(i + 9), "header_path": [f"G{i // 3}", ("Persons", "Males", "Females")[i % 3]]}
        for i in range(24)
    ]
    sliced_crop_cols = [
        {"col_index": j, "printed_col_num": "", "header_path": ["Workers", ("Total", "Males", "Females")[(10 + j) % 3]]}
        for j in range(7)
    ]
    assert _map_crop_cols_to_table(wide_cols, sliced_crop_cols, hint_cols=[12, 13, 14]) == [10, 11, 12, 13, 14, 15, 16]


def test_verifier_audit_fixes_topdown_datatype_ab_guard_jbig2_and_crop_bounds(
    tmp_path: Path,
) -> None:
    """Regression test for the 5 defects caught by the Independent Skeptical Verifier:
    1. Top-down State/Zone summary rows mis-tagged `row_type='data'` (`Travancore-Cochin`) are checked
       when their normalized `row_label` matches the `group_path` of >=2 following non-T/R/U child rows.
    2. Spine-straddling `['1931', 'Number per', ...]` -> `['Population', 'Earners']` repairs recto header
       to include `'Number per'` so per-10,000 rate columns are not summed vertically.
    3. `_apply_safe_crop_diff_edits` never overwrites a cell carrying footnote `(a)` with a `(b)`/unmarked value.
    4. When `jbig2_detected=True`, errata corroboration requires 3rd-family PaddleOCR sidecar confirmation
       of the printed summary figure (`302` retained; uncorroborated `49,900` pruned).
    5. `_ensure_crop_thumbnail` trims low-contrast reverse-side bleed-through below the real table body,
       and `_write_volume_excel` parses period-for-comma integer count columns identically to Parquet/DuckDB.
    """
    import numpy as np
    import openpyxl
    from PIL import Image

    from openindica_census.export import _ensure_crop_thumbnail, _write_volume_excel
    from openindica_census.pipeline import (
        _apply_safe_crop_diff_edits,
        _remap_errata_to_assembled_tables,
    )
    from openindica_census.stitch import stitch_facing_spread

    # 1 & 2. Top-down `row_type='data'` summary row + spine-straddling `Number per` rate header
    verso_51 = {
        "page_class": "statistical_table_spread_verso",
        "printed_page_number": "244",
        "table_title": "ANNEXURE II",
        "is_facing_spread_half": "verso_left",
        "source_scan_pages": [251],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["1951 Census", "Total number"]},
            {"col_index": 1, "printed_col_num": "8", "header_path": ["1931", "Number per", "Total classified population"]},
        ],
        "rows": [
            # Mis-tagged row_type="data" on Travancore-Cochin with +100,000 error (9,380,425 vs 9,280,425)
            {"row_index": 0, "row_type": "data", "group_path": ["Travancore-Cochin"], "row_label": "Travancore-Cochin", "cells": ["9,380,425", "3,714"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Travancore-Cochin"], "row_label": "LIVELIHOOD CLASS I", "cells": ["5,000,000", "2,000"]},
            {"row_index": 2, "row_type": "data", "group_path": ["Travancore-Cochin"], "row_label": "Do. II", "cells": ["4,280,425", "1,720"]},
        ],
        "footnotes": [],
    }
    recto_51 = {
        "page_class": "statistical_table_spread_recto",
        "printed_page_number": "245",
        "table_title": "ANNEXURE II",
        "is_facing_spread_half": "recto_right",
        "source_scan_pages": [252],
        "columns": [
            {"col_index": 0, "printed_col_num": "9", "header_path": ["Population", "Earners"]},
            {"col_index": 1, "printed_col_num": "13", "header_path": ["Active Workers", "1951 Census", "Secondary of Self-supporting"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["2,943", "302"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1,500", "200"]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "", "cells": ["1,490", "192"]},
        ],
        "footnotes": [],
    }
    stitched_51, _ = stitch_facing_spread(verso_51, recto_51)
    assert is_non_additive_column(stitched_51["columns"][2]), (
        f"Recto col 'Population > Earners' should inherit 'Number per': {stitched_51['columns'][2]}"
    )
    rep_51 = reconcile_table(stitched_51)
    failed_cols_51 = sorted(c.col_indices[0] for c in rep_51.checks if c.status == "fail")
    assert failed_cols_51 == [0, 3], (
        f"Should catch Travancore-Cochin col 0 (+100k) and col 3 (302 vs 392) while skipping rate cols 1 & 2: {rep_51.checks}"
    )

    # 3. Never overwrite `(a)` Surveyor General cell with `(b)` figure in `_apply_safe_crop_diff_edits`
    orig_row_a = {"row_index": 2, "row_type": "data", "row_label": "18 Warangal T", "cells": ["T", "(a) 4,988"]}
    plan_a = {
        "local_cols": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Area in Sq. miles"]},
        ],
        "local_col_indices": [1],
        "pos_list": [0],
        "target_local_ridxs": [2],
        "page_rows_by_idx": {2: orig_row_a},
        "page_pos_by_ridx": {2: 0},
    }
    crop_tbl_b = {
        "columns": plan_a["local_cols"],
        "rows": [{"row_index": 0, "row_type": "data", "row_label": "18 Warangal T", "cells": ["T", "(b) 4,956"]}],
    }
    agreed_a, has_diffs_a, pending_a = _apply_safe_crop_diff_edits(plan_a, crop_tbl_b, "crops/test.png")
    assert agreed_a is False and has_diffs_a is False and pending_a == []

    # 4. JBIG2 guard: `jbig2_detected=True` routes unhealed discrepancies to verification_queue (0 false errata),
    # while non-JBIG2 camera scans (`jbig2_detected=False`) retain corroborated print errors.
    cand_errata = [
        {"scan_page": 251, "row_index": 0, "source_row_index": 0, "row_label": "Travancore-Cochin", "col_indices": [0], "rule": "vertical_group_subtotal", "printed_value": 9380425.0, "expected_value": 9280425.0, "diff": -100000.0, "classification": "confirmed_source_print_error"},
        {"scan_page": 252, "row_index": 0, "source_row_index": 0, "row_label": "Travancore-Cochin", "col_indices": [3], "rule": "vertical_group_subtotal", "printed_value": 302.0, "expected_value": 392.0, "diff": 90.0, "classification": "confirmed_source_print_error"},
    ]
    assert _remap_errata_to_assembled_tables(
        cand_errata, [stitched_51], ia_id="c1951", start_scan=251, jbig2_detected=True
    ) == []
    assert len(
        _remap_errata_to_assembled_tables(
            cand_errata, [stitched_51], ia_id="c1951", start_scan=251, jbig2_detected=False
        )
    ) == 2

    # 5a. Bleed-through Y-trimming in `_ensure_crop_thumbnail`
    scans_bt = tmp_path / "scans"
    scans_bt.mkdir()
    arr = np.full((2000, 1400, 3), 210, dtype=np.uint8)
    # Dark real printed table rows from y=320..1200 (with green marker near y=1120 for row 18 of 20)
    for r_i in range(20):
        yy = 360 + r_i * 42
        arr[yy : yy + 10, 180:1220] = (30, 30, 30)
    arr[1100:1150, 180:1220] = (10, 140, 20)  # Dark green marker at real bottom rows!
    # Faint bleed-through from y=1250..1840 (gray=185, only 25 darker than 210 paper!)
    arr[1300:1820, 180:1220] = (185, 185, 185)
    Image.fromarray(arr).save(scans_bt / "n0086.jpg", quality=92)

    out_rel = tmp_path / "rel"
    rel_p, _ = _ensure_crop_thumbnail(
        out_dir=out_rel,
        scans_dir=scans_bt,
        scan_page=86,
        row_index=18,
        total_rows=20,
        col_index=3,
        n_cols=6,
        kind="gutter",
        table_y_bounds=(0.16, 0.92),
    )
    with Image.open(out_rel / rel_p) as cim:
        c_arr = np.asarray(cim.convert("RGB"))
        # Crop must retain full width (not slice right half) and capture the dark-green real row 18!
        green_dominance = (c_arr[:, :, 1].astype(int) - c_arr[:, :, 0].astype(int)).max()
        assert green_dominance > 60, f"Bleed-through inflated yb_px and missed real row 18 (max G-R={green_dominance})"

    # 5b. Excel `is_integer_count` parity for period-for-comma thousands (`55.157` -> `55157`)
    xlsx_path = tmp_path / "test_vol.xlsx"
    xl_tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "7", "header_path": ["Total Population", "Persons"]},
            {"col_index": 1, "printed_col_num": "4", "header_path": ["Area in Km2"]},
        ],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "INDIA", "cells": ["55.157", "55.157"]}],
    }
    m_entry = {"table_id": "t001", "scan_pages": [1], "printed_pages": "1", "table_title": "T", "columns": 2, "rows": 1, "checks_passed": 0, "checks_failed": 0, "pass_rate": None, "status": "unchecked", "illegible_count": 0}
    _write_volume_excel(
        xlsx_path,
        volume_meta={},
        qa_report={},
        tables_manifest=[m_entry],
        errata_rows=[],
        geo_rows=[],
        table_export_items=[{"table_id": "t001", "table": xl_tbl, "manifest_entry": m_entry, "tidy_rows_full": []}],
    )
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb[wb.sheetnames[-1]]
    vals = [ws.cell(row=r, column=c).value for r in range(1, ws.max_row + 1) for c in range(1, ws.max_column + 1)]
    assert 55157 in vals and 55.157 in vals, f"Expected integer 55157 for Persons and float 55.157 for Area: {vals}"






