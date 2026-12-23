"""Band merging, facing-spread (verso + recto) pairing/alignment, and vertical continuation stitching."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

_LABEL_TRAIL_RE = re.compile(r"[\s.…\-—–_:]+$")
_LABEL_DOTS_RE = re.compile(r"\s*[.…]{2,}\s*")
_LEADING_NUM_RE = re.compile(r"^\d+\.?\s*")
_NIL_CELL_RE = re.compile(r"^(?:[.\-—–_…\s]+|nil|blank)$", re.IGNORECASE)
_FOOTNOTE_MARK_RE = re.compile(r"[*†‡§‖¶]+$")
_SLASH_MERGED_RE = re.compile(r"\s/\s")
_TABLE_ID_RE = re.compile(
    r"\b(?:table|no\.?|statement|form|appendix)\s+([ivxlcdm]+\.?\s*[a-z]?|\d+\.?\s*[a-z]?)\b",
    re.IGNORECASE,
)
_NON_TABLE_CLASSES = frozenset(
    {"blank_or_library_slip", "prose_only", "front_matter_toc_or_map"}
)
_ANCHOR_ROW_TYPES = frozenset({"subtotal", "total", "grand_total"})


def normalize_row_label(label: str) -> str:
    """Normalize a row label for alignment (strip trailing leaders/punctuation, lowercase)."""
    s = " ".join(str(label or "").split()).lower()
    s = _LABEL_DOTS_RE.sub(" ", s).strip()
    s = _LABEL_TRAIL_RE.sub("", s).strip()
    return s


def normalize_cell_value(cell: str) -> str:
    """Normalize a cell string for overlap comparison (nil -> '0', mid-dot -> '.', strip commas)."""
    s = str(cell or "").strip()
    if not s or _NIL_CELL_RE.match(s):
        return "0"
    if "[illegible]" in s.lower():
        return "[illegible]"
    s = _FOOTNOTE_MARK_RE.sub("", s).strip()
    if not s or _NIL_CELL_RE.match(s):
        return "0"
    s = s.replace("·", ".").replace("−", "-").replace(",", "")
    return re.sub(r"\s+", "", s).lower()


def _row_type_bucket(row_type: str) -> str:
    rt = str(row_type or "data").strip().lower()
    if rt == "section_header":
        return "section_header"
    if rt in _ANCHOR_ROW_TYPES:
        return "anchor"
    return "data"


def _has_slash_merged_cells(row: dict[str, Any]) -> bool:
    return any(_SLASH_MERGED_RE.search(str(c)) for c in (row.get("cells") or []))


def _row_quality_score(row: dict[str, Any], n_cols: int) -> tuple[int, int, int, int, int]:
    """Higher score indicates a cleaner extracted row (exact width, non-slash, fewer illegible)."""
    cells = row.get("cells") or []
    r_type = str(row.get("row_type") or "data")
    exact_width = 1 if (r_type == "section_header" or n_cols <= 0 or len(cells) == n_cols) else 0
    slash_penalty = -sum(1 for c in cells if _SLASH_MERGED_RE.search(str(c)))
    lbl = str(row.get("row_label") or "")
    ill_count = sum(1 for c in cells if "[illegible]" in str(c).lower()) + (
        1 if "[illegible]" in lbl.lower() else 0
    )
    gp = [str(g) for g in (row.get("group_path") or []) if str(g).strip()]
    clean_gp = len(gp) if gp and not any("[illegible]" in g.lower() for g in gp) else 0
    non_empty_cells = sum(1 for c in cells if str(c).strip())
    return (exact_width, slash_penalty, -ill_count, clean_gp, non_empty_cells)


def _row_similarity(
    r_top: dict[str, Any],
    r_bot: dict[str, Any],
) -> tuple[bool, float, bool]:
    """Compute (is_match, similarity_score, is_informative) between two candidate rows."""
    t_bucket = _row_type_bucket(r_top.get("row_type", "data"))
    b_bucket = _row_type_bucket(r_bot.get("row_type", "data"))
    if t_bucket != b_bucket:
        return False, 0.0, False

    lt = normalize_row_label(r_top.get("row_label", ""))
    lb = normalize_row_label(r_bot.get("row_label", ""))

    lbl_sim = 1.0
    sex_prefix_compat = False
    if lt and lb:
        lbl_sim = SequenceMatcher(None, lt, lb).ratio()
        lt_s = _LEADING_NUM_RE.sub("", lt).strip()
        lb_s = _LEADING_NUM_RE.sub("", lb).strip()
        if lt_s and lb_s:
            lbl_sim = max(lbl_sim, SequenceMatcher(None, lt_s, lb_s).ratio())
        if lbl_sim < 0.72:
            # Handle band-split label asymmetry where one band emits 'Females..' (with group_path)
            # and the overlapping band emits '2. Sangli .. Females.' — require strong numeric match.
            pure_sex_tokens = ("males", "male", "females", "female")
            if (lt_s in pure_sex_tokens and lb_s.endswith(f" {lt_s}")) or (
                lb_s in pure_sex_tokens and lt_s.endswith(f" {lb_s}")
            ):
                sex_prefix_compat = True
                lbl_sim = 0.75
            else:
                return False, 0.0, True

    ct = [normalize_cell_value(c) for c in (r_top.get("cells") or [])]
    cb = [normalize_cell_value(c) for c in (r_bot.get("cells") or [])]

    if t_bucket == "section_header" or (not ct and not cb):
        if not lt and not lb:
            return False, 0.0, False
        if bool(lt) != bool(lb):
            return False, 0.0, True
        return lbl_sim >= 0.80, lbl_sim, True

    if not ct or not cb:
        return False, 0.0, bool(lt or lb)

    n_cmp = min(len(ct), len(cb))
    n_max = max(len(ct), len(cb))
    cell_score = 0.0
    for i in range(n_cmp):
        xa, xb = ct[i], cb[i]
        if xa == xb:
            cell_score += 1.0
        elif xa == "[illegible]" or xb == "[illegible]":
            cell_score += 0.25
        elif len(xa) >= 3 and len(xb) >= 3 and SequenceMatcher(None, xa, xb).ratio() >= 0.75:
            cell_score += 0.5

    cell_frac = cell_score / n_max
    is_informative = bool(lt or lb or t_bucket == "anchor" or any(x != "0" for x in ct))

    if bool(lt) != bool(lb) and t_bucket != "anchor" and cell_frac < 0.90:
        return False, 0.0, is_informative

    min_cell_frac = 0.85 if sex_prefix_compat else 0.75
    if cell_frac < min_cell_frac:
        return False, cell_frac, is_informative

    combined = (0.35 * lbl_sim + 0.65 * cell_frac) if (lt and lb) else cell_frac
    return True, combined, is_informative


def _merge_row_pair(
    r_top: dict[str, Any],
    r_bot: dict[str, Any],
    n_cols: int,
    force_bot: bool = False,
) -> dict[str, Any]:
    """Select the cleaner row from an aligned (top, bottom) pair and merge provenance."""
    if force_bot:
        winner = dict(r_bot)
    else:
        q_top = _row_quality_score(r_top, n_cols)
        q_bot = _row_quality_score(r_bot, n_cols)
        winner = dict(r_top if q_top >= q_bot else r_bot)

    winner["cells"] = list(winner.get("cells") or [])
    winner["group_path"] = list(winner.get("group_path") or [])
    return winner


def _remap_band_rows_to_columns(
    rows: list[dict[str, Any]],
    src_cols: list[dict[str, Any]],
    dst_cols: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Project `rows` from `src_cols` onto superset `dst_cols` without column-index shifting."""
    if not rows or not src_cols or len(src_cols) == len(dst_cols):
        return rows

    src_by_pnum: dict[str, int] = {}
    src_by_hp: dict[tuple[str, ...], int] = {}
    for si, sc in enumerate(src_cols):
        pn = str(sc.get("printed_col_num") or "").strip().rstrip(".")
        if pn.isdigit() and pn not in src_by_pnum:
            src_by_pnum[pn] = si
        hp = tuple(_norm_header_seg(h) for h in (sc.get("header_path") or []) if _norm_header_seg(h))
        if hp and hp not in src_by_hp:
            src_by_hp[hp] = si

    col_map: list[int | None] = []
    used_src: set[int] = set()
    for dc in dst_cols:
        pn = str(dc.get("printed_col_num") or "").strip().rstrip(".")
        matched_si: int | None = None
        if pn in src_by_pnum and src_by_pnum[pn] not in used_src:
            matched_si = src_by_pnum[pn]
        else:
            hp = tuple(_norm_header_seg(h) for h in (dc.get("header_path") or []) if _norm_header_seg(h))
            if hp in src_by_hp and src_by_hp[hp] not in used_src:
                matched_si = src_by_hp[hp]
        if matched_si is not None:
            used_src.add(matched_si)
        col_map.append(matched_si)

    if sum(1 for m in col_map if m is not None) < max(1, len(src_cols) // 2):
        return rows

    remapped: list[dict[str, Any]] = []
    for r in rows:
        rcopy = dict(r)
        if rcopy.get("row_type") == "section_header":
            remapped.append(rcopy)
            continue
        cells = list(rcopy.get("cells") or [])
        rcopy["cells"] = [
            (cells[m] if (m is not None and 0 <= m < len(cells)) else "")
            for m in col_map
        ]
        remapped.append(rcopy)
    return remapped


def merge_band_tables(
    top: dict[str, Any],
    bottom: dict[str, Any],
    overlap_window: int = 18,
) -> dict[str, Any]:
    """Merge vertically split band extractions using contiguous overlap sequence alignment.

    Aligns the tail of `top["rows"]` against the start of `bottom["rows"]`, discards any
    pre-overlap rows in `bottom` already seen in `top`, selects the cleaner row per overlapping
    position, appends the remaining bottom rows, and re-indexes sequentially.
    """
    top_cols = list(top.get("columns") or [])
    bot_cols = list(bottom.get("columns") or [])
    target_cols = top_cols if len(top_cols) >= len(bot_cols) else bot_cols

    top_rows = _remap_band_rows_to_columns(
        [dict(r) for r in (top.get("rows") or [])], top_cols, target_cols
    )
    bot_rows = _remap_band_rows_to_columns(
        [dict(r) for r in (bottom.get("rows") or [])], bot_cols, target_cols
    )

    merged = dict(top) if top else dict(bottom)
    if target_cols:
        merged["columns"] = list(target_cols)
    elif not merged.get("columns") and bot_cols:
        merged["columns"] = list(bot_cols)
    if not merged.get("printed_page_number") and bottom.get("printed_page_number"):
        merged["printed_page_number"] = bottom["printed_page_number"]
    if not merged.get("table_title") and bottom.get("table_title"):
        merged["table_title"] = bottom["table_title"]

    n_cols = len(merged.get("columns") or [])
    merged["footnotes"] = list(
        dict.fromkeys(list(top.get("footnotes") or []) + list(bottom.get("footnotes") or []))
    )
    if top.get("source_scan_pages") or bottom.get("source_scan_pages"):
        merged["source_scan_pages"] = list(
            dict.fromkeys(
                list(top.get("source_scan_pages") or [])
                + list(bottom.get("source_scan_pages") or [])
            )
        )

    if not top_rows:
        for idx, r in enumerate(bot_rows):
            r["row_index"] = idx
        merged["rows"] = bot_rows
        return merged

    if not bot_rows:
        for idx, r in enumerate(top_rows):
            r["row_index"] = idx
        merged["rows"] = top_rows
        return merged

    tail_len = min(overlap_window, len(top_rows))
    head_len = min(overlap_window, len(bot_rows))
    tail_offset = len(top_rows) - tail_len
    tail = top_rows[tail_offset:]
    head = bot_rows[:head_len]

    best_score = -1.0
    best_align: tuple[int, int, bool] | None = None  # (k, b_start, edge_replaced)

    max_b_start = min(6, max(0, head_len - 1))
    for b_start in range(max_b_start + 1):
        max_k = min(tail_len, head_len - b_start)
        for k in range(max_k, 0, -1):
            if (
                b_start > 0
                and k == 1
                and not all(
                    _row_type_bucket(r.get("row_type", "")) == "section_header"
                    for r in head[:b_start]
                )
            ):
                # Require multi-row alignment if skipping pre-overlap non-header bottom rows
                continue

            t_slice = tail[tail_len - k :]
            b_slice = head[b_start : b_start + k]
            sims: list[float] = []
            info_count = 0
            anchor_matches = 0
            all_matched = True

            for rt, rb in zip(t_slice, b_slice):
                matched, sim, is_info = _row_similarity(rt, rb)
                if not matched:
                    all_matched = False
                    break
                sims.append(sim)
                if is_info:
                    info_count += 1
                if _row_type_bucket(rt.get("row_type", "")) == "anchor":
                    anchor_matches += 1

            edge_replaced = False
            if not all_matched and k >= 3:
                # Allow bottom band to replace an edge-clipped final row of top_rows when the
                # preceding k-1 rows align cleanly and the final row shares row_type + label.
                prefix_sims: list[float] = []
                prefix_ok = True
                for rt, rb in zip(t_slice[:-1], b_slice[:-1]):
                    m_i, s_i, is_info = _row_similarity(rt, rb)
                    if not m_i or s_i < 0.80:
                        prefix_ok = False
                        break
                    prefix_sims.append(s_i)
                    if is_info:
                        info_count += 1
                    if _row_type_bucket(rt.get("row_type", "")) == "anchor":
                        anchor_matches += 1

                if prefix_ok:
                    rt_last, rb_last = t_slice[-1], b_slice[-1]
                    lt_last = normalize_row_label(rt_last.get("row_label", ""))
                    lb_last = normalize_row_label(rb_last.get("row_label", ""))
                    if (
                        _row_type_bucket(rt_last.get("row_type", ""))
                        == _row_type_bucket(rb_last.get("row_type", ""))
                        and lt_last
                        and lb_last
                        and SequenceMatcher(None, lt_last, lb_last).ratio() >= 0.85
                    ):
                        all_matched = True
                        edge_replaced = True
                        sims = [*prefix_sims, 0.75]
                        info_count += 1
                        if _row_type_bucket(rb_last.get("row_type", "")) == "anchor":
                            anchor_matches += 1

            if not all_matched or info_count == 0:
                continue

            if k == 1 and sims[0] < 0.85 and anchor_matches == 0:
                continue

            score = (
                k * 2.0
                + sum(sims)
                + (1.5 * anchor_matches)
                + (1.0 if k >= 2 else 0.0)
                - (0.5 * b_start)
                - (0.25 if edge_replaced else 0.0)
            )
            if score > best_score:
                best_score = score
                best_align = (k, b_start, edge_replaced)

    if best_align is None:
        combined_rows = top_rows + bot_rows
    else:
        k, b_start, edge_replaced = best_align
        t_split = len(top_rows) - k
        prefix_rows = top_rows[:t_split]
        overlap_merged = [
            _merge_row_pair(
                top_rows[t_split + i],
                bot_rows[b_start + i],
                n_cols=n_cols,
                force_bot=(edge_replaced and i == k - 1),
            )
            for i in range(k)
        ]
        suffix_rows = bot_rows[b_start + k :]
        combined_rows = prefix_rows + overlap_merged + suffix_rows

    for idx, r in enumerate(combined_rows):
        r["row_index"] = idx
    merged["rows"] = combined_rows
    return merged


def _parse_int_token(val: Any) -> int | None:
    s = str(val or "").strip().strip("().[] ")
    if not s or not s.isdigit():
        return None
    return int(s)


def _first_printed_col_num(table: dict[str, Any]) -> int | None:
    for col in table.get("columns") or []:
        n = _parse_int_token(col.get("printed_col_num"))
        if n is not None:
            return n
    return None


def _last_printed_col_num(table: dict[str, Any]) -> int | None:
    for col in reversed(table.get("columns") or []):
        n = _parse_int_token(col.get("printed_col_num"))
        if n is not None:
            return n
    return None


def _titles_form_spread(verso_title: str, recto_title: str) -> bool:
    vt = " ".join(str(verso_title or "").split()).strip()
    rt = " ".join(str(recto_title or "").split()).strip()
    if not vt or not rt:
        return False

    # Recto continues mid-phrase (lowercase start like "of Population..." or "relating to Ages.")
    if rt[0].islower():
        return True

    # Recto explicitly carries a continuation marker or shares table ID
    rt_low = rt.lower()
    vt_low = vt.lower()
    if any(tok in rt_low for tok in ("contd", "continued", "concluded")):
        return True

    v_ids = _TABLE_ID_RE.findall(vt_low)
    r_ids = _TABLE_ID_RE.findall(rt_low)
    if v_ids and r_ids:
        return v_ids[0].strip() == r_ids[0].strip()

    # Verso title lacks terminal period and recto does not open a brand-new numbered table
    starts_new_table = bool(
        re.match(r"^(?:table|no\.?|statement|form|appendix)\b", rt_low)
    )
    if not vt.endswith(".") and not starts_new_table:
        return True

    return SequenceMatcher(None, vt_low.rstrip("."), rt_low.rstrip(".")).ratio() >= 0.70


def can_pair_facing_spread(verso: dict[str, Any], recto: dict[str, Any]) -> bool:
    """Return True if adjacent pages (verso, recto) form a two-page facing spread."""
    v_class = str(verso.get("page_class") or "")
    r_class = str(recto.get("page_class") or "")
    if v_class in _NON_TABLE_CLASSES or r_class in _NON_TABLE_CLASSES:
        return False

    v_cols = verso.get("columns") or []
    r_cols = recto.get("columns") or []
    v_rows = verso.get("rows") or []
    r_rows = recto.get("rows") or []
    if not v_cols or not r_cols or not v_rows or not r_rows:
        return False

    v_half = str(verso.get("is_facing_spread_half") or "none")
    r_half = str(recto.get("is_facing_spread_half") or "none")
    v_tagged_recto = v_half == "recto_right" or v_class == "statistical_table_spread_recto"

    v_first_col = _first_printed_col_num(verso)
    v_last_col = _last_printed_col_num(verso)
    r_first_col = _first_printed_col_num(recto)
    if r_first_col in (1, 2):
        return False

    v_data = [r for r in v_rows if r.get("row_type") != "section_header"]
    r_data = [r for r in r_rows if r.get("row_type") != "section_header"]
    if not v_data or not r_data:
        return False

    v_nonempty_lbl = sum(1 for r in v_data if str(r.get("row_label") or "").strip()) / len(v_data)
    r_empty_lbl = sum(1 for r in r_data if not str(r.get("row_label") or "").strip()) / len(r_data)
    title_matches = _titles_form_spread(
        verso.get("table_title", ""),
        recto.get("table_title", ""),
    )

    col_continues = (
        v_last_col is not None
        and r_first_col is not None
        and (
            r_first_col in (v_last_col + 1, v_last_col + 2, v_last_col + 3)
            or (r_first_col > v_last_col and title_matches)
        )
    )

    vp = _parse_int_token(verso.get("printed_page_number"))
    rp = _parse_int_token(recto.get("printed_page_number"))
    # Physical codex bookbinding invariant: odd printed page N (>=3) and even page N+1 are on opposite
    # sides (front and back) of the SAME physical leaf and can never form a facing spread; allow `1 -> 2`
    # only for 1-indexed standalone appendices where recto is genuinely label-less and columns advance.
    if (
        vp is not None
        and rp is not None
        and vp % 2 == 1
        and rp == vp + 1
        and (
            vp >= 3
            or r_empty_lbl < 0.80
            or (v_last_col is not None and r_first_col is not None and r_first_col <= v_last_col)
        )
    ):
        return False
    if v_last_col is not None and r_first_col is not None and r_first_col <= v_last_col:
        return False
    page_continues = vp is not None and rp is not None and vp % 2 == 0 and rp == vp + 1

    # Multi-spread wide tables (e.g., 55-col No. II.A/II.B where spread 2's verso starts at col 29,
    # or 1981 PCA where right-margin guide labels repeat State names on every 3rd recto row)
    # often get tagged recto_right on the verso too; allow pairing ONLY when strong structural cues hold.
    if v_tagged_recto:
        if page_continues and col_continues:
            return True
        return (
            v_nonempty_lbl >= 0.35
            and r_empty_lbl >= 0.80
            and (v_nonempty_lbl - (1.0 - r_empty_lbl)) >= 0.25
            and (col_continues or (page_continues and title_matches))
        )

    # Reject recto tagged as verso_left UNLESS structural cues prove recto:
    # either ~85%+ empty row_labels facing >=75% populated verso labels, or printed_col_num continuity.
    if r_half == "verso_left" or r_class == "statistical_table_spread_verso":
        strong_struct_recto = (
            (r_empty_lbl >= 0.85 and v_nonempty_lbl >= 0.75)
            or (
                v_first_col in (1, 2, 3, 4, None)
                and r_first_col is not None
                and r_first_col >= 5
                and col_continues
                and (r_empty_lbl >= 0.40 or title_matches or page_continues)
            )
        )
        if not strong_struct_recto:
            return False

    if v_half == "verso_left" and r_half == "recto_right":
        return True

    r_is_recto = (
        r_half == "recto_right"
        or r_class == "statistical_table_spread_recto"
        or (r_empty_lbl >= 0.80 and v_nonempty_lbl >= 0.50)
        or (col_continues and (r_empty_lbl >= 0.40 or title_matches))
    )
    if not r_is_recto:
        return False

    return col_continues or title_matches or page_continues


def build_verso_skeleton(verso: dict[str, Any]) -> list[dict[str, Any]]:
    """Build an ordered non-section row skeleton from a verso table for guided recto retry."""
    skeleton: list[dict[str, Any]] = []
    for r in verso.get("rows") or []:
        if r.get("row_type") == "section_header":
            continue
        skeleton.append(
            {
                "row_index": len(skeleton),
                "verso_row_index": r.get("row_index", len(skeleton)),
                "row_type": r.get("row_type", "data"),
                "group_path": list(r.get("group_path") or []),
                "row_label": r.get("row_label", ""),
            }
        )
    return skeleton


def detect_spread_mismatch_or_merged_rows(
    verso: dict[str, Any],
    recto: dict[str, Any],
) -> dict[str, Any] | None:
    """Detect facing-spread alignment problems requiring a verso-guided recto retry.

    Returns a diagnostic dict with `verso_skeleton` when row counts differ, `" / "` slash-merged
    cells appear, or anchor indices conflict; returns None when rows align cleanly.
    """
    v_data = [r for r in (verso.get("rows") or []) if r.get("row_type") != "section_header"]
    r_data = [r for r in (recto.get("rows") or []) if r.get("row_type") != "section_header"]

    v_anchors = [i for i, r in enumerate(v_data) if r.get("row_type") in _ANCHOR_ROW_TYPES]
    r_anchors = [i for i, r in enumerate(r_data) if r.get("row_type") in _ANCHOR_ROW_TYPES]

    r_slash_rows: list[int] = []
    r_slash_cells = 0
    for i, r in enumerate(r_data):
        cnt = sum(1 for c in (r.get("cells") or []) if _SLASH_MERGED_RE.search(str(c)))
        if cnt:
            r_slash_rows.append(i)
            r_slash_cells += cnt

    v_slash_cells = sum(
        1
        for r in v_data
        for c in (r.get("cells") or [])
        if _SLASH_MERGED_RE.search(str(c))
    )

    reasons: list[str] = []
    if len(v_data) != len(r_data):
        reasons.append("row_count_mismatch")
    if r_slash_cells > 0:
        reasons.append("recto_slash_merged_cells")
    if v_slash_cells > 0:
        reasons.append("verso_slash_merged_cells")
    if (
        len(v_data) == len(r_data)
        and len(v_anchors) >= 2
        and len(r_anchors) >= 2
        and v_anchors != r_anchors
    ):
        reasons.append("anchor_index_mismatch")

    if not reasons:
        return None

    return {
        "needs_guided_retry": True,
        "reasons": reasons,
        "verso_data_rows": len(v_data),
        "recto_data_rows": len(r_data),
        "verso_anchor_indices": v_anchors,
        "recto_anchor_indices": r_anchors,
        "recto_slash_merged_cells": r_slash_cells,
        "recto_slash_merged_rows": r_slash_rows,
        "verso_slash_merged_cells": v_slash_cells,
        "verso_skeleton": build_verso_skeleton(verso),
    }


def _align_anchors_dp(
    v_anc: list[int],
    r_anc: list[int],
    n_v: int,
    n_r: int,
    v_data: list[dict[str, Any]],
    r_data: list[dict[str, Any]],
) -> list[tuple[int, int]]:
    """Align subtotal/total anchor indices between verso and recto via dynamic programming."""
    if not v_anc or not r_anc:
        return []
    if len(v_anc) == len(r_anc):
        return list(zip(v_anc, r_anc))

    m, n = len(v_anc), len(r_anc)
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    back: list[list[str]] = [[""] * (n + 1) for _ in range(m + 1)]

    for i in range(1, m + 1):
        for j in range(1, n + 1):
            vi, rj = v_anc[i - 1], r_anc[j - 1]
            v_pos = vi / max(1, n_v)
            r_pos = rj / max(1, n_r)
            pos_penalty = abs(v_pos - r_pos) * 2.0
            rt_v = str(v_data[vi].get("row_type") or "")
            rt_r = str(r_data[rj].get("row_type") or "")
            type_bonus = 0.25 if rt_v == rt_r else 0.0
            match_score = dp[i - 1][j - 1] + 1.0 + type_bonus - pos_penalty

            best_val = match_score
            best_op = "M"
            if dp[i - 1][j] > best_val:
                best_val = dp[i - 1][j]
                best_op = "U"
            if dp[i][j - 1] > best_val:
                best_val = dp[i][j - 1]
                best_op = "L"
            dp[i][j] = best_val
            back[i][j] = best_op

    pairs: list[tuple[int, int]] = []
    i, j = m, n
    while i > 0 and j > 0:
        op = back[i][j]
        if op == "M":
            pairs.append((v_anc[i - 1], r_anc[j - 1]))
            i -= 1
            j -= 1
        elif op == "U":
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def _infer_recto_pseudo_anchors_from_slashes(r_data: list[dict[str, Any]]) -> list[int]:
    """Detect implicit Total rows immediately following ' / ' slash-merged entity rows."""
    slash_flags = [_has_slash_merged_cells(r) for r in r_data]
    if not any(slash_flags):
        return []
    anchors: list[int] = []
    for i in range(1, len(r_data)):
        if slash_flags[i - 1] and not slash_flags[i]:
            anchors.append(i)
    return anchors


def _align_segment_rows(
    v_seg: list[dict[str, Any]],
    r_seg: list[dict[str, Any]],
    prev_r_rows: list[dict[str, Any]],
) -> list[dict[str, Any] | None]:
    """Align a segment of data rows between anchors, dropping duplicates or padding missing rows."""
    lv, lr = len(v_seg), len(r_seg)
    if lv == 0:
        return []
    if lr == 0:
        return [None] * lv
    if lv == lr:
        return list(r_seg)

    if lr > lv:
        # Check if leading rows in r_seg duplicate rows seen just before this segment
        recent_sigs = {
            tuple(normalize_cell_value(c) for c in (pr.get("cells") or []))
            for pr in prev_r_rows[-6:]
        }
        filtered: list[dict[str, Any]] = []
        skipped = 0
        for rr in r_seg:
            sig = tuple(normalize_cell_value(c) for c in (rr.get("cells") or []))
            if skipped < (lr - lv) and sig in recent_sigs and any(x != "0" for x in sig):
                skipped += 1
                continue
            filtered.append(rr)
        return [filtered[i] if i < len(filtered) else None for i in range(lv)]

    # lv > lr: recto is missing rows or slash-compressed pairs; avoid shifting valid rows onto wrong slots
    out: list[dict[str, Any] | None] = []
    for i in range(lv):
        out.append(r_seg[i] if i < lr else None)
    return out


def _align_verso_recto_data(
    v_data: list[dict[str, Any]],
    r_data: list[dict[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any] | None]:
    """Align non-section rows of `recto` to `verso` using summary anchors."""
    if len(v_data) == len(r_data):
        return list(r_data)

    v_anc = [i for i, r in enumerate(v_data) if r.get("row_type") in _ANCHOR_ROW_TYPES]
    r_anc = [i for i, r in enumerate(r_data) if r.get("row_type") in _ANCHOR_ROW_TYPES]
    used_pseudo = False
    if not r_anc and v_anc:
        r_anc = _infer_recto_pseudo_anchors_from_slashes(r_data)
        used_pseudo = bool(r_anc)

    anchor_pairs = _align_anchors_dp(v_anc, r_anc, len(v_data), len(r_data), v_data, r_data)
    if not anchor_pairs:
        # Check spine-populated 1-to-1 alignment when auxiliary left-only rows (e.g. 1961 `(a)` area rows)
        # leave trailing gutter-facing verso columns blank while recto has the exact populated row count.
        if len(v_data) > len(r_data):
            max_v_cells = max((len(r.get("cells") or []) for r in v_data), default=0)
            tail_w = min(3, max(1, max_v_cells - 1))
            if max_v_cells >= 2:
                gutter_active = [
                    i
                    for i, r in enumerate(v_data)
                    if any(str(c).strip() for c in (r.get("cells") or [])[max_v_cells - tail_w :])
                ]
                if len(gutter_active) == len(r_data):
                    aligned_g: list[dict[str, Any] | None] = [None] * len(v_data)
                    for r_pos, v_pos in enumerate(gutter_active):
                        aligned_g[v_pos] = r_data[r_pos]
                    return aligned_g

        warnings.append(
            f"Facing spread row-count mismatch: verso has {len(v_data)} data/total rows, "
            f"recto has {len(r_data)}; no summary anchors aligned, padded missing rows."
        )
        return [r_data[i] if i < len(r_data) else None for i in range(len(v_data))]

    aligned: list[dict[str, Any] | None] = [None] * len(v_data)
    prev_v = 0
    prev_r = 0
    mismatched_segs: list[str] = []

    for va, ra in anchor_pairs:
        v_seg = v_data[prev_v:va]
        r_seg = r_data[prev_r:ra]
        if len(v_seg) != len(r_seg):
            mismatched_segs.append(f"rows[{prev_v}:{va}] ({len(v_seg)} vs {len(r_seg)})")
        seg_mapped = _align_segment_rows(v_seg, r_seg, r_data[:prev_r])
        for offset, rr in enumerate(seg_mapped):
            aligned[prev_v + offset] = rr
        aligned[va] = r_data[ra]
        prev_v = va + 1
        prev_r = ra + 1

    # Tail segment after final anchor
    v_tail = v_data[prev_v:]
    r_tail = r_data[prev_r:]
    if len(v_tail) != len(r_tail):
        mismatched_segs.append(f"rows[{prev_v}:{len(v_data)}] ({len(v_tail)} vs {len(r_tail)})")
    tail_mapped = _align_segment_rows(v_tail, r_tail, r_data[:prev_r])
    for offset, rr in enumerate(tail_mapped):
        aligned[prev_v + offset] = rr

    anchor_note = "inferred non-slash Total anchors" if used_pseudo else "summary anchors"
    seg_detail = f"; mismatched segments: {', '.join(mismatched_segs)}" if mismatched_segs else ""
    warnings.append(
        f"Facing spread row-count mismatch: verso has {len(v_data)} data/total rows, "
        f"recto has {len(r_data)}; anchor-aligned via {len(anchor_pairs)} {anchor_note}{seg_detail}."
    )
    return aligned


def _repair_gutter_straddled_headers(
    v_cols: list[dict[str, Any]],
    r_cols: list[dict[str, Any]],
) -> None:
    """Repair spine-straddling superheaders split across facing verso and recto pages in place."""
    if not v_cols or not r_cols:
        return

    r0_hp = [str(x).strip() for x in (r_cols[0].get("header_path") or []) if str(x).strip()]
    if len(r0_hp) >= 2:
        r0_top = r0_hp[0]
        r0_top_norm = _norm_header_seg(r0_top)
        existing_r_subs = {
            tuple(_norm_header_seg(x) for x in (rc.get("header_path") or [])[1:])
            for rc in r_cols
            if (rc.get("header_path") or [])
            and _norm_header_seg((rc.get("header_path") or [""])[0]) == r0_top_norm
        }
        # Case 1: Trailing verso columns missing their top-level superheader printed on recto (e.g. n0135-136 'Buddhist.')
        for idx in range(len(v_cols) - 1, -1, -1):
            vc_hp = [str(x).strip() for x in (v_cols[idx].get("header_path") or []) if str(x).strip()]
            if len(vc_hp) == len(r0_hp) - 1:
                sub_sig = tuple(_norm_header_seg(x) for x in vc_hp)
                if sub_sig not in existing_r_subs:
                    v_cols[idx]["header_path"] = [r0_top, *vc_hp]
                    continue
            break

    # Case 2: Trailing verso column has [Group, Metric/Pct, Leaf] and leading recto cols have [VariantGroup, Leaf]
    v_last_hp = [str(x).strip() for x in (v_cols[-1].get("header_path") or []) if str(x).strip()]
    if len(v_last_hp) == 3 and len(r0_hp) == 2:
        v_top_stem = _norm_header_seg(v_last_hp[0]).split()[0][:5]
        r_top_stem = _norm_header_seg(r0_hp[0]).split()[0][:5]
        r0_top_norm = _norm_header_seg(r0_hp[0])
        if v_top_stem and len(v_top_stem) >= 4 and v_top_stem == r_top_stem:
            for rc in r_cols:
                rc_hp = [str(x).strip() for x in (rc.get("header_path") or []) if str(x).strip()]
                if len(rc_hp) == 2 and _norm_header_seg(rc_hp[0]) == r0_top_norm:
                    rc["header_path"] = [v_last_hp[0], v_last_hp[1], rc_hp[1]]
                else:
                    break
        elif re.search(
            r"\b(?:number\s+per|per\s+cent|percentage|proportion)\s*$",
            v_last_hp[1],
            re.IGNORECASE,
        ) and re.match(
            r"^(?:(?:100|1,?000|10,?000)\s+of\s+)?(?:general\s+|total\s+)?population(?:\s+census)?$",
            r0_hp[0],
            re.IGNORECASE,
        ):
            merged_mid = f"{v_last_hp[1]} {r0_hp[0]}".strip()
            for rc in r_cols:
                rc_hp = [str(x).strip() for x in (rc.get("header_path") or []) if str(x).strip()]
                if len(rc_hp) == 2 and _norm_header_seg(rc_hp[0]) == r0_top_norm:
                    rc["header_path"] = [v_last_hp[0], merged_mid, rc_hp[1]]
                else:
                    break


def stitch_facing_spread(
    verso: dict[str, Any],
    recto: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Horizontally stitch a facing two-page spread (verso cols 1..k + recto cols k+1..n).

    Uses summary-anchor (`subtotal`/`total`/`grand_total`) segment alignment when verso and recto
    row counts differ, detects `' / '` slash-merged cells, flags `needs_guided_retry` when
    re-extraction is warranted, and preserves per-row scan/printed page provenance.
    Returns `(stitched_table, warnings)`.
    """
    warnings: list[str] = []
    v_cols = verso.get("columns") or []
    r_cols = recto.get("columns") or []
    v_rows = verso.get("rows") or []
    r_rows = recto.get("rows") or []

    merged_cols: list[dict[str, Any]] = []
    for i, vc in enumerate(v_cols):
        c_out = {
            "col_index": i,
            "printed_col_num": vc.get("printed_col_num", ""),
            "header_path": list(vc.get("header_path") or []),
            "spread_half": "verso",
            "source_col_index": i,
        }
        merged_cols.append(c_out)
    offset = len(merged_cols)
    recto_merged_slice: list[dict[str, Any]] = []
    for i, rc in enumerate(r_cols):
        c_out = {
            "col_index": offset + i,
            "printed_col_num": rc.get("printed_col_num", ""),
            "header_path": list(rc.get("header_path") or []),
            "spread_half": "recto",
            "source_col_index": i,
        }
        recto_merged_slice.append(c_out)
    _repair_gutter_straddled_headers(merged_cols, recto_merged_slice)
    merged_cols.extend(recto_merged_slice)

    v_data = [r for r in v_rows if r.get("row_type") != "section_header"]
    r_data = [r for r in r_rows if r.get("row_type") != "section_header"]

    r_slash_cnt = sum(
        1 for r in r_data for c in (r.get("cells") or []) if _SLASH_MERGED_RE.search(str(c))
    )
    needs_guided_retry = len(v_data) != len(r_data) or r_slash_cnt > 0
    if r_slash_cnt > 0:
        warnings.append(
            f"Recto contains {r_slash_cnt} slash-merged (' / ') cell(s); guided recto retry recommended."
        )

    aligned_r = _align_verso_recto_data(v_data, r_data, warnings)

    v_scans = list(verso.get("source_scan_pages") or [])
    r_scans = list(recto.get("source_scan_pages") or [])
    v_ppage = str(verso.get("printed_page_number") or "").strip()
    r_ppage = str(recto.get("printed_page_number") or "").strip()
    spread_ppage = f"{v_ppage}-{r_ppage}".strip("-")

    merged_rows: list[dict[str, Any]] = []
    data_pos = 0
    for vr in v_rows:
        if vr.get("row_type") == "section_header":
            row_copy = {
                "row_index": len(merged_rows),
                "row_type": "section_header",
                "group_path": list(vr.get("group_path") or []),
                "row_label": vr.get("row_label", ""),
                "cells": list(vr.get("cells") or []),
            }
            if v_scans:
                row_copy["source_scan_page"] = v_scans[0]
                row_copy["source_scan_pages"] = list(v_scans)
            if v_ppage:
                row_copy["printed_page"] = v_ppage
            merged_rows.append(row_copy)
            continue

        rr = aligned_r[data_pos] if data_pos < len(aligned_r) else None
        data_pos += 1

        v_cells = list(vr.get("cells") or [])
        if rr is None:
            r_cells = [""] * len(r_cols)
        else:
            r_cells = list(rr.get("cells") or [])
            if len(r_cells) != len(r_cols):
                warnings.append(
                    f"Recto row {vr.get('row_index')} ({vr.get('row_label')}) had {len(r_cells)} "
                    f"cells, expected {len(r_cols)}."
                )

        row_scans = list(dict.fromkeys(v_scans + (r_scans if rr is not None else [])))
        row_ppage = spread_ppage if (rr is not None and spread_ppage) else v_ppage
        v_healed = [int(c) for c in (vr.get("healed_cols") or [])]
        r_healed = [len(v_cols) + int(c) for c in ((rr or {}).get("healed_cols") or [])]
        merged_healed = sorted(set(v_healed + r_healed))
        row_out: dict[str, Any] = {
            "row_index": len(merged_rows),
            "source_row_index": vr.get("source_row_index", vr.get("row_index", len(merged_rows))),
            "row_type": vr.get("row_type"),
            "group_path": list(vr.get("group_path") or []),
            "row_label": vr.get("row_label", ""),
            "cells": v_cells + r_cells,
        }
        if merged_healed:
            row_out["healed_cols"] = merged_healed
        crop_ref = vr.get("crop_provenance_ref") or (rr or {}).get("crop_provenance_ref")
        if crop_ref:
            row_out["crop_provenance_ref"] = crop_ref
        if row_scans:
            row_out["source_scan_page"] = row_scans[0]
            row_out["source_scan_pages"] = row_scans
        if rr is not None:
            if r_scans:
                row_out["recto_source_scan_page"] = r_scans[0]
            if rr.get("source_row_index", rr.get("row_index")) is not None:
                row_out["recto_source_row_index"] = rr.get("source_row_index", rr.get("row_index"))
        if row_ppage:
            row_out["printed_page"] = row_ppage
        merged_rows.append(row_out)

    stitched: dict[str, Any] = {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": spread_ppage,
        "table_title": f"{verso.get('table_title', '').strip()} {recto.get('table_title', '').strip()}".strip(),
        "is_facing_spread_half": "none",
        "columns": merged_cols,
        "rows": merged_rows,
        "footnotes": list(
            dict.fromkeys(list(verso.get("footnotes") or []) + list(recto.get("footnotes") or []))
        ),
        "source_scan_pages": list(dict.fromkeys(v_scans + r_scans)),
        "needs_guided_retry": needs_guided_retry,
    }
    return stitched, warnings


def _norm_header_seg(text: str) -> str:
    s = " ".join(str(text or "").split()).lower()
    s = s.replace("—", "-").replace("–", "-")
    s = re.sub(r"[.,;:]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _col_signature(table: dict[str, Any]) -> tuple[str, ...]:
    cols = table.get("columns") or []
    return tuple(
        " > ".join(_norm_header_seg(h) for h in (c.get("header_path") or []) if _norm_header_seg(h))
        for c in cols
    )


def _printed_col_range(table: dict[str, Any]) -> tuple[str, ...]:
    cols = table.get("columns") or []
    return tuple(str(c.get("printed_col_num") or "").strip().strip("().") for c in cols)


def _strip_contd(title: str) -> str:
    s = " ".join(str(title or "").split()).lower()
    s = re.sub(r"[—–\-.,:]*\b(?:contd|continued|cont|concluded)\.?\b", "", s)
    return re.sub(r"[\s.—–\-]+$", "", s).strip()


_BARE_COL_INDEX_RE = re.compile(r"^(?:col(?:umn)?[.\s_-]*)?\(?\d{1,3}\)?\.?$", re.IGNORECASE)


def _is_headerless_continuation_cols(cols: list[dict[str, Any]]) -> bool:
    """Return True if every column has only empty or bare column-index placeholder headers."""
    if not cols:
        return False
    for c in cols:
        hp = [str(h).strip() for h in (c.get("header_path") or []) if str(h).strip()]
        if any(not _BARE_COL_INDEX_RE.match(seg) for seg in hp):
            return False
    return True


def can_continue_vertically(prev_table: dict[str, Any], next_table: dict[str, Any]) -> bool:
    """Return True if next_table is a vertical multi-page continuation of prev_table."""
    p_cols = prev_table.get("columns") or []
    n_cols = next_table.get("columns") or []
    if not p_cols or len(p_cols) != len(n_cols):
        return False

    p_rows = [r for r in (prev_table.get("rows") or []) if r.get("row_type") != "section_header"]
    if p_rows and p_rows[-1].get("row_type") == "grand_total":
        return False

    prev_title = str(prev_table.get("table_title") or "")
    next_title = str(next_table.get("table_title") or "")
    if "concluded" in prev_title.lower():
        return False

    # Never merge two tables with distinct explicit table identifiers (e.g. No. II. A vs No. II. B)
    p_ids = _TABLE_ID_RE.findall(prev_title.lower())
    n_ids = _TABLE_ID_RE.findall(next_title.lower())
    if p_ids and n_ids and p_ids[0].strip() != n_ids[0].strip():
        return False

    p_sig = _col_signature(prev_table)
    n_sig = _col_signature(next_table)
    if any(p_sig) and p_sig == n_sig:
        return True

    next_low = next_title.lower()
    has_contd = any(k in next_low for k in ("contd", "continued", "cont."))

    # Headerless multi-page continuation (common in 1961-1981 PCAs and DCHBs)
    if (
        any(p_sig)
        and not _is_headerless_continuation_cols(p_cols)
        and _is_headerless_continuation_cols(n_cols)
        and (not next_title.strip() or (has_contd and not n_ids))
    ):
        return True

    # Check printed_col_num sequence equality + continuation/matching title
    p_pcols = _printed_col_range(prev_table)
    n_pcols = _printed_col_range(next_table)
    nonempty_pcols = sum(1 for x in p_pcols if x)
    pcols_match = nonempty_pcols >= max(1, len(p_cols) // 2) and p_pcols == n_pcols

    p_base = _strip_contd(prev_title)
    n_base = _strip_contd(next_title)
    titles_similar = bool(
        p_base and n_base and SequenceMatcher(None, p_base, n_base).ratio() >= 0.75
    )

    if pcols_match and (has_contd or titles_similar):
        return True

    # Fuzzy header signature fallback (>= 85% columns match) when titles match or say contd
    if any(p_sig) and any(n_sig):
        hdr_matches = sum(1 for a, b in zip(p_sig, n_sig) if a == b)
        if hdr_matches / len(p_sig) >= 0.85 and (has_contd or titles_similar):
            return True

    return False


def _stamp_row_provenance(table: dict[str, Any]) -> list[dict[str, Any]]:
    t_scans = list(table.get("source_scan_pages") or [])
    t_ppage = str(table.get("printed_page_number") or "").strip()
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(table.get("rows") or []):
        rc = dict(r)
        rc["group_path"] = list(rc.get("group_path") or [])
        rc["cells"] = list(rc.get("cells") or [])
        if rc.get("healed_cols"):
            rc["healed_cols"] = [int(c) for c in rc["healed_cols"]]
        rc.setdefault("source_row_index", r.get("row_index", idx))
        if "source_scan_pages" not in rc and t_scans:
            rc["source_scan_pages"] = list(t_scans)
        if "source_scan_page" not in rc and t_scans:
            rc["source_scan_page"] = t_scans[0]
        if "printed_page" not in rc and t_ppage:
            rc["printed_page"] = t_ppage
        out.append(rc)
    return out


def stitch_vertical_continuations(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge consecutive tables that continue the same schema across multiple pages."""
    if not tables:
        return []

    stitched_list: list[dict[str, Any]] = []
    cur = dict(tables[0])
    cur["rows"] = _stamp_row_provenance(cur)
    cur["footnotes"] = list(cur.get("footnotes") or [])
    cur["source_scan_pages"] = list(cur.get("source_scan_pages") or [])

    for nxt in tables[1:]:
        nxt_rows = _stamp_row_provenance(nxt)
        if can_continue_vertically(cur, nxt):
            base_idx = len(cur["rows"])
            for offset, rc in enumerate(nxt_rows):
                rc["row_index"] = base_idx + offset
                cur["rows"].append(rc)
            cur["footnotes"] = list(
                dict.fromkeys(cur["footnotes"] + list(nxt.get("footnotes") or []))
            )
            cur["source_scan_pages"] = list(
                dict.fromkeys(cur["source_scan_pages"] + list(nxt.get("source_scan_pages") or []))
            )
            cur["printed_page_number"] = (
                f"{cur.get('printed_page_number', '')}, {nxt.get('printed_page_number', '')}"
            ).strip(", ")
            if cur.get("needs_guided_retry") or nxt.get("needs_guided_retry"):
                cur["needs_guided_retry"] = True
        else:
            for idx, r in enumerate(cur["rows"]):
                r["row_index"] = idx
            stitched_list.append(cur)
            cur = dict(nxt)
            cur["rows"] = nxt_rows
            cur["footnotes"] = list(cur.get("footnotes") or [])
            cur["source_scan_pages"] = list(cur.get("source_scan_pages") or [])

    for idx, r in enumerate(cur["rows"]):
        r["row_index"] = idx
    stitched_list.append(cur)
    return stitched_list
