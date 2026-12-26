"""Wave 2 regression tests for Partition A (prompts, reconcile, and stitch)."""

from __future__ import annotations

from openindica_census.prompts import load_prompt, validate_and_coerce_extraction
from openindica_census.reconcile import (
    _TIGHT_VERTICAL_RULES,
    _find_tru_sector_col_idx,
    _leaf_header,
    _parse_page_int,
    check_printed_page_continuity,
    detect_cross_religion_groups,
    detect_mf_total_triples,
    expand_ditto_label,
    parse_census_number,
    reconcile_table,
)
from openindica_census.stitch import (
    _parse_int_token,
    can_pair_facing_spread,
    group_columns_by_page_half,
    merge_band_tables,
    resolve_cell_provenance,
    stitch_facing_spread,
    stitch_horizontal_spread_chain,
    stitch_vertical_continuations,
)


def test_prompt_era_and_zero_based_coordinate_canonicalization() -> None:
    """Ensure system prompt covers 1871-72 through 2011 and coordinates canonicalize to 0..N-1."""
    sys_text = load_prompt("census_system_v2")
    assert "1871-72 through 2011" in sys_text.splitlines()[0]

    raw = {
        "page_class": "statistical_table_single",
        "printed_page_number": "( 4 )",
        "table_title": "C-9 RELIGION",
        "is_facing_spread_half": "none",
        "prose_text": "",
        "columns": [
            {"col_index": 1, "printed_col_num": "4", "header_path": ["Total", "Persons"]},
            "invalid_col",
            {"col_index": 5, "printed_col_num": "5", "header_path": ["Total", "Males"]},
            {"col_index": 6, "printed_col_num": "6", "header_path": ["Total", "Females"]},
        ],
        "rows": [
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "India", "cells": ["10", "6", "4"]},
            "invalid_row",
            {"row_index": 9, "row_type": "data", "group_path": [], "row_label": "Bihar", "cells": ["5", "3", "2"]},
        ],
        "footnotes": [],
    }
    coerced, log = validate_and_coerce_extraction(raw)
    assert [c["col_index"] for c in coerced["columns"]] == [0, 1, 2]
    assert [r["row_index"] for r in coerced["rows"]] == [0, 1]
    assert raw["columns"][0]["col_index"] == 1  # input not mutated
    assert any(entry.get("rule") == "canonicalize_col_index" for entry in log)
    assert any(entry.get("rule") == "canonicalize_row_index" for entry in log)


def test_parsed_cell_is_blank_and_anti_phantom_zero_checks() -> None:
    """Distinguish structural blank '' from printed nil, skipping all-blank phantom checks."""
    pc_blank = parse_census_number("")
    assert pc_blank.is_blank is True
    assert pc_blank.is_nil is True
    assert pc_blank.value == 0.0

    pc_ws = parse_census_number("   ")
    assert pc_ws.is_blank is True

    for tok in ("..", ".. ..", "... ... ...", "—", "Nil", "0", "N", "Neg."):
        pc = parse_census_number(tok)
        assert pc.is_blank is False, f"{tok!r} must not be marked is_blank"
        assert pc.value == 0.0

    # Mixed 10 + "" == 10 must still pass, while all-blank "" + "" == "" rows/cols must be skipped
    tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "3", "header_path": ["Area in Sq. miles"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Population", "Persons"]},
            {"col_index": 2, "printed_col_num": "7", "header_path": ["Population", "Males"]},
            {"col_index": 3, "printed_col_num": "8", "header_path": ["Population", "Females"]},
            {"col_index": 4, "printed_col_num": "9", "header_path": ["Folded Band Padding"]},
        ],
        "rows": [
            # 1961 (a) Surveyor General area-only row: blank across Population & Padding
            {"row_index": 0, "row_type": "data", "group_path": ["Assam"], "row_label": "Khasi (a)", "cells": ["(a)5,546", "", "", "", ""]},
            # Populated row with mixed "" for Females (10 + "" == 10) and blank Padding
            {"row_index": 1, "row_type": "data", "group_path": ["Assam"], "row_label": "Khasi R", "cells": ["5,500", "10", "10", "", ""]},
            {"row_index": 2, "row_type": "data", "group_path": ["Assam"], "row_label": "Khasi U", "cells": ["46", "20", "12", "8", ""]},
            {"row_index": 3, "row_type": "total", "group_path": ["Assam"], "row_label": "Total", "cells": ["11,092", "30", "22", "8", ""]},
        ],
    }
    rep = reconcile_table(tbl)
    assert rep.failed == 0
    # Row 0's Population triple is all-blank ("", "", "") -> must NOT have a horizontal_m_plus_f check
    horiz_rows = [c.row_index for c in rep.checks if c.rule == "horizontal_m_plus_f"]
    assert horiz_rows == [1, 2, 3]
    # Col 4 is all-blank ("", "", "", "") -> must NOT emit a vertical_col_sum check
    vert_cols = [c.col_indices[0] for c in rep.checks if c.rule == "vertical_col_sum"]
    assert 4 not in vert_cols
    assert (0, 1) not in rep.checked_coords
    assert (3, 4) not in rep.checked_coords


