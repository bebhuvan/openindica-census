"""Band merging, facing-spread (verso + recto) pairing/alignment, and vertical continuation stitching."""

from __future__ import annotations

import re
from collections.abc import Sequence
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
_STRICT_ROMAN_RE = re.compile(
    r"^m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$",
    re.IGNORECASE,
)
_ROMAN_VALS = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
_TRU_REF_HEADER_RE = re.compile(
    r"\btotal\b.*\brural\b.*\burban\b|\bt\s*/\s*r\s*/\s*u\b",
    re.IGNORECASE,
)
_SERIAL_REF_HEADER_RE = re.compile(
    r"^(?:(?:sl|sr|s)\.?\s*no\.?|serial\s*(?:no\.?|number)?|(?:l\.?\s*c\.?|location\s+code)\s*(?:no\.?|number)?)$",
    re.IGNORECASE,
)
_LABEL_REF_HEADER_RE = re.compile(
    r"\b(?:name\s+of\s+(?:village|town|district|state|tehsil|taluk)|"
    r"state\s*/\s*district|country\s*/\s*state|district\s*/\s*tehsil|village\s*/\s*town|unit)\b",
    re.IGNORECASE,
)
_UA_HEADER_RE = re.compile(
    r"\b(?:urban\s+agglomeration|u\.?\s*a\.?|town\s+group)\b",
    re.IGNORECASE,
)
_UA_COMP_PREFIX_RE = re.compile(r"^\(\s*([a-zivx]{1,4})\s*\)\s+\S", re.IGNORECASE)
_SECTOR_SUFFIX_RE = re.compile(r"(?:[\s.…—–\-]+)(?:total|rural|urban|[tru])$", re.IGNORECASE)
_CONT_SECTION_RE = re.compile(
    r"(?:—|–|-|\s)\b(?:contd|concld|continued|concluded)\.?\b",
    re.IGNORECASE,
)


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
    anchor_data_cross = {t_bucket, b_bucket} == {"data", "anchor"}
    if t_bucket != b_bucket and not anchor_data_cross:
        return False, 0.0, False

    lt = normalize_row_label(r_top.get("row_label", ""))
    lb = normalize_row_label(r_bot.get("row_label", ""))
    if anchor_data_cross and (not lt or not lb):
        return False, 0.0, bool(lt or lb)

    lbl_sim = 1.0
    sex_prefix_compat = False
    if lt and lb:
        lbl_sim = SequenceMatcher(None, lt, lb).ratio()
        lt_s = _LEADING_NUM_RE.sub("", lt).strip()
        lb_s = _LEADING_NUM_RE.sub("", lb).strip()
        if lt_s and lb_s:
            lbl_sim = max(lbl_sim, SequenceMatcher(None, lt_s, lb_s).ratio())
        min_lbl = 0.85 if anchor_data_cross else 0.72
        if lbl_sim < min_lbl:
            # Handle band-split label asymmetry where one band emits 'Females..' (with group_path)
            # and the overlapping band emits '2. Sangli .. Females.' — require strong numeric match.
            pure_sex_tokens = ("males", "male", "females", "female")
            if not anchor_data_cross and (
                (lt_s in pure_sex_tokens and lb_s.endswith(f" {lt_s}"))
                or (lb_s in pure_sex_tokens and lt_s.endswith(f" {lb_s}"))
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
    is_informative = bool(lt or lb or "anchor" in (t_bucket, b_bucket) or any(x != "0" for x in ct))

    if bool(lt) != bool(lb) and "anchor" not in (t_bucket, b_bucket) and cell_frac < 0.90:
        return False, 0.0, is_informative

    min_cell_frac = 0.85 if (sex_prefix_compat or anchor_data_cross) else 0.75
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

    if winner.get("row_type") == "data":
        for other in (r_top, r_bot):
            if other.get("row_type") in _ANCHOR_ROW_TYPES:
                winner["row_type"] = other["row_type"]
                break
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
    overlap_window: int = 22,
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

    max_b_start = min(14, max(0, head_len - 1))
    top_head_sigs = [
        tuple(normalize_cell_value(c) for c in (r.get("cells") or []))
        for r in top_rows[: min(16, len(top_rows))]
        if r.get("row_type") != "section_header"
    ]
    for b_start in range(max_b_start + 1):
        max_k = min(tail_len, head_len - b_start)
        for k in range(max_k, 0, -1):
            if b_start > 6 and k < 2:
                continue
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

            # Reduce skip penalty when skipped leading bottom rows merely echo top-of-page header-crop rows
            echo_skipped = 0
            if b_start > 0 and top_head_sigs:
                top_sig_set = set(top_head_sigs)
                for skipped_r in head[:b_start]:
                    if skipped_r.get("row_type") == "section_header":
                        echo_skipped += 1
                        continue
                    s_cells = [normalize_cell_value(c) for c in (skipped_r.get("cells") or [])]
                    if tuple(s_cells) in top_sig_set or any(x == "[illegible]" for x in s_cells):
                        echo_skipped += 1
            non_echo_b_start = max(0, b_start - echo_skipped)
            skip_penalty = 0.5 * non_echo_b_start + 0.1 * echo_skipped

            score = (
                k * 2.0
                + sum(sims)
                + (1.5 * anchor_matches)
                + (1.0 if k >= 2 else 0.0)
                - skip_penalty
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


def _roman_to_int(token: str) -> int | None:
    s = token.strip().lower()
    if not s or not _STRICT_ROMAN_RE.fullmatch(s):
        return None
    total = 0
    prev = 0
    for ch in reversed(s):
        val = _ROMAN_VALS[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if total > 0 else None


def _parse_int_token(val: Any) -> int | None:
    s = str(val or "").strip()
    if not s:
        return None
    s = re.sub(r"^(?:page|p\.?)\s*", "", s, flags=re.IGNORECASE).strip()
    s = s.strip("().[] \t")
    s = re.sub(r"^(?:page|p\.?)\s*", "", s, flags=re.IGNORECASE).strip("().[] \t")
    if not s:
        return None
    if s.isdigit():
        num = int(s)
        return num if num > 0 else None
    return _roman_to_int(s)


def _is_reference_col(col: dict[str, Any]) -> tuple[bool, str]:
    """Return `(is_ref, kind)` for repeated reference/guide columns (`printed_col_num <= 3`)."""
    pnum = _parse_int_token(col.get("printed_col_num"))
    if pnum is None or pnum > 3:
        return False, ""
    hdr = " ".join(
        _norm_header_seg(h) for h in (col.get("header_path") or []) if _norm_header_seg(h)
    )
    if _TRU_REF_HEADER_RE.search(hdr):
        return True, "tru"
    if _SERIAL_REF_HEADER_RE.match(hdr):
        return True, "serial"
    if _LABEL_REF_HEADER_RE.search(hdr):
        return True, "label"
    if pnum == 3 and "census year" in hdr:
        return True, "year"
    return False, ""


def _trailing_reference_col_start(cols: list[dict[str, Any]]) -> int:
    """Return start index of trailing right-margin repeated reference columns (`pnum <= 3` after `>= 5`)."""
    if len(cols) < 2:
        return len(cols)
    cut = len(cols)
    while cut > 1:
        is_ref, _ = _is_reference_col(cols[cut - 1])
        if not is_ref:
            break
        prev_nums = [
            n
            for c in cols[: cut - 1]
            if (n := _parse_int_token(c.get("printed_col_num"))) is not None
        ]
        if not prev_nums or max(prev_nums) < 5:
            break
        cut -= 1
    return cut


def _first_printed_col_num(table: dict[str, Any]) -> int | None:
    cols = table.get("columns") or []
    active = cols[: _trailing_reference_col_start(cols)]
    for col in active:
        n = _parse_int_token(col.get("printed_col_num"))
        if n is not None:
            return n
    return None


def _last_printed_col_num(table: dict[str, Any]) -> int | None:
    cols = table.get("columns") or []
    active = cols[: _trailing_reference_col_start(cols)]
    for col in reversed(active):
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


def _extract_col_pnum_runs(
    cols: list[dict[str, Any]],
    *,
    strip_leading_refs: bool = False,
) -> list[list[int]] | None:
    """Partition `cols`'s numeric `printed_col_num`s into contiguous `+1` runs, or `None` if non-numeric/unordered."""
    start_idx = 0
    if strip_leading_refs:
        lead, _ = _split_leading_reference_cols(cols)
        start_idx = len(lead)
    end_idx = _trailing_reference_col_start(cols)
    active = cols[start_idx:end_idx]
    if not active:
        return None
    nums: list[int] = []
    for c in active:
        n = _parse_int_token(c.get("printed_col_num"))
        if n is None:
            return None
        nums.append(n)
    runs: list[list[int]] = [[nums[0]]]
    for n in nums[1:]:
        if n == runs[-1][-1] + 1:
            runs[-1].append(n)
        elif n > runs[-1][-1] + 1:
            runs.append([n])
        else:
            return None
    return runs


def _is_interleaved_multi_tier_spread(
    v_cols: list[dict[str, Any]],
    r_cols: list[dict[str, Any]],
) -> bool:
    """Return True when facing verso & recto pages stack K >= 2 interleaved horizontal column tiers."""
    v_runs = _extract_col_pnum_runs(v_cols, strip_leading_refs=True)
    r_runs = _extract_col_pnum_runs(r_cols, strip_leading_refs=False)
    if not v_runs or not r_runs or len(v_runs) < 2 or len(v_runs) != len(r_runs):
        return False
    for k_i in range(len(v_runs)):
        if v_runs[k_i][-1] + 1 != r_runs[k_i][0]:
            return False
        if k_i + 1 < len(v_runs) and r_runs[k_i][-1] + 1 != v_runs[k_i + 1][0]:
            return False
    return True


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
    page_continues = vp is not None and rp is not None and vp % 2 == 0 and rp == vp + 1
    interleaved_tiers = _is_interleaved_multi_tier_spread(v_cols, r_cols)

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
            or (
                not interleaved_tiers
                and v_last_col is not None
                and r_first_col is not None
                and r_first_col <= v_last_col
            )
        )
    ):
        return False
    if (
        not interleaved_tiers
        and v_last_col is not None
        and r_first_col is not None
        and r_first_col <= v_last_col
    ):
        return False
    if interleaved_tiers and (
        page_continues
        or r_half == "recto_right"
        or r_class == "statistical_table_spread_recto"
    ):
        return True

    # Guard against pairing a headerless vertical continuation page (e.g. rotated 1971 broadsheets
    # n0034 -> n0035) as a horizontal facing spread when the VLM mis-tagged it `recto_right` and the
    # two pages cover disjoint geographic entities under the same vertical column width.
    if (
        not col_continues
        and _is_headerless_continuation_cols(r_cols)
        and can_continue_vertically(verso, recto)
    ):
        v_ents = {
            e
            for row in v_data
            if (e := _clean_entity_name_for_chain(row))
        }
        r_ents = {
            e
            for row in r_data
            if (e := _clean_entity_name_for_chain(row))
        }
        if len(v_ents) >= 3 and len(r_ents) >= 3:
            overlap = len(v_ents & r_ents) / min(len(v_ents), len(r_ents))
            if overlap < 0.25:
                return False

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


def _is_all_nil_sector_data_row(row: dict[str, Any]) -> bool:
    """Return True if all non-sector data cells of `row` are nil (`..`, `-`, `Nil`, blank) without `[illegible]`."""
    cells = [str(c).strip() for c in (row.get("cells") or [])]
    if not cells:
        return False
    start = 1 if cells[0].lower().rstrip(".") in ("t", "r", "u", "total", "rural", "urban") else 0
    data_slice = cells[start:]
    if not data_slice:
        return False
    return all(normalize_cell_value(c) == "0" for c in data_slice)


def _norm_nonref_sig_cell(raw: str) -> str:
    s = str(raw or "").strip()
    # Strip dual-area `(a) <num>` prefix + `(b)` tag so `(a) 49\n(b) 49` on T matches `49` on U/R
    s = re.sub(r"^\(\s*a\s*\)\s*[\d,.\u00b7]+\s*", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"^\(\s*b\s*\)\s*", "", s, flags=re.IGNORECASE).strip()
    return normalize_cell_value(s)


def _norm_nonref_sig(row: dict[str, Any]) -> tuple[str, ...]:
    cells = [str(c).strip() for c in (row.get("cells") or [])]
    start = 1 if cells and cells[0].lower().rstrip(".") in ("t", "r", "u", "total", "rural", "urban") else 0
    return tuple(_norm_nonref_sig_cell(c) for c in cells[start:])


def _sigs_agree_twin(s1: tuple[str, ...], s2: tuple[str, ...], min_ratio: float = 0.80) -> bool:
    if not s1 or len(s1) != len(s2) or not any(x != "0" for x in s1):
        return False
    agree = sum(1 for a, b in zip(s1, s2) if a == b) / len(s1)
    return agree >= min_ratio


def _find_omitted_nil_sector_indices(
    v_data: list[dict[str, Any]],
    r_data: list[dict[str, Any]],
) -> list[int] | None:
    """Locate omitted all-`..` `R`/`U` rows on label-less recto pages between identical `T == U` (or `T == R`) twins."""
    import itertools

    diff = len(v_data) - len(r_data)
    if not (1 <= diff <= 4) or not r_data:
        return None

    v_sigs = [_norm_nonref_sig(r) for r in v_data]
    r_sigs = [_norm_nonref_sig(r) for r in r_data]

    candidates: list[tuple[int, int, int]] = []  # (nil_v_idx, twin1_v_idx, twin2_v_idx)
    for vi in range(len(v_data)):
        if not _is_all_nil_sector_data_row(v_data[vi]):
            continue
        # Pattern 1: T (vi-1), R=.. (vi), U (vi+1) with T == U and non-zero
        if (
            0 <= vi - 1
            and vi + 1 < len(v_data)
            and _sigs_agree_twin(v_sigs[vi - 1], v_sigs[vi + 1])
        ):
            candidates.append((vi, vi - 1, vi + 1))
        # Pattern 2: T (vi-2), R (vi-1), U=.. (vi) with T == R and non-zero
        elif (
            0 <= vi - 2
            and _sigs_agree_twin(v_sigs[vi - 2], v_sigs[vi - 1])
        ):
            candidates.append((vi, vi - 2, vi - 1))

    if len(candidates) < diff:
        return None

    for combo in itertools.combinations(candidates, diff):
        omitted_set = {c[0] for c in combo}
        if len(omitted_set) != diff:
            continue
        v_to_r: dict[int, int] = {}
        r_cursor = 0
        for vi in range(len(v_data)):
            if vi not in omitted_set:
                v_to_r[vi] = r_cursor
                r_cursor += 1
        all_twins_match = True
        for nil_vi, vt1, vt2 in combo:
            rt1 = v_to_r.get(vt1)
            rt2 = v_to_r.get(vt2)
            if rt1 is None or rt2 is None or rt1 >= len(r_sigs) or rt2 >= len(r_sigs):
                all_twins_match = False
                break
            rs1, rs2 = r_sigs[rt1], r_sigs[rt2]
            if not rs1 or len(rs1) != len(rs2):
                all_twins_match = False
                break
            agree = sum(1 for a, b in zip(rs1, rs2) if a == b) / len(rs1)
            if agree < 0.85:
                all_twins_match = False
                break
            # Reject if recto already kept an explicit all-nil row at this exact slot!
            if any(x != "0" for x in rs1) and rt2 == rt1 + 2 and all(x == "0" for x in r_sigs[rt1 + 1]):
                all_twins_match = False
                break
            if (
                nil_vi == vt2 + 1
                and rt2 + 1 < len(r_sigs)
                and all(x == "0" for x in r_sigs[rt2 + 1])
                and (nil_vi + 1 >= len(v_data) or not _is_all_nil_sector_data_row(v_data[nil_vi + 1]))
            ):
                all_twins_match = False
                break
        if all_twins_match:
            return sorted(omitted_set)
    return None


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

    # Check spine-populated 1-to-1 alignment first when auxiliary left-only rows (e.g. 1961 `(a)` area rows)
    # leave trailing gutter-facing verso columns blank while recto has the exact populated row count.
    if len(v_data) > len(r_data):
        max_v_cells = max((len(r.get("cells") or []) for r in v_data), default=0)
        tail_start = max(2, max_v_cells - 3) if max_v_cells >= 3 else max(0, max_v_cells - 1)
        if max_v_cells >= 2:
            gutter_active = [
                i
                for i, r in enumerate(v_data)
                if any(str(c).strip() for c in (r.get("cells") or [])[tail_start:])
            ]
            if len(gutter_active) == len(r_data) and (
                not v_anc
                or not r_anc
                or [gutter_active[ra] for ra in r_anc if ra < len(gutter_active)] == v_anc
            ):
                aligned_g: list[dict[str, Any] | None] = [None] * len(v_data)
                for r_pos, v_pos in enumerate(gutter_active):
                    aligned_g[v_pos] = r_data[r_pos]
                return aligned_g

        # Check omitted all-nil (`..`) sector rows between identical T == U / T == R twins on recto
        omitted_nil = _find_omitted_nil_sector_indices(v_data, r_data)
        if omitted_nil is not None:
            omitted_set = set(omitted_nil)
            max_r_w = max((len(r.get("cells") or []) for r in r_data), default=0)
            aligned_nil: list[dict[str, Any] | None] = []
            r_cursor = 0
            for vi in range(len(v_data)):
                if vi in omitted_set:
                    aligned_nil.append(
                        {
                            "row_index": None,
                            "source_row_index": None,
                            "row_type": "data",
                            "cells": [".."] * max_r_w,
                            "_synthetic_omitted_nil": True,
                        }
                    )
                else:
                    aligned_nil.append(r_data[r_cursor])
                    r_cursor += 1
            return aligned_nil

    used_pseudo = False
    if not r_anc and v_anc:
        r_anc = _infer_recto_pseudo_anchors_from_slashes(r_data)
        used_pseudo = bool(r_anc)

    anchor_pairs = _align_anchors_dp(v_anc, r_anc, len(v_data), len(r_data), v_data, r_data)
    if not anchor_pairs:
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
        # Guard against bleeding a recto group header onto a flat 1-level verso schema (e.g. DCHB cols 11..14 <- 'Land use').
        v_has_matching_depth = any(
            len([str(x).strip() for x in (vc.get("header_path") or []) if str(x).strip()])
            >= len(r0_hp)
            for vc in v_cols
        )
        if v_has_matching_depth:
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
    raw_r_cols = recto.get("columns") or []
    r_keep_len = _trailing_reference_col_start(raw_r_cols)
    r_cols = raw_r_cols[:r_keep_len]
    stripped_r_refs: list[tuple[int, str]] = [
        (idx, _is_reference_col(raw_r_cols[idx])[1])
        for idx in range(r_keep_len, len(raw_r_cols))
    ]
    v_rows = verso.get("rows") or []
    r_rows = recto.get("rows") or []

    v_tru_col_idx: int | None = None
    for vi, vc in enumerate(v_cols):
        if _is_reference_col(vc) == (True, "tru"):
            v_tru_col_idx = vi
            break

    merged_cols: list[dict[str, Any]] = []
    for i, vc in enumerate(v_cols):
        c_out = {
            "col_index": i,
            "printed_col_num": vc.get("printed_col_num", ""),
            "header_path": list(vc.get("header_path") or []),
            "spread_slot": 0,
            "spread_half": "verso",
            "source_col_index": int(vc.get("source_col_index", i)),
        }
        merged_cols.append(c_out)
    offset = len(merged_cols)
    recto_merged_slice: list[dict[str, Any]] = []
    for i, rc in enumerate(r_cols):
        c_out = {
            "col_index": offset + i,
            "printed_col_num": rc.get("printed_col_num", ""),
            "header_path": list(rc.get("header_path") or []),
            "spread_slot": 0,
            "spread_half": "recto",
            "source_col_index": int(rc.get("source_col_index", i)),
        }
        recto_merged_slice.append(c_out)
    _repair_gutter_straddled_headers(merged_cols, recto_merged_slice)
    merged_cols.extend(recto_merged_slice)
    interleaved_perm: list[int] | None = None
    if _is_interleaved_multi_tier_spread(v_cols, r_cols):
        interleaved_perm = sorted(
            range(len(merged_cols)),
            key=lambda idx: (
                _parse_int_token(merged_cols[idx].get("printed_col_num")) or (10_000 + idx),
                idx,
            ),
        )
        reordered_cols: list[dict[str, Any]] = []
        for new_ci, old_ci in enumerate(interleaved_perm):
            cc = dict(merged_cols[old_ci])
            cc["col_index"] = new_ci
            reordered_cols.append(cc)
        merged_cols = reordered_cols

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
        harvested_label = ""
        if rr is None:
            r_cells = [""] * len(r_cols)
        else:
            raw_r_cells = list(rr.get("cells") or [])
            if len(raw_r_cells) == len(raw_r_cols) and r_keep_len < len(raw_r_cols):
                for s_idx, s_kind in stripped_r_refs:
                    s_val = str(raw_r_cells[s_idx] or "").strip()
                    if not s_val:
                        continue
                    if s_kind == "label" and not harvested_label and not s_val.isdigit():
                        harvested_label = s_val
                    elif (
                        s_kind == "tru"
                        and v_tru_col_idx is not None
                        and v_tru_col_idx < len(v_cells)
                        and not str(v_cells[v_tru_col_idx] or "").strip()
                    ):
                        v_cells[v_tru_col_idx] = s_val
                r_cells = raw_r_cells[:r_keep_len]
            else:
                r_cells = raw_r_cells[:r_keep_len] if len(raw_r_cells) > len(r_cols) and r_keep_len < len(raw_r_cols) else raw_r_cells
            if len(r_cells) != len(r_cols):
                warnings.append(
                    f"Recto row {vr.get('row_index')} ({vr.get('row_label')}) had {len(r_cells)} "
                    f"cells, expected {len(r_cols)}."
                )

        row_scans = list(dict.fromkeys(v_scans + (r_scans if rr is not None else [])))
        row_ppage = spread_ppage if (rr is not None and spread_ppage) else v_ppage
        v_healed = [int(c) for c in (vr.get("healed_cols") or [])]
        r_healed = [
            len(v_cols) + int(c)
            for c in ((rr or {}).get("healed_cols") or [])
            if int(c) < len(r_cols)
        ]
        merged_healed = sorted(set(v_healed + r_healed))
        final_row_label = vr.get("row_label", "")
        if not str(final_row_label or "").strip() and harvested_label:
            final_row_label = harvested_label
        v_src_sp = v_scans[0] if v_scans else vr.get("source_scan_page")
        v_src_ri = vr.get("source_row_index", vr.get("row_index", len(merged_rows)))
        rr_is_real = rr is not None and not rr.get("_synthetic_omitted_nil")
        r_src_sp = (
            (r_scans[0] if r_scans else rr.get("source_scan_page")) if rr_is_real else None
        )
        r_src_ri = (
            rr.get("source_row_index", rr.get("row_index")) if rr_is_real else None
        )
        combined_cells = v_cells + r_cells
        if interleaved_perm is not None and len(combined_cells) == len(interleaved_perm):
            combined_cells = [combined_cells[old_ci] for old_ci in interleaved_perm]
            if merged_healed:
                inv_perm = {old_ci: new_ci for new_ci, old_ci in enumerate(interleaved_perm)}
                merged_healed = sorted(inv_perm[c] for c in merged_healed if c in inv_perm)
        row_out: dict[str, Any] = {
            "row_index": len(merged_rows),
            "source_row_index": v_src_ri,
            "row_type": vr.get("row_type"),
            "group_path": list(vr.get("group_path") or []),
            "row_label": final_row_label,
            "cells": combined_cells,
            "spread_sources": {
                "0": {
                    "verso_scan_page": None if v_src_sp is None else int(v_src_sp),
                    "verso_row_index": None if v_src_ri is None else int(v_src_ri),
                    "recto_scan_page": None if r_src_sp is None else int(r_src_sp),
                    "recto_row_index": None if r_src_ri is None else int(r_src_ri),
                }
            },
        }
        if merged_healed:
            row_out["healed_cols"] = merged_healed
        crop_ref = vr.get("crop_provenance_ref") or (rr or {}).get("crop_provenance_ref")
        if crop_ref:
            row_out["crop_provenance_ref"] = crop_ref
        if row_scans:
            row_out["source_scan_page"] = row_scans[0]
            row_out["source_scan_pages"] = row_scans
        if rr_is_real and rr is not None:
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


def _ensure_table_slot_provenance(table: dict[str, Any]) -> dict[str, Any]:
    """Ensure every column has `(spread_slot, spread_half, source_col_index)` and every row has `spread_sources`."""
    raw_cols = table.get("columns") or []
    cols: list[dict[str, Any]] = []
    for idx, c in enumerate(raw_cols):
        cc = dict(c)
        cc.setdefault("spread_slot", 0)
        cc.setdefault("spread_half", "verso")
        cc.setdefault("source_col_index", idx)
        cols.append(cc)

    has_recto_cols = any(c.get("spread_half") == "recto" for c in cols)
    t_scans = [int(sp) for sp in (table.get("source_scan_pages") or [])]
    rows: list[dict[str, Any]] = []
    for idx, r in enumerate(table.get("rows") or []):
        rc = dict(r)
        if rc.get("row_type") == "section_header":
            rows.append(rc)
            continue
        existing_ss = rc.get("spread_sources")
        if isinstance(existing_ss, dict) and existing_ss:
            rc["spread_sources"] = {str(k): dict(v) for k, v in existing_ss.items()}
        else:
            v_sp = rc.get("source_scan_page")
            if v_sp is None and t_scans:
                v_sp = t_scans[0]
            v_ri = rc.get("source_row_index", rc.get("row_index", idx))
            r_sp = rc.get("recto_source_scan_page")
            if r_sp is None and has_recto_cols and len(t_scans) >= 2:
                r_sp = t_scans[1]
            r_ri = rc.get("recto_source_row_index")
            if r_ri is None and r_sp is not None:
                r_ri = v_ri
            rc["spread_sources"] = {
                "0": {
                    "verso_scan_page": None if v_sp is None else int(v_sp),
                    "verso_row_index": None if v_ri is None else int(v_ri),
                    "recto_scan_page": None if r_sp is None else int(r_sp),
                    "recto_row_index": None if r_ri is None else int(r_ri),
                }
            }
        rows.append(rc)

    out = dict(table)
    out["columns"] = cols
    out["rows"] = rows
    return out


def resolve_cell_provenance(
    row: dict[str, Any],
    col: dict[str, Any],
    default_scan_pages: Sequence[int] | None = None,
    *,
    fallback_to_row_scan: bool = False,
) -> tuple[int | None, int | None]:
    """Resolve `(scan_page, source_row_index)` for `(row, col)` across N-spread stitched tables.

    When `fallback_to_row_scan=False` (default, for Paddle witness & Stage-1 crop/heal routing),
    returns `(None, None)` if the row was unprinted on `col`'s page (e.g. a 1961 `(a)` area-only row
    padded on Spread 2/3, or a vertically synthesized `T/R/U` cell). When `fallback_to_row_scan=True`
    (for `census_cells.scan_page` / `source_page_url`), falls back to the row's primary scan page.
    """
    c_idx = col.get("col_index")
    syn_cols = row.get("synthesized_col_indices") or ()
    if c_idx is not None and int(c_idx) in syn_cols:
        if not fallback_to_row_scan:
            return None, None
        fb_sp = row.get("source_scan_page")
        if fb_sp is None and default_scan_pages:
            fb_sp = default_scan_pages[0]
        fb_ri = row.get("source_row_index", row.get("row_index"))
        return (
            None if fb_sp is None else int(fb_sp),
            None if fb_ri is None else int(fb_ri),
        )

    slot = int(col.get("spread_slot", 0) or 0)
    is_recto = col.get("spread_half") == "recto"
    sources = row.get("spread_sources")
    slot_entry: dict[str, Any] | None = None
    if isinstance(sources, dict):
        cand = sources.get(str(slot))
        if cand is None:
            cand = sources.get(slot)  # type: ignore[call-overload]
        if isinstance(cand, dict):
            slot_entry = cand

    if slot_entry is not None:
        sp = slot_entry.get("recto_scan_page" if is_recto else "verso_scan_page")
        ri = slot_entry.get("recto_row_index" if is_recto else "verso_row_index")
        if sp is None and fallback_to_row_scan:
            sp = slot_entry.get("verso_scan_page")
            ri = slot_entry.get("verso_row_index")
            if sp is None:
                sp = row.get("source_scan_page")
                ri = row.get("source_row_index", row.get("row_index"))
            if sp is None and default_scan_pages:
                sp = default_scan_pages[0]
        return (
            None if sp is None else int(sp),
            None if ri is None else int(ri),
        )

    if is_recto:
        sp = row.get("recto_source_scan_page")
        if sp is None and default_scan_pages and len(default_scan_pages) >= 2 * slot + 2:
            sp = default_scan_pages[2 * slot + 1]
        ri = row.get("recto_source_row_index")
        if ri is None and sp is not None:
            ri = row.get("source_row_index", row.get("row_index"))
    else:
        sp = row.get("source_scan_page")
        if sp is None and default_scan_pages and len(default_scan_pages) >= 2 * slot + 1:
            sp = default_scan_pages[2 * slot]
        ri = row.get("source_row_index", row.get("row_index"))
    if sp is None and fallback_to_row_scan:
        sp = row.get("source_scan_page")
        if sp is None and default_scan_pages:
            sp = default_scan_pages[0]
    return (
        None if sp is None else int(sp),
        None if ri is None else int(ri),
    )


def group_columns_by_page_half(
    columns: Sequence[dict[str, Any]],
) -> list[tuple[tuple[int, str], list[int]]]:
    """Group 0-based global column indices by `(spread_slot, spread_half)` ordered by `source_col_index`."""
    buckets: dict[tuple[int, str], list[tuple[int, int]]] = {}
    for global_ci, col in enumerate(columns):
        slot = int(col.get("spread_slot", 0) or 0)
        half = "recto" if col.get("spread_half") == "recto" else "verso"
        src_ci = int(col.get("source_col_index", global_ci))
        buckets.setdefault((slot, half), []).append((src_ci, global_ci))
    ordered_keys = sorted(buckets, key=lambda k: (k[0], 1 if k[1] == "recto" else 0))
    return [(key, [g_ci for _, g_ci in sorted(buckets[key])]) for key in ordered_keys]


def _strip_trailing_reference_cols_from_table(table: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow-copied table with trailing right-margin repeated reference columns stripped."""
    cols = list(table.get("columns") or [])
    keep_len = _trailing_reference_col_start(cols)
    if keep_len >= len(cols):
        return table
    stripped_refs = [
        (idx, _is_reference_col(cols[idx])[1]) for idx in range(keep_len, len(cols))
    ]
    tru_ci = next(
        (i for i, c in enumerate(cols[:keep_len]) if _is_reference_col(c) == (True, "tru")),
        None,
    )
    new_cols: list[dict[str, Any]] = []
    for idx, c in enumerate(cols[:keep_len]):
        cc = dict(c)
        cc["col_index"] = idx
        new_cols.append(cc)
    new_rows: list[dict[str, Any]] = []
    for r in table.get("rows") or []:
        rc = dict(r)
        if rc.get("row_type") == "section_header":
            new_rows.append(rc)
            continue
        cells = list(rc.get("cells") or [])
        if len(cells) == len(cols):
            for s_idx, s_kind in stripped_refs:
                s_val = str(cells[s_idx] or "").strip()
                if not s_val:
                    continue
                if (
                    s_kind == "label"
                    and not str(rc.get("row_label") or "").strip()
                    and not s_val.isdigit()
                ):
                    rc["row_label"] = s_val
                elif (
                    s_kind == "tru"
                    and tru_ci is not None
                    and tru_ci < keep_len
                    and not str(cells[tru_ci] or "").strip()
                ):
                    cells[tru_ci] = s_val
            rc["cells"] = cells[:keep_len]
        if rc.get("healed_cols"):
            rc["healed_cols"] = [int(c) for c in rc["healed_cols"] if int(c) < keep_len]
        new_rows.append(rc)
    out = dict(table)
    out["columns"] = new_cols
    out["rows"] = new_rows
    return out


def _split_leading_reference_cols(
    cols: list[dict[str, Any]],
) -> tuple[list[tuple[int, dict[str, Any], str]], list[tuple[int, dict[str, Any]]]]:
    """Split `cols` into `(leading_ref_cols, data_cols)` when advancing data columns (`>= 4`) follow."""
    leading: list[tuple[int, dict[str, Any], str]] = []
    idx = 0
    while idx < min(2, len(cols)):
        is_ref, kind = _is_reference_col(cols[idx])
        if not is_ref:
            break
        rem_nums = [
            n
            for c in cols[idx + 1 :]
            if (n := _parse_int_token(c.get("printed_col_num"))) is not None
        ]
        if not rem_nums or max(rem_nums) < 4:
            break
        leading.append((idx, cols[idx], kind))
        idx += 1
    data = [(j, cols[j]) for j in range(idx, len(cols))]
    return leading, data


def _clean_entity_name_for_chain(row: dict[str, Any]) -> str:
    candidates = [str(row.get("row_label") or "").strip()]
    gp = row.get("group_path") or []
    if gp:
        candidates.append(str(gp[-1]).strip())
    for raw in candidates:
        if not raw or _CONT_SECTION_RE.search(raw):
            continue
        s = normalize_row_label(raw)
        s = re.sub(r"[*†‡§‖¶@#+$]+", "", s).strip()
        s = _LEADING_NUM_RE.sub("", s).strip()
        s = _SECTOR_SUFFIX_RE.sub("", s).strip()
        s = re.sub(r"\s*\(\s*a\s*\)$", "", s, flags=re.IGNORECASE).strip()
        s = _LABEL_TRAIL_RE.sub("", s).strip()
        if (
            s
            and s
            not in (
                "t",
                "r",
                "u",
                "total",
                "rural",
                "urban",
                "do",
                "ditto",
                "states",
                "union territories",
            )
            and not s.isdigit()
        ):
            return s
    return ""


def _outer_section_containers(table: dict[str, Any]) -> set[str]:
    """Return normalized names of section headers and outer `group_path[0]` State/Section containers."""
    from collections import Counter

    containers: set[str] = set()
    gp0_counts: Counter[str] = Counter()
    for r in table.get("rows") or []:
        if r.get("row_type") == "section_header":
            sec = _clean_entity_name_for_chain({"row_label": _CONT_SECTION_RE.sub("", str(r.get("row_label") or ""))})
            if sec:
                containers.add(sec)
            continue
        gp = r.get("group_path") or []
        if gp:
            raw_g0 = str(gp[0]).strip()
            g0 = _clean_entity_name_for_chain({"row_label": _CONT_SECTION_RE.sub("", raw_g0)})
            if g0:
                gp0_counts[g0] += 1
                if _CONT_SECTION_RE.search(raw_g0) or (
                    len(raw_g0) >= 4 and raw_g0.isupper() and not _LEADING_NUM_RE.match(raw_g0)
                ):
                    containers.add(g0)
    for g0, cnt in gp0_counts.items():
        if cnt >= 6:
            containers.add(g0)
    return containers


def _direct_label_entity_for_chain(row: dict[str, Any]) -> str:
    return _clean_entity_name_for_chain({"row_label": row.get("row_label", "")})


def _can_chain_spreads_horizontally(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Return True if `right` continues `left`'s columns horizontally across the same row block."""
    l_class = str(left.get("page_class") or "")
    r_class = str(right.get("page_class") or "")
    if l_class in _NON_TABLE_CLASSES or r_class in _NON_TABLE_CLASSES:
        return False

    l_cols = left.get("columns") or []
    r_cols = right.get("columns") or []
    if not l_cols or not r_cols:
        return False

    l_title = str(left.get("table_title") or "")
    r_title = str(right.get("table_title") or "")
    l_ids = _TABLE_ID_RE.findall(l_title.lower())
    r_ids = _TABLE_ID_RE.findall(r_title.lower())
    if l_ids and r_ids and l_ids[0].strip() != r_ids[0].strip():
        return False

    _, l_data_cols = _split_leading_reference_cols(l_cols)
    _, r_data_cols = _split_leading_reference_cols(r_cols)
    if not l_data_cols or not r_data_cols:
        return False

    l_nums = [
        n
        for _, c in l_data_cols
        if (n := _parse_int_token(c.get("printed_col_num"))) is not None
    ]
    r_nums = [
        n
        for _, c in r_data_cols
        if (n := _parse_int_token(c.get("printed_col_num"))) is not None
    ]
    if not l_nums or not r_nums:
        return False

    l_last = l_nums[-1]
    r_first = r_nums[0]
    r_last = r_nums[-1]
    if r_first not in (l_last + 1, l_last + 2) or r_last < r_first:
        return False
    if any(n >= r_first for n in l_nums):
        return False

    l_data = [r for r in (left.get("rows") or []) if r.get("row_type") != "section_header"]
    r_data = [r for r in (right.get("rows") or []) if r.get("row_type") != "section_header"]
    if not l_data or not r_data:
        return False

    aligned_preview: list[dict[str, Any] | None] | None = None
    if len(l_data) == len(r_data):
        aligned_preview = list(r_data)
    elif len(l_data) > len(r_data):
        max_l_cells = max((len(r.get("cells") or []) for r in l_data), default=0)
        tail_start = max(2, max_l_cells - 3) if max_l_cells >= 3 else max(0, max_l_cells - 1)
        if max_l_cells >= 2:
            gutter_active = [
                i
                for i, r in enumerate(l_data)
                if any(str(c).strip() for c in (r.get("cells") or [])[tail_start:])
            ]
            if len(gutter_active) == len(r_data):
                aligned_preview = [None] * len(l_data)
                for r_pos, l_pos in enumerate(gutter_active):
                    aligned_preview[l_pos] = r_data[r_pos]
        if aligned_preview is None:
            omitted_nil = _find_omitted_nil_sector_indices(l_data, r_data)
            if omitted_nil is not None:
                omitted_set = set(omitted_nil)
                aligned_preview = []
                r_cur = 0
                for li in range(len(l_data)):
                    if li in omitted_set:
                        aligned_preview.append(None)
                    else:
                        aligned_preview.append(r_data[r_cur])
                        r_cur += 1
    if aligned_preview is None:
        return False

    outer_containers = _outer_section_containers(left) | _outer_section_containers(right)
    named_pairs: list[tuple[str, str]] = []
    for lr, rr in zip(l_data, aligned_preview):
        if rr is None:
            continue
        ln = _clean_entity_name_for_chain(lr)
        rn = _clean_entity_name_for_chain(rr)
        if not (ln and rn):
            continue
        # Skip asymmetric outer-State vs child-district comparisons when a bare 'R'/'U' row fell back
        # to an outer State container `group_path[0]` while the paired spread carried the child district.
        if ln != rn and (
            (ln in outer_containers and not _direct_label_entity_for_chain(lr))
            or (rn in outer_containers and not _direct_label_entity_for_chain(rr))
        ):
            continue
        named_pairs.append((ln, rn))
    if len(named_pairs) >= 2:
        matches = sum(
            1
            for a, b in named_pairs
            if a == b or a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.72
        )
        if matches / len(named_pairs) < 0.50:
            return False

    return True


def _merge_titles_dedup(left_title: str, right_title: str) -> str:
    lt = " ".join(str(left_title or "").split()).strip()
    rt = " ".join(str(right_title or "").split()).strip()
    if not rt:
        return lt
    if not lt:
        return rt
    if _strip_contd(lt) == _strip_contd(rt):
        return lt
    if rt.lower() in lt.lower():
        return lt
    if lt.lower() in rt.lower():
        return rt
    return f"{lt} {rt}".strip()


def _merge_horizontal_spread_pair(
    left: dict[str, Any],
    right: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    """Horizontally chain `right` onto `left`, deduplicating or hoisting repeated reference columns."""
    left = _ensure_table_slot_provenance(left)
    right = _ensure_table_slot_provenance(right)
    l_cols = [dict(c) for c in (left.get("columns") or [])]
    r_cols = [dict(c) for c in (right.get("columns") or [])]
    slot_offset = max((int(c.get("spread_slot", 0) or 0) for c in l_cols), default=0) + 1
    r_slot_keys = sorted({int(c.get("spread_slot", 0) or 0) for c in r_cols}) or [0]
    r_lead_refs, r_data_cols = _split_leading_reference_cols(r_cols)

    existing_ref_by_kind: dict[str, int] = {}
    for li, lc in enumerate(l_cols):
        is_ref, kind = _is_reference_col(lc)
        if is_ref and kind not in existing_ref_by_kind:
            existing_ref_by_kind[kind] = li

    hoisted_refs: list[tuple[int, dict[str, Any], str]] = []
    dedup_refs: list[tuple[int, int, str]] = []  # (r_col_idx, l_col_idx, kind)
    label_harvest_r_idxs: list[int] = []
    for r_ci, r_col, kind in r_lead_refs:
        if kind in ("tru", "year"):
            if kind in existing_ref_by_kind:
                dedup_refs.append((r_ci, existing_ref_by_kind[kind], kind))
            else:
                hoisted_refs.append((r_ci, r_col, kind))
        elif kind == "label":
            label_harvest_r_idxs.append(r_ci)

    n_hoist = len(hoisted_refs)
    merged_cols: list[dict[str, Any]] = []
    for _, h_col, _ in hoisted_refs:
        hc = dict(h_col)
        hc["col_index"] = len(merged_cols)
        hc["spread_slot"] = int(hc.get("spread_slot", 0) or 0) + slot_offset
        merged_cols.append(hc)
    for lc in l_cols:
        lcc = dict(lc)
        lcc["col_index"] = len(merged_cols)
        merged_cols.append(lcc)
    l_col_end = len(merged_cols)
    r_kept_orig_indices = [orig_i for orig_i, _ in r_data_cols]
    r_new_pos_by_orig = {
        orig_i: l_col_end + pos for pos, orig_i in enumerate(r_kept_orig_indices)
    }
    for _, rc in r_data_cols:
        rcc = dict(rc)
        rcc["col_index"] = len(merged_cols)
        rcc["spread_slot"] = int(rcc.get("spread_slot", 0) or 0) + slot_offset
        merged_cols.append(rcc)

    l_rows = left.get("rows") or []
    r_rows = right.get("rows") or []
    l_data = [r for r in l_rows if r.get("row_type") != "section_header"]
    r_data = [r for r in r_rows if r.get("row_type") != "section_header"]
    aligned_r = _align_verso_recto_data(l_data, r_data, warnings)

    l_scans = list(left.get("source_scan_pages") or [])
    r_scans = list(right.get("source_scan_pages") or [])
    l_pp = str(left.get("printed_page_number") or "").strip()
    r_pp = str(right.get("printed_page_number") or "").strip()
    merged_pp = ", ".join(p for p in (l_pp, r_pp) if p)

    merged_rows: list[dict[str, Any]] = []
    data_pos = 0
    for lr in l_rows:
        if lr.get("row_type") == "section_header":
            sec_copy = dict(lr)
            sec_copy["row_index"] = len(merged_rows)
            sec_copy["group_path"] = list(lr.get("group_path") or [])
            sec_copy["cells"] = list(lr.get("cells") or [])
            merged_rows.append(sec_copy)
            continue

        rr = aligned_r[data_pos] if data_pos < len(aligned_r) else None
        data_pos += 1
        l_cells = list(lr.get("cells") or [])
        rr_cells = list((rr or {}).get("cells") or [])

        hoist_cells: list[str] = []
        for r_ci, _, _ in hoisted_refs:
            hoist_cells.append(str(rr_cells[r_ci]) if rr is not None and r_ci < len(rr_cells) else "")

        if rr is not None:
            for r_ci, l_ci, _ in dedup_refs:
                if (
                    l_ci < len(l_cells)
                    and not str(l_cells[l_ci] or "").strip()
                    and r_ci < len(rr_cells)
                    and str(rr_cells[r_ci] or "").strip()
                ):
                    l_cells[l_ci] = str(rr_cells[r_ci])

        r_data_cells = [
            (str(rr_cells[orig_i]) if (rr is not None and orig_i < len(rr_cells)) else "")
            for orig_i in r_kept_orig_indices
        ]

        row_lbl = str(lr.get("row_label") or "")
        if not row_lbl.strip() and rr is not None:
            for r_ci in label_harvest_r_idxs:
                if r_ci < len(rr_cells) and str(rr_cells[r_ci] or "").strip():
                    row_lbl = str(rr_cells[r_ci]).strip()
                    break
            if not row_lbl.strip() and str(rr.get("row_label") or "").strip():
                row_lbl = str(rr.get("row_label")).strip()

        row_gp = list(lr.get("group_path") or [])
        if not row_gp and rr is not None and rr.get("group_path"):
            row_gp = list(rr.get("group_path") or [])

        l_healed = [int(c) + n_hoist for c in (lr.get("healed_cols") or [])]
        r_healed = [
            r_new_pos_by_orig[int(c)]
            for c in ((rr or {}).get("healed_cols") or [])
            if int(c) in r_new_pos_by_orig
        ]
        for r_ci_pos, (orig_r_ci, _, _) in enumerate(hoisted_refs):
            if orig_r_ci in [int(c) for c in ((rr or {}).get("healed_cols") or [])]:
                r_healed.append(r_ci_pos)
        merged_healed = sorted(set(l_healed + r_healed))

        merged_ss: dict[str, dict[str, int | None]] = {
            str(k): dict(v) for k, v in (lr.get("spread_sources") or {}).items()
        }
        rr_is_real = rr is not None and not rr.get("_synthetic_omitted_nil")
        if rr_is_real and rr is not None:
            rr_ss = rr.get("spread_sources") or {}
            for r_sk in r_slot_keys:
                src_entry = rr_ss.get(str(r_sk)) or rr_ss.get(r_sk)
                if isinstance(src_entry, dict):
                    merged_ss[str(r_sk + slot_offset)] = dict(src_entry)
                else:
                    merged_ss[str(r_sk + slot_offset)] = {
                        "verso_scan_page": r_scans[0] if r_scans else None,
                        "verso_row_index": rr.get("source_row_index", rr.get("row_index")),
                        "recto_scan_page": r_scans[1] if len(r_scans) >= 2 else None,
                        "recto_row_index": rr.get("recto_source_row_index"),
                    }
        else:
            for r_sk in r_slot_keys:
                merged_ss[str(r_sk + slot_offset)] = {
                    "verso_scan_page": None,
                    "verso_row_index": None,
                    "recto_scan_page": None,
                    "recto_row_index": None,
                }

        row_out = dict(lr)
        row_out["row_index"] = len(merged_rows)
        row_out["group_path"] = row_gp
        row_out["row_label"] = row_lbl
        row_out["cells"] = hoist_cells + l_cells + r_data_cells
        row_out["spread_sources"] = merged_ss
        if merged_healed:
            row_out["healed_cols"] = merged_healed
        elif "healed_cols" in row_out:
            del row_out["healed_cols"]
        row_scans = list(
            dict.fromkeys(
                list(lr.get("source_scan_pages") or l_scans)
                + (list((rr or {}).get("source_scan_pages") or r_scans) if rr is not None else [])
            )
        )
        if row_scans:
            row_out["source_scan_pages"] = row_scans
            row_out.setdefault("source_scan_page", row_scans[0])
        if merged_pp:
            row_out["printed_page"] = merged_pp
        merged_rows.append(row_out)

    return {
        "page_class": "statistical_table_spread_stitched",
        "printed_page_number": merged_pp,
        "table_title": _merge_titles_dedup(
            left.get("table_title", ""),
            right.get("table_title", ""),
        ),
        "is_facing_spread_half": "none",
        "columns": merged_cols,
        "rows": merged_rows,
        "footnotes": list(
            dict.fromkeys(list(left.get("footnotes") or []) + list(right.get("footnotes") or []))
        ),
        "source_scan_pages": list(dict.fromkeys(l_scans + r_scans)),
        "needs_guided_retry": bool(
            left.get("needs_guided_retry") or right.get("needs_guided_retry")
        ),
        **(
            {"_after_prose_section_break": True}
            if left.get("_after_prose_section_break")
            else {}
        ),
    }


def stitch_horizontal_spread_chain(
    tables: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Chain consecutive multi-spread tables horizontally when `printed_col_num` advances monotonically."""
    if not tables:
        return [], []

    cleaned = [
        _strip_trailing_reference_cols_from_table(_ensure_table_slot_provenance(t))
        for t in tables
    ]
    warnings: list[str] = []
    chained: list[dict[str, Any]] = []
    cur = cleaned[0]
    for nxt in cleaned[1:]:
        if _can_chain_spreads_horizontally(cur, nxt):
            cur = _merge_horizontal_spread_pair(cur, nxt, warnings)
        else:
            chained.append(cur)
            cur = nxt
    chained.append(cur)
    return chained, warnings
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


def _split_optional_leading_tru(
    table: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    cols = list(table.get("columns") or [])
    if len(cols) >= 2 and _is_reference_col(cols[0]) == (True, "tru"):
        return cols[0], cols[1:]
    return None, cols


def can_continue_vertically(prev_table: dict[str, Any], next_table: dict[str, Any]) -> bool:
    """Return True if next_table is a vertical multi-page continuation of prev_table."""
    p_cols = prev_table.get("columns") or []
    n_cols = next_table.get("columns") or []
    if not p_cols or not n_cols:
        return False
    if len(p_cols) != len(n_cols):
        p_tru, p_rem = _split_optional_leading_tru(prev_table)
        n_tru, n_rem = _split_optional_leading_tru(next_table)
        if bool(p_tru) != bool(n_tru) and len(p_rem) == len(n_rem) and p_rem:
            p_view = dict(prev_table, columns=p_rem)
            n_view = dict(next_table, columns=n_rem)
            return can_continue_vertically(p_view, n_view)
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

    p_base = _strip_contd(prev_title)
    n_base = _strip_contd(next_title)
    # Guard against merging distinct regional/topical scopes ("... FOR CALCUTTA ..." vs "... FOR MADRAS ...")
    m_for_p = re.search(r"\bfor\s+([a-z][a-z0-9\s,&\-]{3,})$", p_base)
    m_for_n = re.search(r"\bfor\s+([a-z][a-z0-9\s,&\-]{3,})$", n_base)
    if m_for_p and m_for_n and m_for_p.group(1).strip() != m_for_n.group(1).strip():
        return False

    # Do not stitch across an explicit intervening prose/appendix divider flag stamped during assembly
    if next_table.get("_after_prose_section_break") and not any(
        k in next_title.lower() for k in ("contd", "continued", "cont.")
    ):
        return False

    p_sig = _col_signature(prev_table)
    n_sig = _col_signature(next_table)
    if any(p_sig) and p_sig == n_sig:
        return True

    next_low = next_title.lower()
    has_contd = any(k in next_low for k in ("contd", "continued", "cont."))

    titles_similar = bool(
        p_base and n_base and SequenceMatcher(None, p_base, n_base).ratio() >= 0.75
    )

    # Headerless multi-page continuation (common in 1961-1981 PCAs and DCHBs)
    if (
        any(p_sig)
        and not _is_headerless_continuation_cols(p_cols)
        and _is_headerless_continuation_cols(n_cols)
        and (
            not next_title.strip()
            or ((has_contd or titles_similar) and not n_ids)
            or (titles_similar and p_ids == n_ids)
        )
    ):
        return True

    # Check printed_col_num sequence equality (allowing <= 2 omitted blank pnums when >= 90% match)
    p_pcols = _printed_col_range(prev_table)
    n_pcols = _printed_col_range(next_table)
    nonempty_pcols = sum(1 for x in p_pcols if x)
    pcols_conflict = any(a and b and a != b for a, b in zip(p_pcols, n_pcols))
    pcols_agree_cnt = sum(1 for a, b in zip(p_pcols, n_pcols) if a and a == b)
    pcols_match = (
        nonempty_pcols >= max(1, len(p_cols) // 2)
        and not pcols_conflict
        and (
            p_pcols == n_pcols
            or (len(p_cols) >= 10 and pcols_agree_cnt >= max(len(p_cols) - 2, int(len(p_cols) * 0.90)))
        )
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
    norm_tbl = _ensure_table_slot_provenance(table)
    t_scans = list(norm_tbl.get("source_scan_pages") or [])
    t_ppage = str(norm_tbl.get("printed_page_number") or "").strip()
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(norm_tbl.get("rows") or []):
        rc = dict(r)
        rc["group_path"] = list(rc.get("group_path") or [])
        rc["cells"] = list(rc.get("cells") or [])
        if rc.get("healed_cols"):
            rc["healed_cols"] = [int(c) for c in rc["healed_cols"]]
        if rc.get("synthesized_col_indices"):
            rc["synthesized_col_indices"] = [int(c) for c in rc["synthesized_col_indices"]]
        if isinstance(rc.get("spread_sources"), dict):
            rc["spread_sources"] = {
                str(k): dict(v) for k, v in rc["spread_sources"].items()
            }
        rc.setdefault("source_row_index", r.get("row_index", idx))
        if "source_scan_pages" not in rc and t_scans:
            rc["source_scan_pages"] = list(t_scans)
        if "source_scan_page" not in rc and t_scans:
            rc["source_scan_page"] = t_scans[0]
        if "printed_page" not in rc and t_ppage:
            rc["printed_page"] = t_ppage
        out.append(rc)
    return out


def _infer_row_tru_token(label: str, use_long_tokens: bool) -> str:
    s = normalize_row_label(label)
    if s in ("total", "t") or s.endswith(" total") or re.search(r"[\s.)\]—–\-]t$", s):
        return "Total" if use_long_tokens else "T"
    if s in ("rural", "r") or s.endswith(" rural") or re.search(r"[\s.)\]—–\-]r$", s):
        return "Rural" if use_long_tokens else "R"
    if s in ("urban", "u") or s.endswith(" urban") or re.search(r"[\s.)\]—–\-]u$", s):
        return "Urban" if use_long_tokens else "U"
    return ""


def _prepend_synthesized_tru_col(
    cols: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    tru_col_template: dict[str, Any],
    ref_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    use_long = any(
        str((r.get("cells") or [""])[0]).strip().lower() in ("total", "rural", "urban")
        for r in ref_rows
        if r.get("row_type") != "section_header" and (r.get("cells") or [])
    )
    new_cols = [dict(tru_col_template, col_index=0)]
    for idx, c in enumerate(cols, start=1):
        new_cols.append(dict(c, col_index=idx))
    for r in rows:
        if r.get("row_type") == "section_header":
            continue
        tok = _infer_row_tru_token(str(r.get("row_label") or ""), use_long)
        r["cells"] = [tok, *list(r.get("cells") or [])]
        if r.get("healed_cols"):
            r["healed_cols"] = [int(c) + 1 for c in r["healed_cols"]]
        prev_syn = [int(c) + 1 for c in (r.get("synthesized_col_indices") or [])]
        r["synthesized_col_indices"] = [0, *prev_syn]
    return new_cols, rows


def _carry_group_path_across_continuation(
    prev_rows: list[dict[str, Any]],
    next_rows: list[dict[str, Any]],
) -> None:
    """Carry active Urban Agglomeration and open State/Section `group_path` across page breaks."""
    prev_non_sec = [r for r in prev_rows if r.get("row_type") != "section_header"]
    if not prev_non_sec:
        return
    last_r = prev_non_sec[-1]
    if last_r.get("row_type") != "data":
        return

    last_gp = [str(g).strip() for g in (last_r.get("group_path") or []) if str(g).strip()]
    last_lbl = str(last_r.get("row_label") or "").strip()

    # 1. Active Urban Agglomeration carryover onto leading (a)..(z)/(i)..(x) component rows
    ua_gp: list[str] = []
    for idx, seg in enumerate(last_gp):
        if _UA_HEADER_RE.search(seg):
            ua_gp = last_gp[: idx + 1]
    if not ua_gp and _UA_HEADER_RE.search(last_lbl) and not _UA_COMP_PREFIX_RE.match(last_lbl):
        clean_ua = _SECTOR_SUFFIX_RE.sub("", _LABEL_TRAIL_RE.sub("", last_lbl)).strip()
        clean_ua = _LABEL_TRAIL_RE.sub("", clean_ua).strip()
        if clean_ua:
            ua_gp = [*last_gp, clean_ua]

    if ua_gp:
        for rc in next_rows:
            if rc.get("row_type") != "data":
                break
            r_lbl = _LABEL_TRAIL_RE.sub("", str(rc.get("row_label") or "")).lstrip(". ")
            if not _UA_COMP_PREFIX_RE.match(r_lbl):
                break
            if not rc.get("group_path"):
                rc["group_path"] = list(ua_gp)

    # 2. Active outer State/Section carryover onto numbered child districts when outer prefix was omitted
    outer_gp: list[str] = []
    for seg in last_gp:
        seg_clean = normalize_row_label(seg)
        if (
            not seg_clean
            or seg_clean.startswith("india")
            or _LEADING_NUM_RE.match(seg_clean)
            or _UA_HEADER_RE.search(seg)
            or _UA_COMP_PREFIX_RE.match(seg)
        ):
            break
        outer_gp.append(seg)

    if outer_gp:
        outer_norms = {normalize_row_label(g) for g in outer_gp}
        for rc in next_rows:
            rtype = rc.get("row_type")
            if rtype in ("section_header", "grand_total"):
                break
            cur_gp = [str(g).strip() for g in (rc.get("group_path") or []) if str(g).strip()]
            if not cur_gp:
                continue
            first_norm = normalize_row_label(cur_gp[0])
            if first_norm in outer_norms:
                continue
            if _LEADING_NUM_RE.match(first_norm):
                rc["group_path"] = [*outer_gp, *cur_gp]
            elif not _UA_HEADER_RE.search(cur_gp[0]):
                break


def stitch_vertical_continuations(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge consecutive tables that continue the same schema across multiple pages."""
    if not tables:
        return []

    stitched_list: list[dict[str, Any]] = []
    cur = _ensure_table_slot_provenance(tables[0])
    cur["columns"] = [dict(c) for c in (cur.get("columns") or [])]
    cur["rows"] = _stamp_row_provenance(cur)
    cur["footnotes"] = list(cur.get("footnotes") or [])
    cur["source_scan_pages"] = list(cur.get("source_scan_pages") or [])

    for raw_nxt in tables[1:]:
        nxt = _ensure_table_slot_provenance(raw_nxt)
        nxt_rows = _stamp_row_provenance(nxt)
        if can_continue_vertically(cur, nxt):
            c_cols = cur.get("columns") or []
            n_cols = [dict(c) for c in (nxt.get("columns") or [])]
            if len(c_cols) != len(n_cols):
                c_tru, _ = _split_optional_leading_tru(cur)
                n_tru, _ = _split_optional_leading_tru(nxt)
                if c_tru is not None and n_tru is None:
                    _, nxt_rows = _prepend_synthesized_tru_col(
                        n_cols, nxt_rows, c_tru, cur["rows"]
                    )
                elif n_tru is not None and c_tru is None:
                    cur["columns"], cur["rows"] = _prepend_synthesized_tru_col(
                        c_cols, cur["rows"], n_tru, nxt_rows
                    )
            _carry_group_path_across_continuation(cur["rows"], nxt_rows)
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
            cur["columns"] = [dict(c) for c in (cur.get("columns") or [])]
            cur["rows"] = nxt_rows
            cur["footnotes"] = list(cur.get("footnotes") or [])
            cur["source_scan_pages"] = list(cur.get("source_scan_pages") or [])

    for idx, r in enumerate(cur["rows"]):
        r["row_index"] = idx
    stitched_list.append(cur)
    return stitched_list
