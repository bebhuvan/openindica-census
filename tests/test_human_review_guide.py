"""Tests for the Post-Extraction Human Reviewer Package:
- Priority Tier classification (`P1_ILLEGIBLE`, `P2_WITNESS_SPLIT_MATH_FAIL`, `P3_PRINTED_ERRATUM_CANDIDATE`)
- Multi-spread & multi-page `participating_scan_pages` attribution via `resolve_cell_provenance`
- `release/HUMAN_REVIEW_GUIDE.md` (Executive Triage, 15-Second Protocol, Page Hotspot Table, Page-by-Page `[ ]` Checklist, >400-item scale guard)
- Backward-compatible enriched `release/verification_queue.csv`
- `Reviewer_Checklist` tab right after `Overview_QA` in `release/volume_tables.xlsx`
- Collapsible `Human Review Checklist` triage card & table in `release/volume_reader.html`
- Full `MANIFEST.sha256`, `datapackage.json`, and `croissant.json` registration
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

import openpyxl
from PIL import Image

from openindica_census.export import export_volume_release
from openindica_census.reconcile import CheckResult, ReconciliationReport
from openindica_census.stitch import (
    stitch_facing_spread,
    stitch_horizontal_spread_chain,
)


def _make_scan_jpeg(path: Path, width: int = 800, height: int = 1200) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (width, height), (246, 245, 240))
    im.save(path, format="JPEG", quality=85)


def test_human_review_package_p1_p2_p3_multispread_and_all_artifacts(
    tmp_path: Path,
) -> None:
    """Verify P1/P2/P3 classification, N-spread provenance, HUMAN_REVIEW_GUIDE.md, enriched CSV, Excel Reviewer_Checklist, HTML reader triage, and MANIFEST.sha256."""
    vol_dir = tmp_path / "review_pkg_vol"
    rel_dir = vol_dir / "release"
    scans_dir = vol_dir / "scans"
    paddle_dir = vol_dir / "pages" / "paddle"
    paddle_dir.mkdir(parents=True, exist_ok=True)

    for sp in range(54, 60):
        _make_scan_jpeg(scans_dir / f"n{sp:04d}.jpg")

    def _make_half(
        sp: int,
        printed_p: str,
        half: str,
        pnum_start: int,
        cat_name: str,
        rows_cells: list[tuple[str, str, list[str]]],
    ) -> dict[str, Any]:
        is_verso = half == "verso"
        cols: list[dict[str, Any]] = []
        if is_verso:
            cols.append(
                {
                    "col_index": 0,
                    "printed_col_num": "2",
                    "header_path": ["Total Rural Urban"],
                }
            )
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
                    "printed_page": printed_p,
                    "group_path": ["1 Andhra Pradesh"],
                    "row_label": lbl if is_verso else "",
                    "cells": ([tru, *nums] if is_verso else nums),
                }
            )
        return {
            "page_class": f"statistical_table_spread_{half}",
            "is_facing_spread_half": half,
            "table_title": "UNION PRIMARY CENSUS ABSTRACT",
            "printed_page_number": printed_p,
            "source_scan_pages": [sp],
            "columns": cols,
            "rows": rows,
            "footnotes": ["* Includes special enumerated population."],
        }

    # Build a 3-spread horizontally chained table across scans 54..59 (printed pp. 50..55):
    # - Spread 1 (54, 55):
    #   * n0054 (Total Population): Row 0 T = 2500 (1300+1200), Row 1 R = 1800 (950+850), Row 2 U = 780 (430+350)
    #     -> Vertical T/R/U fail on Col 1..2 (T=2500 vs R+U=2580, delta=-80) because VLM misread Row 2 U Persons/Males as 780/430 while Paddle read 700/350 (P2 vertical witness split!)
    #   * n0055 (Total Workers): Row 0 T = 1000 (600+400), Row 1 R = 700 (420+280), Row 2 U = 300 (180+120)
    # - Spread 2 (56, 57):
    #   * n0056 (I Cultivators): Row 0 T = 600 (360+240), Row 1 R = 420 (250+170), Row 2 U = 180 (110+70)
    #   * n0057 (II Agricultural Labourers): Row 0 T = 400 (240+160), Row 1 R = 285 (170+110 -> P3 both VLM & Paddle read 285 != 280, delta=+5!), Row 2 U = 120 (70+50)
    # - Spread 3 (58, 59):
    #   * n0058 (Literates): Row 0 T = 900 (500+400), Row 1 R = 600 (330+270), Row 2 U = ['211,07[illegible]', '170', '130'] -> P1_ILLEGIBLE on n0058 (Paddle reads '300')!
    #   * n0059 (X Non-workers): Row 0 T = 1900 (700+800 -> M+F fail & cross-spread Total Pop 2500 == Workers 1000 + Non-workers 1900 fail! Paddle reads '1500' on n0059 -> P2 cross-spread witness split!),
    #     Row 1 R = 1100 (530+570), Row 2 U = 400 (170+230)
    p54 = _make_half(
        54,
        "50",
        "verso",
        3,
        "Total Population",
        [
            ("1. Srikakulam T", "T", ["2,500", "1,300", "1,200"]),
            ("R", "R", ["1,800", "950", "850"]),
            ("U", "U", ["780", "430", "350"]),
        ],
    )
    p55 = _make_half(
        55,
        "51",
        "recto",
        6,
        "Total Workers (I-IX)",
        [
            ("", "T", ["1,000", "600", "400"]),
            ("", "R", ["700", "420", "280"]),
            ("", "U", ["300", "180", "120"]),
        ],
    )
    p56 = _make_half(
        56,
        "52",
        "verso",
        9,
        "I Cultivators",
        [
            ("1. Srikakulam T", "T", ["600", "360", "240"]),
            ("R", "R", ["420", "250", "170"]),
            ("U", "U", ["180", "110", "70"]),
        ],
    )
    p57 = _make_half(
        57,
        "53",
        "recto",
        12,
        "II Agricultural Labourers",
        [
            ("", "T", ["400", "240", "160"]),
            ("", "R", ["285", "170", "110"]),
            ("", "U", ["120", "70", "50"]),
        ],
    )
    p58 = _make_half(
        58,
        "54",
        "verso",
        15,
        "Literate and Educated Persons",
        [
            ("1. Srikakulam T", "T", ["900", "500", "400"]),
            ("R", "R", ["600", "330", "270"]),
            ("U", "U", ["211,07[illegible]", "170", "130"]),
        ],
    )
    p59 = _make_half(
        59,
        "55",
        "recto",
        18,
        "X Non-workers",
        [
            ("", "T", ["1,900", "700", "800"]),
            ("", "R", ["1,100", "530", "570"]),
            ("", "U", ["400", "170", "230"]),
        ],
    )

    sp1, _ = stitch_facing_spread(p54, p55)
    sp2, _ = stitch_facing_spread(p56, p57)
    sp3, _ = stitch_facing_spread(p58, p59)
    chained, _ = stitch_horizontal_spread_chain([sp1, sp2, sp3])
    assert len(chained) == 1

    # Write Paddle sidecars:
    # - n0054: Row 2 ('U') reads '700', '350', '350' (disagrees with VLM '780', '430' -> P2 on vertical_tru_total!)
    # - n0057: Row 1 ('R') ALSO reads '285', '170', '110' (agrees with VLM on all digits -> P3_PRINTED_ERRATUM_CANDIDATE!)
    # - n0058: Row 2 ('U') reads '300' where VLM had '211,07[illegible]' -> inline witness hint on P1_ILLEGIBLE!
    # - n0059: Row 0 ('T') reads '1,500', '700', '800' where VLM had '1,900' -> P2 on horizontal_m_plus_f AND cross-spread horizontal_split_total (scans 54, 55, 59)!
    paddle_specs = [
        (
            54,
            True,
            [
                ["1. Srikakulam T", "T", "2,500", "1,300", "1,200"],
                ["R", "R", "1,800", "950", "850"],
                ["U", "U", "700", "350", "350"],
            ],
        ),
        (
            55,
            False,
            [
                ["1,000", "600", "400", "T", "1. Srikakulam"],
                ["700", "420", "280", "R", ""],
                ["300", "180", "120", "U", ""],
            ],
        ),
        (
            56,
            True,
            [
                ["1. Srikakulam T", "T", "600", "360", "240"],
                ["R", "R", "420", "250", "170"],
                ["U", "U", "180", "110", "70"],
            ],
        ),
        (
            57,
            False,
            [
                ["400", "240", "160", "T", "1. Srikakulam"],
                ["285", "170", "110", "R", ""],
                ["120", "70", "50", "U", ""],
            ],
        ),
        (
            58,
            True,
            [
                ["1. Srikakulam T", "T", "900", "500", "400"],
                ["R", "R", "600", "330", "270"],
                ["U", "U", "300", "170", "130"],
            ],
        ),
        (
            59,
            False,
            [
                ["1,500", "700", "800", "T", "1. Srikakulam"],
                ["1,100", "530", "570", "R", ""],
                ["400", "170", "230", "U", ""],
            ],
        ),
    ]
    for sp, is_v, body_rows in paddle_specs:
        hdr = (
            "<tr><th>Unit</th><th>T/R/U</th><th>P</th><th>M</th><th>F</th></tr>"
            if is_v
            else "<tr><th>P</th><th>M</th><th>F</th><th>T/R/U</th><th>Unit</th></tr>"
        )
        trs = "".join(
            "<tr>" + "".join(f"<td>{c}</td>" for c in br) + "</tr>" for br in body_rows
        )
        html_s = f"<table>{hdr}{trs}</table>"
        (paddle_dir / f"n{sp:04d}.paddle.json").write_text(
            json.dumps(
                {
                    "model": "PaddleOCR-VL-1.8",
                    "image_size": [800, 1200],
                    "blocks": [
                        {
                            "block_label": "table",
                            "block_bbox": [40, 160, 760, 960],
                            "block_content": html_s,
                        }
                    ],
                    "table_blocks": [
                        {
                            "block_label": "table",
                            "block_bbox": [40, 160, 760, 960],
                            "block_content": html_s,
                        }
                    ],
                    "markdown_text": html_s,
                }
            ),
            encoding="utf-8",
        )

    records = [
        {"scan_page": sp, "extraction": half_tbl, "cost_usd": 0.0}
        for sp, half_tbl in (
            (54, p54),
            (55, p55),
            (56, p56),
            (57, p57),
            (58, p58),
            (59, p59),
        )
    ]
    vmeta = {
        "doc_id": "census_1971_review_test",
        "bibliographic": {
            "title": "Census of India 1971 — Union Primary Census Abstract",
            "publication_year": 1974,
        },
        "source": {
            "repository": "Census Digital Library",
            "identifier": "census_1971_review_test",
            "item_url": "https://censusindia.gov.in/nada/index.php/catalog/32529",
        },
    }

    qa = export_volume_release(
        ia_id="census_1971_review_test",
        ordered_records=records,
        assembled_tables=chained,
        out_dir=rel_dir,
        volume_meta=vmeta,
        scans_dir=scans_dir,
        paddle_dir=paddle_dir,
    )

    # 1. Verify QA_REPORT.json records review_tier_counts accurately
    assert "review_tier_counts" in qa
    tiers = qa["review_tier_counts"]
    assert tiers["P1_ILLEGIBLE"] == 1
    assert tiers["P2_WITNESS_SPLIT_MATH_FAIL"] >= 3
    assert tiers["P3_PRINTED_ERRATUM_CANDIDATE"] >= 1
    assert tiers["total"] == (
        tiers["P1_ILLEGIBLE"]
        + tiers["P2_WITNESS_SPLIT_MATH_FAIL"]
        + tiers["P3_PRINTED_ERRATUM_CANDIDATE"]
    )

    # 2. Enriched verification_queue.csv keeps all 13 legacy columns AND adds reviewer-workflow columns
    vq_path = rel_dir / "verification_queue.csv"
    assert vq_path.is_file()
    with vq_path.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fnames = list(reader.fieldnames or [])
        vq_rows = list(reader)

    legacy_cols = [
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
    ]
    for lc in legacy_cols:
        assert lc in fnames, f"Missing legacy verification_queue.csv column: {lc}"

    new_cols = [
        "priority_tier",
        "printed_page",
        "group_path",
        "participating_scan_pages",
        "paddle_disagreements",
        "what_to_verify",
        "reviewer_decision",
        "reviewer_corrected_value",
        "reviewer_notes",
    ]
    for nc in new_cols:
        assert nc in fnames, f"Missing reviewer-workflow column: {nc}"

    assert len(vq_rows) == tiers["total"]

    # Check P1_ILLEGIBLE item on Spread 3 verso (scan_page=58, printed_page='54')
    p1_rows = [r for r in vq_rows if r["priority_tier"] == "P1_ILLEGIBLE"]
    assert len(p1_rows) == 1
    p1 = p1_rows[0]
    assert p1["item_type"] == "illegible_cell"
    assert p1["scan_page"] == "58"
    assert p1["printed_page"] == "54"
    assert p1["group_path"] == "1 Andhra Pradesh"
    assert "n0058_gutter_" in p1["crop_relpath"]
    assert (rel_dir / p1["crop_relpath"]).is_file()
    assert "300" in p1["paddle_disagreements"]

    # Check multi-spread P2_WITNESS_SPLIT_MATH_FAIL item spanning scans 54, 55, 59 (Total Pop == Workers + Non-workers)
    cross_spread_p2 = [
        r
        for r in vq_rows
        if r["priority_tier"] == "P2_WITNESS_SPLIT_MATH_FAIL"
        and "54" in r["participating_scan_pages"].split(";")
        and "59" in r["participating_scan_pages"].split(";")
    ]
    assert len(cross_spread_p2) >= 1
    csp2 = cross_spread_p2[0]
    assert set(csp2["participating_scan_pages"].split(";")) == {"54", "55", "59"}
    assert "scan p. 59" in csp2["paddle_disagreements"]
    assert "1,900" in csp2["paddle_disagreements"] and "1,500" in csp2["paddle_disagreements"]

    # Check vertical addend P2_WITNESS_SPLIT_MATH_FAIL item (vertical_tru_total on n0054 where addend row 2 'U' disagreed)
    vert_p2 = [
        r
        for r in vq_rows
        if r["priority_tier"] == "P2_WITNESS_SPLIT_MATH_FAIL"
        and r["rule"] == "vertical_tru_total"
    ]
    assert len(vert_p2) >= 1
    assert any("780" in r["paddle_disagreements"] and "700" in r["paddle_disagreements"] for r in vert_p2)

    # Check P3_PRINTED_ERRATUM_CANDIDATE on Spread 2 recto (n0057, printed_page='53', 285 != 170 + 110)
    p3_rows = [
        r
        for r in vq_rows
        if r["priority_tier"] == "P3_PRINTED_ERRATUM_CANDIDATE"
        and r["scan_page"] == "57"
    ]
    assert len(p3_rows) >= 1
    p3 = p3_rows[0]
    assert p3["printed_page"] == "53"
    assert p3["paddle_disagreements"] == ""
    assert (
        "confirmed_historical_erratum" in p3["what_to_verify"]
        or "erratum" in p3["what_to_verify"].lower()
    )

    # 3. Verify HUMAN_REVIEW_GUIDE.md content & structure
    guide_path = rel_dir / "HUMAN_REVIEW_GUIDE.md"
    assert guide_path.is_file()
    guide_md = guide_path.read_text(encoding="utf-8")
    assert "Census of India 1971 — Union Primary Census Abstract" in guide_md
    assert "`census_1971_review_test`" in guide_md
    assert "`P1_ILLEGIBLE`" in guide_md
    assert "`P2_WITNESS_SPLIT_MATH_FAIL`" in guide_md
    assert "`P3_PRINTED_ERRATUM_CANDIDATE`" in guide_md
    assert "15-Second Human Reviewer Protocol" in guide_md
    assert "confirmed_historical_erratum" in guide_md
    assert "- [ ]" in guide_md
    # <= 400 items: 100% of items must appear as Markdown checkboxes
    assert guide_md.count("- [ ]") == tiers["total"]
    assert "crops/n0058_gutter_" in guide_md
    assert "crops/n0059_fail_" in guide_md
    assert (rel_dir / "crops").is_dir()
    for crop_p in (rel_dir / "crops").glob("*.jpg"):
        assert crop_p.stat().st_size > 0

    # 4. Verify Reviewer_Checklist tab in volume_tables.xlsx right after Overview_QA
    xlsx_path = rel_dir / "volume_tables.xlsx"
    wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    try:
        assert wb.sheetnames[0] == "Overview_QA"
        assert wb.sheetnames[1] == "Reviewer_Checklist"
        ws_rev = wb["Reviewer_Checklist"]
        rev_rows = list(ws_rev.iter_rows(values_only=True))
        rev_headers = [str(x) for x in rev_rows[0]]
        assert "priority_tier" in rev_headers
        assert "what_to_verify" in rev_headers
        assert "reviewer_decision" in rev_headers
        assert "reviewer_corrected_value" in rev_headers
        assert "reviewer_notes" in rev_headers
        assert len(rev_rows) - 1 == tiers["total"]
    finally:
        wb.close()

    # 5. Verify collapsible Human Review Checklist card & table in volume_reader.html
    reader_html = (rel_dir / "volume_reader.html").read_text(encoding="utf-8")
    assert 'id="human-review-checklist"' in reader_html
    assert "Human Review Checklist" in reader_html
    assert "HUMAN_REVIEW_GUIDE.md" in reader_html
    assert f"#{chained[0].get('table_id') or 'census_1971_review_test_t001_n0054'}" in reader_html

    # 6. Verify datapackage.json, croissant.json, README.md, and MANIFEST.sha256 include HUMAN_REVIEW_GUIDE.md
    dp = json.loads((rel_dir / "datapackage.json").read_text(encoding="utf-8"))
    dp_paths = {r["path"] for r in dp["resources"]}
    assert "HUMAN_REVIEW_GUIDE.md" in dp_paths

    cr = json.loads((rel_dir / "croissant.json").read_text(encoding="utf-8"))
    cr_urls = {d.get("contentUrl") for d in cr["distribution"]}
    assert "HUMAN_REVIEW_GUIDE.md" in cr_urls

    assert "HUMAN_REVIEW_GUIDE.md" in (rel_dir / "README.md").read_text(encoding="utf-8")

    manifest_entries: dict[str, str] = {}
    for line in (rel_dir / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, rpath = line.split("  ", 1)
            manifest_entries[rpath] = digest
    assert "HUMAN_REVIEW_GUIDE.md" in manifest_entries
    for rpath, expected_sha in manifest_entries.items():
        actual_sha = hashlib.sha256((rel_dir / rpath).read_bytes()).hexdigest()
        assert actual_sha == expected_sha, f"SHA-256 mismatch for {rpath}"


def test_human_review_guide_scale_guard_over_400_items(tmp_path: Path) -> None:
    """When total review items > 400, HUMAN_REVIEW_GUIDE.md includes Page Hotspot Summary + 100% P1 + top 200 P2/P3, while CSV & Excel list 100% uncapped."""
    rel_dir = tmp_path / "colonial_scale" / "release"

    cols = [
        {"col_index": 0, "printed_col_num": "1", "header_path": ["Population", "Males"]},
        {"col_index": 1, "printed_col_num": "2", "header_path": ["Population", "Females"]},
        {"col_index": 2, "printed_col_num": "3", "header_path": ["Population", "Total"]},
    ]
    rows: list[dict[str, Any]] = []
    # 12 P1_ILLEGIBLE rows + 420 math failure rows = 432 total items (> 400 threshold)
    for idx in range(12):
        rows.append(
            {
                "row_index": idx,
                "row_type": "data",
                "source_scan_page": 10 + (idx % 3),
                "printed_page": str(10 + (idx % 3)),
                "group_path": ["Poona"],
                "row_label": f"Village Ill {idx}",
                "cells": ["[illegible]", "10", "20"],
            }
        )
    for idx in range(12, 432):
        rows.append(
            {
                "row_index": idx,
                "row_type": "data",
                "source_scan_page": 10 + (idx % 6),
                "printed_page": str(10 + (idx % 6)),
                "group_path": ["Poona"],
                "row_label": f"Village Fail {idx}",
                "cells": ["10", "10", "25"],
            }
        )

    tbl = {
        "page_class": "statistical_table_single",
        "table_title": "Colonial Village Census",
        "printed_page_number": "10-15",
        "source_scan_pages": [10, 11, 12, 13, 14, 15],
        "columns": cols,
        "rows": rows,
        "footnotes": [],
    }
    records = [
        {
            "scan_page": sp,
            "extraction": {
                "page_class": "statistical_table_single",
                "printed_page_number": str(sp),
                "table_title": "Colonial Village Census",
                "columns": cols,
                "rows": [],
            },
            "cost_usd": 0.0,
        }
        for sp in range(10, 16)
    ]

    qa = export_volume_release(
        ia_id="colonial_1872_scale",
        ordered_records=records,
        assembled_tables=[tbl],
        out_dir=rel_dir,
    )
    assert qa["review_tier_counts"]["P1_ILLEGIBLE"] == 12
    assert qa["review_tier_counts"]["total"] == 432

    guide_md = (rel_dir / "HUMAN_REVIEW_GUIDE.md").read_text(encoding="utf-8")
    assert "Page Hotspot Summary" in guide_md
    assert "verification_queue.csv" in guide_md
    assert "Reviewer_Checklist" in guide_md
    # All 12 P1_ILLEGIBLE + top 200 P2/P3 = 212 checkboxes in Markdown guide
    assert guide_md.count("- [ ]") == 212
    assert guide_md.count("**[P1]**") == 12

    # Meanwhile verification_queue.csv and volume_tables.xlsx Reviewer_Checklist hold 100% (432 rows)
    vq_rows = list(csv.DictReader((rel_dir / "verification_queue.csv").open(encoding="utf-8")))
    assert len(vq_rows) == 432

    wb = openpyxl.load_workbook(rel_dir / "volume_tables.xlsx", read_only=True)
    try:
        ws_rev = wb["Reviewer_Checklist"]
        assert ws_rev.max_row == 433  # 1 header + 432 items
    finally:
        wb.close()


def test_human_review_guide_zero_items_and_unlisted_illegible_fallback(
    tmp_path: Path,
) -> None:
    """Clean 100%-passing volumes render a 0-item closure guide, and any [illegible] cell omitted from custom reconciler illegible_cells is still captured as P1_ILLEGIBLE."""
    clean_rel = tmp_path / "clean_vol" / "release"
    cols = [
        {"col_index": 0, "printed_col_num": "1", "header_path": ["Males"]},
        {"col_index": 1, "printed_col_num": "2", "header_path": ["Females"]},
        {"col_index": 2, "printed_col_num": "3", "header_path": ["Total"]},
    ]
    clean_tbl = {
        "page_class": "statistical_table_single",
        "table_title": "Clean Table",
        "printed_page_number": "1",
        "source_scan_pages": [1],
        "columns": cols,
        "rows": [
            {
                "row_index": 0,
                "row_type": "data",
                "group_path": ["Kerala"],
                "row_label": "Trivandrum",
                "cells": ["50", "50", "100"],
            }
        ],
    }
    qa_clean = export_volume_release(
        ia_id="clean_1981",
        ordered_records=[{"scan_page": 1, "extraction": clean_tbl, "cost_usd": 0.0}],
        assembled_tables=[clean_tbl],
        out_dir=clean_rel,
    )
    assert qa_clean["review_tier_counts"] == {
        "P1_ILLEGIBLE": 0,
        "P2_WITNESS_SPLIT_MATH_FAIL": 0,
        "P3_PRINTED_ERRATUM_CANDIDATE": 0,
        "total": 0,
    }
    clean_md = (clean_rel / "HUMAN_REVIEW_GUIDE.md").read_text(encoding="utf-8")
    assert "0" in clean_md and "- [ ]" not in clean_md

    # Custom reconciler omitting rep.illegible_cells on a table that physically contains '[illegible]'
    fallback_rel = tmp_path / "fallback_vol" / "release"
    ill_tbl = {
        "page_class": "statistical_table_single",
        "table_title": "Custom Reconciler Table",
        "printed_page_number": "7",
        "source_scan_pages": [7],
        "columns": cols,
        "rows": [
            {
                "row_index": 0,
                "row_type": "data",
                "group_path": ["Bombay"],
                "row_label": "Thana",
                "cells": ["[illegible]", "40", "90"],
            }
        ],
    }

    def _incomplete_reconciler(_tbl: dict[str, Any]) -> ReconciliationReport:
        return ReconciliationReport(
            n_columns=3,
            n_rows=1,
            width_mismatches=[],
            illegible_cells=[],  # Intentionally omitted to test fallback scanner!
            checks=[
                CheckResult(
                    rule="horizontal_m_plus_f",
                    status="fail",
                    row_index=0,
                    row_label="Thana",
                    col_indices=[0, 1, 2],
                    computed=40.0,
                    printed=90.0,
                    diff=-50.0,
                )
            ],
        )

    qa_fb = export_volume_release(
        ia_id="fb_1872",
        ordered_records=[{"scan_page": 7, "extraction": ill_tbl, "cost_usd": 0.0}],
        assembled_tables=[ill_tbl],
        out_dir=fallback_rel,
        reconcile_fn=_incomplete_reconciler,
    )
    assert qa_fb["review_tier_counts"]["P1_ILLEGIBLE"] == 1
    vq_fb = list(csv.DictReader((fallback_rel / "verification_queue.csv").open(encoding="utf-8")))
    assert any(r["priority_tier"] == "P1_ILLEGIBLE" and r["row_label"] == "Thana" for r in vq_fb)