def test_multi_era_tokens_headers_tight_tru_and_decimal_area() -> None:
    """Verify multi-era cell tokens, bracket noise in headers, tight T/R/U failures, and decimal area."""
    assert parse_census_number(".. ..").is_nil is True
    assert parse_census_number("... ... ...").value == 0.0
    assert parse_census_number("Not obtainable.").is_unavailable is True
    assert parse_census_number("Not obtainable.").value is None
    assert parse_census_number("Information not obtainable.").is_unavailable is True
    p_fn = parse_census_number("(a)5,546")
    assert p_fn.value == 5546.0 and p_fn.footnote_marker == "(a)"

    p_neg = parse_census_number("(-) 13.41")
    assert p_neg.value == -13.41
    assert parse_census_number("( - ) 48.00").value == -48.0
    assert parse_census_number("N").is_nil is True and parse_census_number("N").value == 0.0
    assert parse_census_number("Neg.").is_nil is True and parse_census_number("Neg.").value == 0.0

    p_inf = parse_census_number("∞")
    assert p_inf.is_not_applicable is True and p_inf.value is None

    assert parse_census_number("[ 1,104").value == 1104.0
    assert parse_census_number("| 10,879").value == 10879.0

    # Bracket/punctuation noise in _leaf_header (1971 n0057 'Males]')
    noisy_cols = [
        {"col_index": 0, "header_path": ["Workers", "Persons"]},
        {"col_index": 1, "header_path": ["Workers", "Males]"]},
        {"col_index": 2, "header_path": ["Workers", "[Females"]},
        {"col_index": 3, "header_path": ["Total Rural Urban"]},
    ]
    assert _leaf_header(noisy_cols[1]) == "males"
    assert detect_mf_total_triples(noisy_cols) == [(1, 2, 0)]
    assert _find_tru_sector_col_idx([*noisy_cols[:3], {"header_path": ["Other"]}, noisy_cols[3]]) == 4

    # "vertical_tru_total" in _TIGHT_VERTICAL_RULES flags R and U child rows on failure
    assert "vertical_tru_total" in _TIGHT_VERTICAL_RULES
    tru_fail_tbl = {
        "columns": [{"col_index": 0, "printed_col_num": "5", "header_path": ["Households"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Hyderabad"], "row_label": "14. Hyderabad T", "cells": ["507,611"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Hyderabad"], "row_label": "R", "cells": ["174,043"]},
            {"row_index": 2, "row_type": "data", "group_path": ["Hyderabad"], "row_label": "U", "cells": ["332,068"]},
        ],
    }
    rep_tru = reconcile_table(tru_fail_tbl)
    assert rep_tru.failed == 1
    assert rep_tru.failed_coords == {(0, 0), (1, 0), (2, 0)}

    # Decimal hectare Land-Use table must NOT be silenced into pct_row_positions
    dchb_land_use = {
        "table_title": "AMENITIES AND LAND USE, 1979",
        "columns": [
            {"col_index": i, "printed_col_num": str(15 + i), "header_path": ["Land use (in hectares)", leaf]}
            for i, leaf in enumerate(["Forest", "Unirrigated", "Culturable waste", "Not available"])
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Taluk"], "row_label": "V1", "cells": ["29·13", "100·25", "10·50", "5·12"]},
            {"row_index": 1, "row_type": "data", "group_path": ["Taluk"], "row_label": "V2", "cells": ["34·80", "200·75", "20·25", "4·88"]},
            {"row_index": 2, "row_type": "total", "group_path": ["Taluk"], "row_label": "Total", "cells": ["63·93", "301·00", "30·75", "10·00"]},
        ],
    }
    rep_land = reconcile_table(dchb_land_use)
    assert rep_land.passed == 4 and rep_land.failed == 0


def test_partial_spread_cross_religion_guard() -> None:
    """Reject exhaustive cross-religion sum on partial multi-spread religion tables missing 'Other*'."""
    spread1_cols = [
        {"col_index": 0, "printed_col_num": "4", "header_path": ["Total Population", "Persons"]},
        {"col_index": 1, "printed_col_num": "7", "header_path": ["Hindus", "Persons"]},
        {"col_index": 2, "printed_col_num": "10", "header_path": ["Muslims", "Persons"]},
        {"col_index": 3, "printed_col_num": "13", "header_path": ["Christians", "Persons"]},
        {"col_index": 4, "printed_col_num": "16", "header_path": ["Sikhs", "Persons"]},
    ]
    assert detect_cross_religion_groups(spread1_cols) == []

    full_cols = [
        *spread1_cols,
        {"col_index": 5, "printed_col_num": "19", "header_path": ["Buddhists", "Persons"]},
        {"col_index": 6, "printed_col_num": "22", "header_path": ["Jains", "Persons"]},
        {"col_index": 7, "printed_col_num": "25", "header_path": ["Other religions & persuasions", "Persons"]},
        {"col_index": 8, "printed_col_num": "28", "header_path": ["Religion not stated", "Persons"]},
    ]
    assert detect_cross_religion_groups(full_cols) == [(0, [1, 2, 3, 4, 5, 6, 7, 8])]


def test_urban_agglomeration_hierarchical_checks_and_alpha_i_disambiguation() -> None:
    """Verify U.A. == sum((a)..(j)) and (a) == sum((i),(ii)), distinguishing alphabetic (i) after (h)."""
    ua_tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Area (Km²)"]},
            {"col_index": 2, "printed_col_num": "6", "header_path": ["Population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "14. Hyderabad T", "cells": ["T", "500.0", "1,500"]},
            {"row_index": 1, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "R", "cells": ["R", "400.0", "500"]},
            {"row_index": 2, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "U", "cells": ["U", "100.0", "1,000"]},
            {"row_index": 3, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "Hyderabad Urban Agglomeration", "cells": ["U", "90.0", "950"]},
            {"row_index": 4, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(a) Hyderabad (M. Corp.)", "cells": ["U", "50.0", "600"]},
            {"row_index": 5, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(i) Hyderabad Divn.", "cells": ["U", "N.A.", "450"]},
            {"row_index": 6, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(ii) Secunderabad Divn.", "cells": ["U", "N.A.", "150"]},
            {"row_index": 7, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(b) Secunderabad Cantt.", "cells": ["U", "10.0", "100"]},
            {"row_index": 8, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(c) Malkajgiri (P)", "cells": ["U", "5.0", "30"]},
            {"row_index": 9, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(d) Alwal (P)", "cells": ["U", "5.0", "30"]},
            {"row_index": 10, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(e) Uppal (P)", "cells": ["U", "5.0", "30"]},
            {"row_index": 11, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(f) Balanagar (P)", "cells": ["U", "3.0", "30"]},
            {"row_index": 12, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(g) Fatehnagar (P)", "cells": ["U", "3.0", "30"]},
            {"row_index": 13, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(h) Macha Bolaram (P)", "cells": ["U", "3.0", "30"]},
            {"row_index": 14, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(i) Osmania University", "cells": ["U", "3.0", "40"]},
            {"row_index": 15, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(j) Lalaguda", "cells": ["U", "3.0", "30"]},
            {"row_index": 16, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "Standalone Town (M)", "cells": ["U", "10.0", "50"]},
        ],
    }
    rep = reconcile_table(ua_tbl)
    assert rep.failed == 0
    ua_checks = [c for c in rep.checks if "ua" in c.rule]
    # Expect: (a) == (i)+(ii) on Population (Area N.A. skipped), and UA == (a)..(j) on Area & Population
    assert len(ua_checks) == 3
    assert all(c.status == "pass" for c in ua_checks)


def test_cross_spread_pca_identities_1971_and_1981() -> None:
    """Verify Total Pop == Workers + [Marginal +] Non-workers and Workers == sum(I..IX)."""
    # 1981 condensed 4-category PCA schema
    pca_1981 = {
        "columns": [
            {"col_index": 0, "printed_col_num": "7", "header_path": ["Total population", "Persons"]},
            {"col_index": 1, "printed_col_num": "13", "header_path": ["Main workers", "Total main workers (I—IX)", "Persons"]},
            {"col_index": 2, "printed_col_num": "16", "header_path": ["Main workers", "Cultivators (I)", "Persons"]},
            {"col_index": 3, "printed_col_num": "19", "header_path": ["Main workers", "Agricultural labourers (II)", "Persons"]},
            {"col_index": 4, "printed_col_num": "22", "header_path": ["Main workers", "Household industry [V(a)]", "Persons"]},
            {"col_index": 5, "printed_col_num": "25", "header_path": ["Main workers", "Other workers [III, IV, V(b) and VI to IX]", "Persons"]},
            {"col_index": 6, "printed_col_num": "28", "header_path": ["Marginal workers", "Persons"]},
            {"col_index": 7, "printed_col_num": "31", "header_path": ["Non-workers", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Karnataka"], "row_label": "Total", "cells": ["1000", "400", "150", "100", "30", "120", "50", "550"]},
            # Deliberate -10 error in Main workers (390 != 150+100+30+120 and 1000 != 390+50+550)
            {"row_index": 1, "row_type": "data", "group_path": ["Kerala"], "row_label": "Total", "cells": ["1000", "390", "150", "100", "30", "120", "50", "550"]},
        ],
    }
    rep81 = reconcile_table(pca_1981)
    assert rep81.passed == 2
    assert rep81.failed == 2

    # 1971 10-category PCA schema (V split into V(a) and V(b), X Non-workers)
    cats_71 = [
        "I Cultivators",
        "II Agricultural labourers",
        "III Livestock, forestry",
        "IV Mining and quarrying",
        "V Manufacturing (a) Household industry",
        "V Manufacturing (b) Other than household industry",
        "VI Construction",
        "VII Trade and Commerce",
        "VIII Transport, storage",
        "IX Other services",
    ]
    pca_1971 = {
        "columns": [
            {"col_index": 0, "printed_col_num": "6", "header_path": ["Total population", "Persons"]},
            {"col_index": 1, "printed_col_num": "18", "header_path": ["Workers", "Total workers (I—IX)", "Persons"]},
            *[
                {"col_index": 2 + i, "printed_col_num": str(21 + 3 * i), "header_path": ["Workers", c, "Persons"]}
                for i, c in enumerate(cats_71)
            ],
            {"col_index": 12, "printed_col_num": "51", "header_path": ["Workers", "X Non-workers", "Persons"]},
        ],
        "rows": [
            {
                "row_index": 0,
                "row_type": "data",
                "group_path": ["Andhra Pradesh"],
                "row_label": "17. Adilabad T",
                "cells": ["1000", "450", "100", "80", "20", "10", "30", "40", "15", "55", "25", "75", "550"],
            }
        ],
    }
    rep71 = reconcile_table(pca_1971)
    assert rep71.passed == 2 and rep71.failed == 0


def test_expand_ditto_label_state_machine() -> None:
    """Prevent stale comma-prefix leakage across districts and 'Do, II' self-corruption."""
    # Stale comma-prefix must NOT survive non-comma rows or Total summaries
    _, pref = expand_ditto_label("3. Fort, Esplanade", None)
    assert pref == "3. Fort"
    _, pref = expand_ditto_label("4. Mandvi", pref)
    assert pref == "4. Mandvi"
    _, pref = expand_ditto_label("Total......", pref)
    assert pref is None
    lbl_ahm, pref = expand_ditto_label("1. Ahmedabad City ......", pref)
    assert lbl_ahm == "1. Ahmedabad City ......"
    lbl_camp, pref = expand_ditto_label("Do. Camp*", pref)
    assert lbl_camp == "1. Ahmedabad, Camp*"

    # 1951 LIVELIHOOD CLASS I -> Do. II -> Do, III -> .Do. IV
    _, pref51 = expand_ditto_label("LIVELIHOOD CLASS I", None)
    l2, pref51 = expand_ditto_label("Do. II", pref51)
    l3, pref51 = expand_ditto_label("Do, III", pref51)
    l4, pref51 = expand_ditto_label(".Do. IV", pref51)
    assert (l2, l3, l4) == ("LIVELIHOOD CLASS II", "LIVELIHOOD CLASS III", "LIVELIHOOD CLASS IV")
    assert pref51 == "LIVELIHOOD CLASS"


def test_roman_and_parenthesized_folios() -> None:
    """Support Roman numerals (i..c) and parenthesized/bracketed folios in stitch and reconcile."""
    for fn in (_parse_page_int, _parse_int_token):
        assert fn("( 4 )") == 4
        assert fn("[12]") == 12
        assert fn("(xxii )") == 22
        assert fn("(xxiii)") == 23
        assert fn("xlvii") == 47
        assert fn("c") == 100

    # Roman spread pairing: (xxii ) -> (xxiii) where verso was tagged recto_right
    v_rom = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "(xxii )",
        "table_title": "DISTRIBUTION OF POPULATION",
        "columns": [
            {"col_index": 0, "printed_col_num": "3", "header_path": ["Census Year"]},
            {"col_index": 1, "printed_col_num": "18", "header_path": ["Buddhists", "Population"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "3 DNH", "cells": ["1991", "200"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "3 DNH", "cells": ["1981", "150"]},
        ],
    }
    r_rom = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "(xxiii)",
        "table_title": "BY RELIGION, 1981 - 1991 — concluded",
        "columns": [
            {"col_index": 0, "printed_col_num": "24", "header_path": ["Other religions", "Population"]},
            {"col_index": 1, "printed_col_num": "1", "header_path": ["Sl. No."]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "3", "cells": ["82", "3"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["68", ""]},
        ],
    }
    assert can_pair_facing_spread(v_rom, r_rom) is True

    # Continuity across Roman front-matter -> Arabic main text without false backward_jump,
    # while still catching an Arabic gap/spike inside "( 4 )", "( 9 )", "( 6 )"
    records = [
        {"scan_page": 22, "extraction": {"printed_page_number": "(xx)"}},
        {"scan_page": 23, "extraction": {"printed_page_number": "(xxi )"}},
        {"scan_page": 27, "extraction": {"printed_page_number": "1"}},
        {"scan_page": 28, "extraction": {"printed_page_number": "2"}},
        {"scan_page": 81, "extraction": {"printed_page_number": "( 4 )"}},
        {"scan_page": 82, "extraction": {"printed_page_number": "( 9 )"}},
        {"scan_page": 83, "extraction": {"printed_page_number": "( 6 )"}},
    ]
    warns = check_printed_page_continuity(records)
    flagged_scans = [w["scan_page"] for w in warns]
    assert 27 not in flagged_scans
    assert 82 in flagged_scans


def test_right_margin_dedup_gutter_bleed_and_horizontal_spread_chain() -> None:
    """Verify right-margin dedup, no Land-use gutter bleed, N-spread chaining, and UA group_path carryover."""
    # 1. Flat 1-level verso headers must NOT inherit recto's 2-level 'Land use' superheader,
    #    and recto's trailing '2: Name of village' must be stripped while harvesting missing verso label.
    verso_dchb = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "32",
        "table_title": "VILLAGE DIRECTORY—",
        "source_scan_pages": [71],
        "columns": [
            {"col_index": 0, "printed_col_num": "11", "header_path": ["Approach to village"]},
            {"col_index": 1, "printed_col_num": "14", "header_path": ["Staple food"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["TALUK"], "row_label": "", "cells": ["PR", "Rice"]},
        ],
    }
    recto_dchb = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "33",
        "table_title": "AMENITIES AND LAND USE, 1979—contd.",
        "source_scan_pages": [72],
        "columns": [
            {"col_index": 0, "printed_col_num": "15", "header_path": ["Land use (in hectares)", "Forest"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Name of village"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["56,387·73", "1 Mannamkandam"]},
        ],
    }
    st_dchb, warns_dchb = stitch_facing_spread(verso_dchb, recto_dchb)
    assert warns_dchb == []
    assert [c["printed_col_num"] for c in st_dchb["columns"]] == ["11", "14", "15"]
    assert st_dchb["columns"][0]["header_path"] == ["Approach to village"]
    assert st_dchb["columns"][1]["header_path"] == ["Staple food"]
    assert st_dchb["rows"][0]["row_label"] == "1 Mannamkandam"

    # 2. 3-spread horizontal chain + partial cycle tolerance + vertical UA group_path carryover
    partial_b0_s2 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "4-5",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [54, 55],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "18", "header_path": ["Total workers (I-IX)", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["INDIA"], "row_label": "INDIA", "cells": ["T", "180"]},
        ],
    }
    partial_b0_s3 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "6-7",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [56, 57],
        "columns": [
            {"col_index": 0, "printed_col_num": "19", "header_path": ["X Non-workers", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["INDIA"], "row_label": "INDIA T", "cells": ["220"]},
        ],
    }

    b1_s1 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "8-9",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [58, 59],
        "columns": [
            {"col_index": 0, "printed_col_num": "6", "header_path": ["Total population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "Hyderabad Urban Agglomeration U", "cells": ["950"]},
            {"row_index": 1, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(a) Hyderabad (M. Corp.) U", "cells": ["900"]},
        ],
    }
    b1_s2 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "10-11",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [60, 61],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "7", "header_path": ["Total workers (I-IX)", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "Hyderabad Urban Agglomeration", "cells": ["U", "350"]},
            {"row_index": 1, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(a) Hyderabad (M. Corp.)", "cells": ["U", "330"]},
        ],
    }
    b1_s3 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "12-13",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [62, 63],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "8", "header_path": ["X Non-workers", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["14. Hyderabad"], "row_label": "Hyderabad Urban Agglomeration", "cells": ["U", "600"]},
            {"row_index": 1, "row_type": "data", "group_path": ["14. Hyderabad", "Hyderabad Urban Agglomeration"], "row_label": "(a) Hyderabad (M. Corp.)", "cells": ["U", "570"]},
        ],
    }

    # Block 2 continues Hyderabad UA onto (b) Secunderabad with empty group_path and lacks col 2 on s1
    b2_s1 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "14-15",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [64, 65],
        "columns": [
            {"col_index": 0, "printed_col_num": "6", "header_path": ["Total population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "(b) Secunderabad Cantt. U", "cells": ["50"]},
        ],
    }
    b2_s2 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "16-17",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [66, 67],
        "columns": [
            {"col_index": 0, "printed_col_num": "7", "header_path": ["Total workers (I-IX)", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "(b) Secunderabad Cantt. U", "cells": ["20"]},
        ],
    }
    b2_s3 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "18-19",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "source_scan_pages": [68, 69],
        "columns": [
            {"col_index": 0, "printed_col_num": "8", "header_path": ["X Non-workers", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "(b) Secunderabad Cantt. U", "cells": ["30"]},
        ],
    }

    chained, chain_warns = stitch_horizontal_spread_chain(
        [partial_b0_s2, partial_b0_s3, b1_s1, b1_s2, b1_s3, b2_s1, b2_s2, b2_s3]
    )
    assert chain_warns == []
    assert len(chained) == 3
    assert [c["printed_col_num"] for c in chained[0]["columns"]] == ["2", "18", "19"]
    assert [c["printed_col_num"] for c in chained[1]["columns"]] == ["2", "6", "7", "8"]
    assert [c["printed_col_num"] for c in chained[2]["columns"]] == ["6", "7", "8"]

    vert = stitch_vertical_continuations(chained)
    assert len(vert) == 2  # partial block 0 + unified full block (b1 + b2)
    full_tbl = vert[1]
    assert [c["printed_col_num"] for c in full_tbl["columns"]] == ["2", "6", "7", "8"]
    assert full_tbl["rows"][2]["group_path"] == ["14. Hyderabad", "Hyderabad Urban Agglomeration"]
    assert full_tbl["rows"][2]["cells"] == ["U", "50", "20", "30"]

    rep_full = reconcile_table(full_tbl)
    assert rep_full.failed == 0
    # 3 cross-spread Pop == Workers + Non-workers checks + 3 vertical UA == (a)+(b) checks
    assert rep_full.passed == 6


def test_multi_spread_slot_provenance_and_cell_resolver() -> None:
    """Verify per-spread-slot column/row provenance and resolve_cell_provenance across 6-page cycles."""
    # Cycle 1: 3 facing spreads (pages 58..63), where Spread 1 verso (60) has duplicate col 2 dropped
    # and Spread 1 recto (61) has trailing col 2 stripped
    p58 = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "8",
        "table_title": "UNION PCA",
        "source_scan_pages": [58],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Total population", "Persons"]},
        ],
        "rows": [{"row_index": 4, "row_type": "data", "group_path": [], "row_label": "Kurnool (M)", "cells": ["U", "100"]}],
    }
    p59 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "9",
        "table_title": "UNION PCA",
        "source_scan_pages": [59],
        "columns": [
            {"col_index": 0, "printed_col_num": "17", "header_path": ["Literates", "Females"]},
            {"col_index": 1, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
        ],
        "rows": [{"row_index": 4, "row_type": "data", "group_path": [], "row_label": "", "cells": ["10", "U"]}],
    }
    p60 = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "10",
        "table_title": "UNION PCA",
        "source_scan_pages": [60],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "18", "header_path": ["Total workers", "Persons"]},
        ],
        "rows": [{"row_index": 7, "row_type": "data", "group_path": [], "row_label": "Kurnool (M)", "cells": ["U", "40"]}],
    }
    p61 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "11",
        "table_title": "UNION PCA",
        "source_scan_pages": [61],
        "columns": [
            {"col_index": 0, "printed_col_num": "35", "header_path": ["Workers V(a)", "Females"]},
        ],
        "rows": [{"row_index": 7, "row_type": "data", "group_path": [], "row_label": "", "cells": ["5"]}],
    }
    p62 = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "12",
        "table_title": "UNION PCA",
        "source_scan_pages": [62],
        "columns": [
            {"col_index": 0, "printed_col_num": "36", "header_path": ["Workers V(b)", "Persons"]},
        ],
        "rows": [{"row_index": 9, "row_type": "data", "group_path": [], "row_label": "Kurnool (M)", "cells": ["15"]}],
    }
    p63 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "13",
        "table_title": "UNION PCA",
        "source_scan_pages": [63],
        "columns": [
            {"col_index": 0, "printed_col_num": "51", "header_path": ["Non-workers", "Persons"]},
        ],
        "rows": [{"row_index": 9, "row_type": "data", "group_path": [], "row_label": "", "cells": ["60"]}],
    }

    s0, _ = stitch_facing_spread(p58, p59)
    s1, _ = stitch_facing_spread(p60, p61)
    s2, _ = stitch_facing_spread(p62, p63)
    chained, _ = stitch_horizontal_spread_chain([s0, s1, s2])
    assert len(chained) == 1
    tbl = chained[0]
    cols = tbl["columns"]
    row = tbl["rows"][0]

    assert [c["printed_col_num"] for c in cols] == ["2", "6", "17", "18", "35", "36", "51"]
    assert [(c["spread_slot"], c["spread_half"], c["source_col_index"]) for c in cols] == [
        (0, "verso", 0),
        (0, "verso", 1),
        (0, "recto", 0),
        (1, "verso", 1),  # local index 1 on p60 because col 0 ('2') was deduplicated
        (1, "recto", 0),
        (2, "verso", 0),
        (2, "recto", 0),
    ]
    assert [resolve_cell_provenance(row, c) for c in cols] == [
        (58, 4),
        (58, 4),
        (59, 4),
        (60, 7),
        (61, 7),
        (62, 9),
        (63, 9),
    ]
    assert group_columns_by_page_half(cols) == [
        ((0, "verso"), [0, 1]),
        ((0, "recto"), [2]),
        ((1, "verso"), [3]),
        ((1, "recto"), [4]),
        ((2, "verso"), [5]),
        ((2, "recto"), [6]),
    ]


def test_1872_sex_brace_blank_brace_dittos_and_blank_summary_skip() -> None:
    """Fix #23 Defects 3 & 4: 1872 sex-brace/blank-brace dittos and blank summary target cells."""
    # 1. '1. Nagar .. { Males ..' -> '{ Females' -> 'Do. Cantonment* { Males ..'
    _, pref = expand_ditto_label("1. Nagar .. { Males ..", None, row_type="data")
    assert pref == "1. Nagar"
    lbl_f, pref = expand_ditto_label("{ Females", pref, row_type="data")
    assert lbl_f == "{ Females" and pref == "1. Nagar"
    lbl_cant, pref = expand_ditto_label("Do. Cantonment* { Males ..", pref, row_type="data")
    assert lbl_cant == "1. Nagar, Cantonment* { Males .." and pref == "1. Nagar"

    # 2. '1. Ahmedabad City / Females' -> 'Do. Camp* ( Males ..'
    _, pref_a = expand_ditto_label("1. Ahmedabad City / Females", None, row_type="data")
    assert pref_a == "1. Ahmedabad"
    lbl_camp, _ = expand_ditto_label("Do. Camp* ( Males ..", pref_a, row_type="data")
    assert lbl_camp == "1. Ahmedabad, Camp* ( Males .."

    # 3. Blank-label Female brace partner row ('') must preserve prefix, while 'Tot' subtotal resets
    _, pref_k = expand_ditto_label("1. Kurrachee", None, row_type="data")
    _, pref_k = expand_ditto_label("", pref_k, row_type="data")
    assert pref_k == "1. Kurrachee"
    lbl_town, pref_k = expand_ditto_label("Do. Town", pref_k, row_type="data")
    assert lbl_town == "1. Kurrachee, Town"
    _, pref_k = expand_ditto_label("Tot", pref_k, row_type="subtotal")
    assert pref_k is None

    # 4. Blank summary cell (tot_cell.is_blank == True) after '..' nil leaders must NOT run _check_group_sum
    rem_tbl = {
        "columns": [
            {"col_index": 0, "printed_col_num": "15", "header_path": ["Area in hectares"]},
            {"col_index": 1, "printed_col_num": "20", "header_path": ["Remarks"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["Taluk"], "row_label": "V1", "cells": ["10·50", ".."]},
            {"row_index": 1, "row_type": "data", "group_path": ["Taluk"], "row_label": "V2", "cells": ["20·25", ".."]},
            {"row_index": 2, "row_type": "total", "group_path": ["Taluk"], "row_label": "TOTAL", "cells": ["30·75", ""]},
        ],
    }
    rep = reconcile_table(rem_tbl)
    assert rep.passed == 1 and rep.failed == 0
    assert (2, 1) not in rep.checked_coords


def test_headerless_vertical_broadsheet_not_paired_horizontally() -> None:
    """Fix #30 Defect 1: headerless vertical broadsheet continuation tagged recto_right must stitch vertically."""
    p34 = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "",
        "table_title": "STATEMENT — SCHEDULED TRIBES",
        "source_scan_pages": [34],
        "columns": [
            {"col_index": 0, "printed_col_num": "12", "header_path": ["Scheduled Tribes", "Persons"]},
            {"col_index": 1, "printed_col_num": "13", "header_path": ["Scheduled Tribes", "Males"]},
            {"col_index": 2, "printed_col_num": "14", "header_path": ["Scheduled Tribes", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["STATES"], "row_label": "1. Andhra Pradesh T", "cells": ["100", "52", "48"]},
            {"row_index": 1, "row_type": "data", "group_path": ["STATES"], "row_label": "2. Assam T", "cells": ["200", "105", "95"]},
            {"row_index": 2, "row_type": "data", "group_path": ["STATES"], "row_label": "3. Bihar T", "cells": ["300", "155", "145"]},
        ],
    }
    # Continuation page where entity names live in group_path while row_label has bare 'T' (like raw n0035.tier1_ember)
    p35 = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "",
        "table_title": "",
        "source_scan_pages": [35],
        "columns": [
            {"col_index": 0, "printed_col_num": "", "header_path": []},
            {"col_index": 1, "printed_col_num": "", "header_path": []},
            {"col_index": 2, "printed_col_num": "", "header_path": []},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["13. Mysore"], "row_label": "T", "cells": ["50", "26", "24"]},
            {"row_index": 1, "row_type": "data", "group_path": ["14. Nagaland"], "row_label": "T", "cells": ["80", "41", "39"]},
            {"row_index": 2, "row_type": "data", "group_path": ["15. Orissa"], "row_label": "T", "cells": ["120", "60", "60"]},
        ],
    }
    assert can_pair_facing_spread(p34, p35) is False
    vert = stitch_vertical_continuations([p34, p35])
    assert len(vert) == 1
    assert len(vert[0]["columns"]) == 3
    assert len(vert[0]["rows"]) == 6


def test_non_additive_rate_ratio_per1000_table_titles() -> None:
    """Pure rate, sex-ratio, percentage-prevalence, and per-1,000 distribution titles skip additive M+F / T=R+U."""
    # 1. Sex-ratio table (1961 p. LXVI)
    sr_tbl = {
        "table_title": "Sex-ratio (females per 1,000 males) among total population and total workers in total, rural and urban",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Total population"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Workers", "Total workers (I-IX)"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["INDIA"], "row_label": "Total", "cells": ["Total", "941", "461"]},
            {"row_index": 1, "row_type": "data", "group_path": ["INDIA"], "row_label": "Rural", "cells": ["Rural", "963", "520"]},
            {"row_index": 2, "row_type": "data", "group_path": ["INDIA"], "row_label": "Urban", "cells": ["Urban", "845", "179"]},
        ],
    }
    assert reconcile_table(sr_tbl).failed == 0

    # 2. Per-1,000 distribution by sex & sector (1961 p. LXX)
    p1000_tbl = {
        "table_title": "Distribution of 1,000 persons, males and females of total, rural and urban areas",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Total Population", "Persons"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Total Population", "Males"]},
            {"col_index": 3, "printed_col_num": "5", "header_path": ["Total Population", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["INDIA"], "row_label": "Total", "cells": ["Total", "1,000", "1,000", "1,000"]},
            {"row_index": 1, "row_type": "data", "group_path": ["INDIA"], "row_label": "Rural", "cells": ["Rural", "1,000", "1,000", "1,000"]},
            {"row_index": 2, "row_type": "data", "group_path": ["INDIA"], "row_label": "Urban", "cells": ["Urban", "1,000", "1,000", "1,000"]},
        ],
    }
    assert reconcile_table(p1000_tbl).failed == 0

    # 3. Literacy rates & SC/ST percentage-prevalence tables (1961 pp. XLII, XLVI)
    for title in (
        "Percentage distribution of members of Scheduled Castes and Scheduled Tribes in rural and urban areas to the total population, 1961",
        "Literacy / Among Total / Literacy rates in selected ranges of age, 1961",
    ):
        rate_tbl = {
            "table_title": title,
            "columns": [
                {"col_index": 0, "printed_col_num": "2", "header_path": ["Total", "Persons"]},
                {"col_index": 1, "printed_col_num": "3", "header_path": ["Total", "Males"]},
                {"col_index": 2, "printed_col_num": "4", "header_path": ["Total", "Females"]},
            ],
            "rows": [
                {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "INDIA", "cells": ["14.67", "14.56", "14.80"]},
            ],
        }
        assert reconcile_table(rate_tbl).failed == 0

    # 4. Mixed count + percentage table MUST still verify integer count columns
    mixed_tbl = {
        "table_title": "Population of members of Scheduled Castes in urban areas and their percentage to total Population, 1961",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Population", "Persons"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Population", "Males"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Population", "Females"]},
            {"col_index": 3, "printed_col_num": "5", "header_path": ["Percentage to total", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "INDIA", "cells": ["100", "60", "40", "14.67"]},
        ],
    }
    rep_mixed = reconcile_table(mixed_tbl)
    assert rep_mixed.passed == 1 and rep_mixed.failed == 0


def test_1961_town_group_and_town_with_parts_two_tier_hierarchy() -> None:
    """1961 Town Groups and Towns with Parts (`(a)->(i),(ii)` or direct `(i),(ii)`) reconcile top-down even if tagged subtotal."""
    tg_tbl = {
        "table_title": "UNION PRIMARY CENSUS ABSTRACTS",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "subtotal", "group_path": ["ANDHRA PRADESH"], "row_label": "Hyderabad Town Group", "cells": ["U", "1,200"]},
            {"row_index": 1, "row_type": "subtotal", "group_path": ["ANDHRA PRADESH", "Hyderabad Town Group"], "row_label": "(a) Hyderabad (M.C.)", "cells": ["U", "1,000"]},
            {"row_index": 2, "row_type": "data", "group_path": ["ANDHRA PRADESH", "Hyderabad Town Group"], "row_label": "(i) Hyderabad Division", "cells": ["U", "800"]},
            {"row_index": 3, "row_type": "data", "group_path": ["ANDHRA PRADESH", "Hyderabad Town Group"], "row_label": "(ii) Secunderabad Division", "cells": ["U", "200"]},
            {"row_index": 4, "row_type": "data", "group_path": ["ANDHRA PRADESH", "Hyderabad Town Group"], "row_label": "(b) Secunderabad Cantonment", "cells": ["U", "200"]},
            {"row_index": 5, "row_type": "subtotal", "group_path": ["PUNJAB"], "row_label": "Pathankot", "cells": ["U", "54,810"]},
            {"row_index": 6, "row_type": "data", "group_path": ["PUNJAB", "Pathankot"], "row_label": "(i) Pathankot (M.C.)", "cells": ["U", "46,330"]},
            {"row_index": 7, "row_type": "data", "group_path": ["PUNJAB", "Pathankot"], "row_label": "(ii) Pathankot (M.A.)", "cells": ["U", "8,480"]},
        ],
    }
    rep = reconcile_table(tg_tbl)
    assert rep.failed == 0
    assert rep.passed == 3


def test_realign_area_ab_shifted_tru_and_3spread_outer_section_chain() -> None:
    """4-row `(a)`/`(b)` blocks with shifted T/R/U (blank or duplicated Total counts on `(a)`) realign and chain 3 spreads."""
    raw_s1_v = {
        "page_class": "statistical_table_single",
        "is_facing_spread_half": "none",
        "printed_page_number": "14",
        "table_title": "UNION PRIMARY",
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Area in Sq. miles"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Occupied houses"]},
            {"col_index": 3, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "9 Khasi Hills T", "cells": ["T", "(a) 5,546", "", ""]},
            {"row_index": 1, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "R", "cells": ["R", "(b) 5,554", "95,923", "462,152"]},
            {"row_index": 2, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "U", "cells": ["U", "5,543", "74,514", "353,557"]},
            {"row_index": 3, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "", "cells": ["", "11", "21,409", "108,595"]},
            # Duplicated Total count on `(a)` row (n0194 pattern)
            {"row_index": 4, "row_type": "data", "group_path": ["UTTAR PRADESH—contd."], "row_label": "27 Kanpur", "cells": ["T", "(a) 2,357", "", "2,381,353"]},
            {"row_index": 5, "row_type": "data", "group_path": ["UTTAR PRADESH—contd."], "row_label": "27 Kanpur", "cells": ["R", "(b) 2,398", "388,421", "2,381,353"]},
            {"row_index": 6, "row_type": "data", "group_path": ["UTTAR PRADESH—contd."], "row_label": "27 Kanpur", "cells": ["R", "2,283", "225,021", "1,405,062"]},
            {"row_index": 7, "row_type": "data", "group_path": ["UTTAR PRADESH—contd."], "row_label": "27 Kanpur", "cells": ["U", "115", "163,400", "976,291"]},
        ],
    }
    coerced_v, _ = validate_and_coerce_extraction(raw_s1_v)
    rep_v = reconcile_table(coerced_v)
    assert rep_v.failed == 0
    assert rep_v.passed >= 4

    # Spread 2 & Spread 3 with 6 populated rows where Spread 3 R/U rows carry only outer State group_path
    s2 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "16-17",
        "table_title": "UNION PRIMARY CENSUS ABSTRACTS",
        "source_scan_pages": [100, 101],
        "columns": [{"col_index": 0, "printed_col_num": "7", "header_path": ["Workers", "Persons"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["ASSAM—concld.", "9 Khasi Hills"], "row_label": "T", "cells": ["200"]},
            {"row_index": 1, "row_type": "data", "group_path": ["ASSAM—concld.", "9 Khasi Hills"], "row_label": "R", "cells": ["150"]},
            {"row_index": 2, "row_type": "data", "group_path": ["ASSAM—concld.", "9 Khasi Hills"], "row_label": "U", "cells": ["50"]},
            {"row_index": 3, "row_type": "data", "group_path": ["UTTAR PRADESH—contd.", "27 Kanpur"], "row_label": "T", "cells": ["800"]},
            {"row_index": 4, "row_type": "data", "group_path": ["UTTAR PRADESH—contd.", "27 Kanpur"], "row_label": "R", "cells": ["500"]},
            {"row_index": 5, "row_type": "data", "group_path": ["UTTAR PRADESH—contd.", "27 Kanpur"], "row_label": "U", "cells": ["300"]},
        ],
    }
    s3 = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": "18-19",
        "table_title": "UNION PRIMARY CENSUS ABSTRACTS",
        "source_scan_pages": [102, 103],
        "columns": [{"col_index": 0, "printed_col_num": "8", "header_path": ["Non-workers", "Persons"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "9 Khasi Hills T", "cells": ["262,152"]},
            {"row_index": 1, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "R", "cells": ["203,557"]},
            {"row_index": 2, "row_type": "data", "group_path": ["ASSAM—concld."], "row_label": "U", "cells": ["58,595"]},
            {"row_index": 3, "row_type": "data", "group_path": ["UTTAR PRADESH"], "row_label": "27 Kanpur T", "cells": ["1,581,353"]},
            {"row_index": 4, "row_type": "data", "group_path": ["UTTAR PRADESH"], "row_label": "R", "cells": ["905,062"]},
            {"row_index": 5, "row_type": "data", "group_path": ["UTTAR PRADESH"], "row_label": "U", "cells": ["676,291"]},
        ],
    }
    coerced_v["source_scan_pages"] = [98]
    chained, warns = stitch_horizontal_spread_chain([coerced_v, s2, s3])
    assert len(chained) == 1
    assert len(chained[0]["columns"]) == 6
    assert warns == []


def test_align_omitted_all_nil_sector_row_on_recto() -> None:
    """Omitted all-`..` Rural/Urban row between identical `T == U` (or `T == R`) rows on recto aligns without shifting subsequent units."""
    verso = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "50",
        "table_title": "UNION PRIMARY",
        "source_scan_pages": [134],
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["MADRAS", "1 Madras (Corp.)"], "row_label": "T", "cells": ["T", "1,729,141"]},
            {"row_index": 1, "row_type": "data", "group_path": ["MADRAS", "1 Madras (Corp.)"], "row_label": "R", "cells": ["R", ".."]},
            {"row_index": 2, "row_type": "data", "group_path": ["MADRAS", "1 Madras (Corp.)"], "row_label": "U", "cells": ["U", "1,729,141"]},
            {"row_index": 3, "row_type": "data", "group_path": ["MADRAS", "2 Chingleput"], "row_label": "T", "cells": ["T", "2,196,412"]},
            {"row_index": 4, "row_type": "data", "group_path": ["MADRAS", "2 Chingleput"], "row_label": "R", "cells": ["R", "1,740,734"]},
            {"row_index": 5, "row_type": "data", "group_path": ["MADRAS", "2 Chingleput"], "row_label": "U", "cells": ["U", "455,678"]},
        ],
    }
    recto = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "51",
        "table_title": "CENSUS ABSTRACTS",
        "source_scan_pages": [135],
        "columns": [
            {"col_index": 0, "printed_col_num": "9", "header_path": ["Scheduled Castes", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["214,103"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["214,103"]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "", "cells": ["616,640"]},
            {"row_index": 3, "row_type": "data", "group_path": [], "row_label": "", "cells": ["554,151"]},
            {"row_index": 4, "row_type": "data", "group_path": [], "row_label": "", "cells": ["62,489"]},
        ],
    }
    stitched, warns = stitch_facing_spread(verso, recto)
    assert warns == []
    assert stitched["rows"][1]["cells"] == ["R", "..", ".."]
    assert stitched["rows"][3]["cells"] == ["T", "2,196,412", "616,640"]
    rep = reconcile_table(stitched)
    assert rep.failed == 0 and rep.passed == 4

    # Dual-area `(a) 49 (b) 49` on T vs `49` on U must also match as identical T == U twins
    verso_ab = dict(
        verso,
        columns=[
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Rural Urban"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Area in Sq. miles"]},
            {"col_index": 2, "printed_col_num": "6", "header_path": ["Total Population", "Persons"]},
        ],
        rows=[
            {"row_index": 0, "row_type": "data", "group_path": ["MADRAS", "1 Madras"], "row_label": "T", "cells": ["T", "(a) 49\n(b) 49", "1,729,141"]},
            {"row_index": 1, "row_type": "data", "group_path": ["MADRAS", "1 Madras"], "row_label": "R", "cells": ["R", "..", ".."]},
            {"row_index": 2, "row_type": "data", "group_path": ["MADRAS", "1 Madras"], "row_label": "U", "cells": ["U", "49", "1,729,141"]},
        ],
    )
    recto_ab = dict(recto, rows=recto["rows"][:2])
    st_ab, warns_ab = stitch_facing_spread(verso_ab, recto_ab)
    assert warns_ab == []
    assert st_ab["rows"][1]["cells"] == ["R", "..", "..", ".."]

    # Conflicting `FOR <REGION>` titles must NOT merge vertically, while 1 missing printed_col_num DOES merge
    calc = {
        "table_title": "UNION PRIMARY CENSUS ABSTRACTS FOR CALCUTTA INDUSTRIAL REGION",
        "columns": [{"col_index": i, "printed_col_num": str(i + 2), "header_path": [f"H{i}"]} for i in range(10)],
        "rows": [{"row_index": 0, "row_type": "data", "group_path": [], "row_label": "A", "cells": ["1"] * 10}],
    }
    madr = dict(calc, table_title="UNION PRIMARY CENSUS ABSTRACTS FOR MADRAS INDUSTRIAL REGION")
    # Make 1 header differ so exact p_sig==n_sig doesn't bypass title check (as in real OCR)
    madr["columns"] = [dict(c) for c in calc["columns"]]
    madr["columns"][0] = {"col_index": 0, "printed_col_num": "2", "header_path": ["H0 variant"]}
    assert len(stitch_vertical_continuations([calc, madr])) == 2

    calc_cont = dict(calc, table_title="UNION PRIMARY CENSUS ABSTRACTS FOR CALCUTTA INDUSTRIAL REGION")
    calc_cont["columns"] = [dict(c) for c in madr["columns"]]
    calc_cont["columns"][6] = dict(calc_cont["columns"][6], printed_col_num="")
    assert len(stitch_vertical_continuations([calc, calc_cont])) == 1


def test_merge_band_tables_header_echo_and_anchor_data_seam() -> None:
    """`merge_band_tables` strips header-stitched top-of-page echo rows and aligns `subtotal` vs `data` seam pairs."""
    top = {
        "columns": [{"col_index": 0, "printed_col_num": "2", "header_path": ["T/R/U"]}, {"col_index": 1, "printed_col_num": "6", "header_path": ["Persons"]}],
        "rows": [
            *[{"row_index": i, "row_type": "data", "group_path": [], "row_label": f"TopUnit {i}", "cells": ["U", str(1000 + i)]} for i in range(9)],
            {"row_index": 9, "row_type": "subtotal", "group_path": [], "row_label": "South Suburban Town Group", "cells": ["U", "593"]},
            {"row_index": 10, "row_type": "data", "group_path": [], "row_label": "(a) South Suburban (M)", "cells": ["U", "280"]},
            {"row_index": 11, "row_type": "data", "group_path": [], "row_label": "(b) Garden Reach (M)", "cells": ["U", "313"]},
        ],
    }
    bottom = {
        "columns": list(top["columns"]),
        "rows": [
            # 9 echoed top-of-page rows + 1 clipped seam-cut [illegible] row before the 3-row overlap
            *[{"row_index": i, "row_type": "data", "group_path": [], "row_label": f"TopUnit {i}", "cells": ["U", str(1000 + i)]} for i in range(9)],
            {"row_index": 9, "row_type": "data", "group_path": [], "row_label": "[illegible]", "cells": ["U", "[illegible]"]},
            {"row_index": 10, "row_type": "data", "group_path": [], "row_label": "South Suburban Town Group", "cells": ["U", "593"]},
            {"row_index": 11, "row_type": "data", "group_path": [], "row_label": "(a) South Suburban (M)", "cells": ["U", "280"]},
            {"row_index": 12, "row_type": "data", "group_path": [], "row_label": "(b) Garden Reach (M)", "cells": ["U", "313"]},
            {"row_index": 13, "row_type": "data", "group_path": [], "row_label": "Delhi Town Group", "cells": ["U", "5446"]},
        ],
    }
    merged = merge_band_tables(top, bottom)
    assert len(merged["rows"]) == 13
    assert merged["rows"][9]["row_type"] == "subtotal"
    assert merged["rows"][-1]["row_label"] == "Delhi Town Group"


def test_stacked_multi_tier_final_leaf_spread_unstack_and_interleave() -> None:
    """Block-diagonal multi-tier pages unstack and interleaved multi-tier facing spreads stitch in printed_col_num order."""
    raw_v = {
        "page_class": "statistical_table_spread_verso",
        "is_facing_spread_half": "verso_left",
        "printed_page_number": "140",
        "table_title": "UNION PRIMARY",
        "columns": [
            {"col_index": 0, "printed_col_num": "3", "header_path": ["Area"]},
            {"col_index": 1, "printed_col_num": "4", "header_path": ["Houses"]},
            {"col_index": 2, "printed_col_num": "7", "header_path": ["Workers"]},
            {"col_index": 3, "printed_col_num": "8", "header_path": ["Non-workers"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "NAGALAND T", "cells": ["6366", "80224", "", ""]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "R", "cells": ["6356", "76584", "", ""]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "U", "cells": ["10", "3640", "", ""]},
            {"row_index": 3, "row_type": "data", "group_path": [], "row_label": "NAGALAND T", "cells": ["", "", "219310", "149890"]},
            {"row_index": 4, "row_type": "data", "group_path": [], "row_label": "R", "cells": ["", "", "212461", "137582"]},
            {"row_index": 5, "row_type": "data", "group_path": [], "row_label": "U", "cells": ["", "", "6849", "12308"]},
        ],
    }
    raw_r = {
        "page_class": "statistical_table_spread_recto",
        "is_facing_spread_half": "recto_right",
        "printed_page_number": "141",
        "table_title": "CENSUS ABSTRACTS",
        "columns": [
            {"col_index": 0, "printed_col_num": "5", "header_path": ["Population", "Males"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Population", "Females"]},
            {"col_index": 2, "printed_col_num": "9", "header_path": ["Total Pop", "Persons"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["191027", "178173", ""]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["179261", "170782", ""]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "", "cells": ["11766", "7391", ""]},
            {"row_index": 3, "row_type": "data", "group_path": [], "row_label": "", "cells": ["", "", "369200"]},
            {"row_index": 4, "row_type": "data", "group_path": [], "row_label": "", "cells": ["", "", "350043"]},
            {"row_index": 5, "row_type": "data", "group_path": [], "row_label": "", "cells": ["", "", "19157"]},
        ],
    }
    v_c, _ = validate_and_coerce_extraction(raw_v)
    r_c, _ = validate_and_coerce_extraction(raw_r)
    assert len(v_c["rows"]) == 3 and len(r_c["rows"]) == 3
    v_c["source_scan_pages"] = [224]
    r_c["source_scan_pages"] = [225]
    assert can_pair_facing_spread(v_c, r_c) is True
    st, warns = stitch_facing_spread(v_c, r_c)
    assert warns == []
    assert [c["printed_col_num"] for c in st["columns"]] == ["3", "4", "5", "6", "7", "8", "9"]
    assert st["rows"][0]["cells"] == ["6366", "80224", "191027", "178173", "219310", "149890", "369200"]



