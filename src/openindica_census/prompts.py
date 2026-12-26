"""Versioned prompt loading, SHA-256 provenance, and strict extraction validation/coercion."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = REPO_ROOT / "prompts"
DEFAULT_SCHEMA_PATH = REPO_ROOT / "schemas" / "census_table_v1.json"

VALID_PAGE_CLASSES: tuple[str, ...] = (
    "statistical_table_single",
    "statistical_table_spread_verso",
    "statistical_table_spread_recto",
    "prose_with_inset_table",
    "prose_only",
    "blank_or_library_slip",
    "front_matter_toc_or_map",
)
VALID_SPREAD_HALVES: tuple[str, ...] = ("none", "verso_left", "recto_right")
VALID_ROW_TYPES: tuple[str, ...] = (
    "data",
    "subtotal",
    "total",
    "grand_total",
    "section_header",
)

_UNSEXED_PREFIX_RE = re.compile(r"^\s*\[unsexed(?:\s*:\s*|\s+)(.+?)\s*\]\s*$", re.IGNORECASE)
_UNSEXED_BEFORE_VAL_RE = re.compile(r"^\s*\[unsexed\]\s*(.+?)\s*$", re.IGNORECASE)
_UNSEXED_SUFFIX_RE = re.compile(r"^\s*(.+?)\s*\[unsexed\]\s*$", re.IGNORECASE)
_SPANNED_TAG_RE = re.compile(r"^\s*\[(?:straddled|spanned(?:\s*:[^\]]*)?)\]\s*$", re.IGNORECASE)
_HFILL_RE = re.compile(r"\\hfill\b")


def sha256_text(text: str) -> str:
    """Return the hex SHA-256 digest of a UTF-8 string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_prompt_id(name: str) -> str:
    return name.removesuffix(".txt")


def load_prompt(name: str, **format_kwargs: Any) -> str:
    """Load a versioned prompt template from prompts/<name>.txt and optionally substitute keys."""
    prompt_id = _canonical_prompt_id(name)
    path = PROMPTS_DIR / f"{prompt_id}.txt"
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template not found: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if format_kwargs:
        # Substitute {key} tokens without disturbing literal JSON braces in examples.
        for key, value in format_kwargs.items():
            text = text.replace(f"{{{key}}}", str(value))
    return text


def render_prompt(name: str, **format_kwargs: Any) -> str:
    """Render a prompt template and verify required placeholders were supplied."""
    rendered = load_prompt(name, **format_kwargs)
    for required_placeholder in ("{expected_rows}", "{verso_skeleton}"):
        if required_placeholder in rendered:
            raise ValueError(f"Missing placeholder {required_placeholder} when rendering {name}")
    return rendered


def prompt_sha256(name: str) -> str:
    """Return SHA-256 hex digest of the exact prompt template text."""
    return sha256_text(load_prompt(name))


@lru_cache(maxsize=4)
def load_schema(schema_path: Path | None = None) -> dict[str, Any]:
    """Load a JSON schema from disk (defaults to schemas/census_table_v1.json)."""
    path = schema_path or DEFAULT_SCHEMA_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def schema_sha256(schema_path: Path | None = None) -> str:
    """Return SHA-256 hex digest of the canonical schema file."""
    path = schema_path or DEFAULT_SCHEMA_PATH
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=1)
def get_git_commit() -> str | None:
    """Return the current git commit SHA if inside a git worktree, cached once per process."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if proc.returncode == 0:
            sha = proc.stdout.strip()
            return sha or None
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def prompt_provenance(
    name: str,
    schema_path: Path | None = None,
    rendered_text: str | None = None,
) -> dict[str, Any]:
    """Return Layer 3 reproducibility metadata for a prompt + schema + git revision."""
    prompt_id = _canonical_prompt_id(name)
    p_hash = (
        sha256_text(rendered_text) if rendered_text is not None else prompt_sha256(prompt_id)
    )
    return {
        "prompt_id": prompt_id,
        "prompt_sha256": p_hash,
        "schema_sha256": schema_sha256(schema_path),
        "git_commit": get_git_commit(),
    }


def _strip_hfill(value: str, field: str, log: list[dict[str, Any]]) -> str:
    cleaned, count = _HFILL_RE.subn("", value)
    if count:
        log.append({"rule": "strip_latex_hfill", "field": field, "occurrences": count})
        return cleaned.strip()
    return value


def _coerce_int(val: Any, fallback: int, field: str, log: list[dict[str, Any]]) -> int:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, float) and val.is_integer():
        coerced = int(val)
        log.append({"rule": "coerce_int", "field": field, "from": val, "to": coerced})
        return coerced
    if isinstance(val, str):
        stripped = val.strip()
        try:
            coerced = int(stripped)
            log.append({"rule": "coerce_int", "field": field, "from": val, "to": coerced})
            return coerced
        except ValueError:
            pass
    log.append({"rule": "coerce_int_fallback", "field": field, "from": val, "to": fallback})
    return fallback


def _coerce_str(
    val: Any,
    field: str,
    log: list[dict[str, Any]],
    *,
    missing: bool = False,
) -> str:
    if missing:
        log.append({"rule": "fill_missing_field", "field": field, "to": ""})
        return ""
    if val is None:
        log.append({"rule": "coerce_null_to_str", "field": field, "from": None, "to": ""})
        return ""
    if isinstance(val, str):
        return _strip_hfill(val, field, log)
    coerced = _strip_hfill(str(val), field, log)
    log.append({"rule": "coerce_to_str", "field": field, "from": val, "to": coerced})
    return coerced


def _coerce_str_list(val: Any, field: str, log: list[dict[str, Any]]) -> list[str]:
    if val is None:
        log.append({"rule": "coerce_list_field", "field": field, "from": None, "to": []})
        return []
    if isinstance(val, str):
        cleaned = _strip_hfill(val, field, log)
        out = [cleaned] if cleaned else []
        log.append({"rule": "coerce_str_to_list", "field": field, "from": val, "to": out})
        return out
    if not isinstance(val, list):
        cleaned = _strip_hfill(str(val), field, log)
        out = [cleaned] if cleaned else []
        log.append(
            {"rule": "coerce_to_list", "field": field, "from": type(val).__name__, "to": out}
        )
        return out
    out_list: list[str] = []
    for idx, item in enumerate(val):
        if item is None:
            log.append(
                {
                    "rule": "coerce_list_item_str",
                    "field": f"{field}[{idx}]",
                    "from": None,
                    "to": "",
                }
            )
            out_list.append("")
        elif isinstance(item, str):
            out_list.append(_strip_hfill(item, f"{field}[{idx}]", log))
        else:
            coerced = _strip_hfill(str(item), f"{field}[{idx}]", log)
            log.append(
                {
                    "rule": "coerce_list_item_str",
                    "field": f"{field}[{idx}]",
                    "from": item,
                    "to": coerced,
                }
            )
            out_list.append(coerced)
    return out_list


def _normalize_cell_straddle(cell: str, field: str, log: list[dict[str, Any]]) -> str:
    for pattern in (_UNSEXED_PREFIX_RE, _UNSEXED_BEFORE_VAL_RE, _UNSEXED_SUFFIX_RE):
        match = pattern.match(cell)
        if match:
            norm = f"{match.group(1).strip()} [unsexed]"
            if norm != cell:
                log.append(
                    {
                        "rule": "normalize_straddled_unsexed",
                        "field": field,
                        "from": cell,
                        "to": norm,
                    }
                )
            return norm
    if _SPANNED_TAG_RE.match(cell) and cell != "[spanned]":
        log.append(
            {"rule": "normalize_spanned_tag", "field": field, "from": cell, "to": "[spanned]"}
        )
        return "[spanned]"
    return cell


def _coerce_spread_half(
    raw_val: Any,
    raw_page_class: Any,
    log: list[dict[str, Any]],
    valid_spread_halves: tuple[str, ...],
) -> str:
    if isinstance(raw_val, str):
        low = raw_val.strip().lower()
        alias_map = {
            "none": "none",
            "": "none",
            "false": "none",
            "single": "none",
            "verso_left": "verso_left",
            "verso": "verso_left",
            "left": "verso_left",
            "recto_right": "recto_right",
            "recto": "recto_right",
            "right": "recto_right",
        }
        mapped = alias_map.get(low)
        if mapped in valid_spread_halves:
            if mapped != raw_val:
                log.append({"rule": "coerce_is_facing_spread_half", "from": raw_val, "to": mapped})
            return mapped

    inferred = "none"
    pc_low = str(raw_page_class or "").strip().lower()
    if "verso" in pc_low:
        inferred = "verso_left"
    elif "recto" in pc_low:
        inferred = "recto_right"
    log.append({"rule": "coerce_is_facing_spread_half", "from": raw_val, "to": inferred})
    return inferred


def _coerce_page_class(
    raw_val: Any,
    spread_half: str,
    prose_text: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    footnotes: list[str],
    log: list[dict[str, Any]],
    valid_page_classes: tuple[str, ...],
) -> str:
    if isinstance(raw_val, str) and raw_val in valid_page_classes:
        return raw_val

    low = str(raw_val or "").strip().lower()
    has_table = bool(columns or rows)
    has_prose = bool(prose_text.strip())

    if low in ("statistical_table_verso", "spread_verso", "verso", "verso_left"):
        coerced = "statistical_table_spread_verso"
    elif low in ("statistical_table_recto", "spread_recto", "recto", "recto_right"):
        coerced = "statistical_table_spread_recto"
    elif low in ("table", "statistical_table", "census_table", "statistical"):
        if spread_half == "verso_left":
            coerced = "statistical_table_spread_verso"
        elif spread_half == "recto_right":
            coerced = "statistical_table_spread_recto"
        elif has_prose and has_table:
            coerced = "prose_with_inset_table"
        else:
            coerced = "statistical_table_single"
    elif low in ("inset_table", "prose_table", "prose_and_table"):
        coerced = "prose_with_inset_table"
    elif low in ("prose", "text", "narrative"):
        coerced = "prose_only"
    elif low in ("blank", "library_slip", "barcode_slip", "blank_page"):
        coerced = "blank_or_library_slip"
    elif low in ("front_matter", "toc", "map", "title_page", "section_divider"):
        coerced = "front_matter_toc_or_map"
    elif spread_half == "verso_left":
        coerced = "statistical_table_spread_verso"
    elif spread_half == "recto_right":
        coerced = "statistical_table_spread_recto"
    elif has_table:
        coerced = "prose_with_inset_table" if has_prose else "statistical_table_single"
    elif has_prose or footnotes:
        coerced = "prose_only"
    else:
        coerced = "blank_or_library_slip"

    if coerced not in valid_page_classes:
        coerced = valid_page_classes[0]
    log.append({"rule": "coerce_page_class", "from": raw_val, "to": coerced})
    return coerced


def _coerce_row_type(
    raw_val: Any,
    row_label: str,
    log: list[dict[str, Any]],
    valid_row_types: tuple[str, ...],
    field: str,
) -> str:
    if isinstance(raw_val, str) and raw_val in valid_row_types:
        return raw_val
    low = str(raw_val or "").strip().lower().replace("-", "_").replace(" ", "_")
    alias_map = {
        "data": "data",
        "subtotal": "subtotal",
        "sub_total": "subtotal",
        "total": "total",
        "grand_total": "grand_total",
        "grandtotal": "grand_total",
        "section_header": "section_header",
        "section": "section_header",
        "header": "section_header",
        "divider": "section_header",
    }
    if low in alias_map and alias_map[low] in valid_row_types:
        coerced = alias_map[low]
    else:
        lbl_low = row_label.lower()
        if "grand total" in lbl_low:
            coerced = "grand_total"
        elif "total" in lbl_low:
            coerced = "total"
        else:
            coerced = "data"
    log.append({"rule": "coerce_row_type", "field": field, "from": raw_val, "to": coerced})
    return coerced


def _realign_shifted_area_ab_blocks(
    rows: list[dict[str, Any]],
    log: list[dict[str, Any]],
) -> None:
    """Realign 4-row `(a)`/`(b)` area blocks where VLM shifted `T/R/U` tags or population onto `(a)`.

    In 1961 Union PCAs, `Area` prints 4 lines (`(a)` Surveyor General, `(b)` State Survey `T`, `R`, `U`)
    while `Houses` and `Population` print 3 lines (`T`, `R`, `U`). Handles:
    1. Right-hand `tail_cols` shifted up onto `(a)` leaving `r3[tail_cols]` blank.
    2. `T/R/U` sector column/labels shifted up onto `(a)` while counts sit on `r1..r3` (either blank on `r0`
       or with Total counts duplicated identically onto `r0` and `r1`).
    """
    non_sec_indices = [i for i, r in enumerate(rows) if r.get("row_type") != "section_header"]
    pos = 0
    while pos + 3 < len(non_sec_indices):
        i0, i1, i2, i3 = (
            non_sec_indices[pos],
            non_sec_indices[pos + 1],
            non_sec_indices[pos + 2],
            non_sec_indices[pos + 3],
        )
        r0, r1, r2, r3 = rows[i0], rows[i1], rows[i2], rows[i3]
        c0, c1, c2, c3 = r0["cells"], r1["cells"], r2["cells"], r3["cells"]
        w = len(c0)
        if w < 4 or not (len(c1) == len(c2) == len(c3) == w):
            pos += 1
            continue

        area_ci = -1
        for cand_ci in range(min(3, w - 2)):
            if re.match(r"^\(a\)\s*\d", c0[cand_ci].strip(), re.IGNORECASE) and re.match(
                r"^\(b\)\s*\d", c1[cand_ci].strip(), re.IGNORECASE
            ):
                area_ci = cand_ci
                break
        if area_ci < 0:
            pos += 1
            continue

        # Ensure r2 and r3 do not start another `(a)` block
        if re.match(r"^\(a\)\s*\d", c2[area_ci].strip(), re.IGNORECASE) or re.match(
            r"^\(a\)\s*\d", c3[area_ci].strip(), re.IGNORECASE
        ):
            pos += 1
            continue

        # Case 1: contiguous blank mid_cols followed by shifted non-blank tail_cols on r0 with blank r3[tail]
        split_ci = -1
        for ci in range(area_ci + 1, w):
            if c0[ci].strip() != "":
                split_ci = ci
                break

        if split_ci > area_ci + 1:
            mid_cols = list(range(area_ci + 1, split_ci))
            tail_cols = list(range(split_ci, w))
            if (
                all(c0[c].strip() == "" for c in mid_cols)
                and all(c0[c].strip() != "" for c in tail_cols)
                and all(c1[c].strip() != "" for c in mid_cols + tail_cols)
                and all(c2[c].strip() != "" for c in mid_cols + tail_cols)
                and all(c3[c].strip() != "" for c in mid_cols)
                and all(c3[c].strip() == "" for c in tail_cols)
            ):
                for c in tail_cols:
                    c3[c] = c2[c]
                    c2[c] = c1[c]
                    c1[c] = c0[c]
                    c0[c] = ""

                if area_ci == 1 and [
                    c0[0].strip().upper(),
                    c1[0].strip().upper(),
                    c2[0].strip().upper(),
                    c3[0].strip().upper(),
                ] == ["T", "R", "U", "U"]:
                    c0[0], c1[0], c2[0], c3[0] = "", "T", "R", "U"

                if r0["row_type"] in ("subtotal", "total", "grand_total") and r1["row_type"] == "data":
                    r1["row_type"] = r0["row_type"]
                    r0["row_type"] = "data"

                if re.search(r"[\s.)\]—–\-]T$", r0["row_label"]) and re.search(
                    r"[\s.)\]—–\-]U$", r3["row_label"]
                ):
                    r0["row_label"] = re.sub(r"T$", "(a)", r0["row_label"])
                    r1["row_label"] = re.sub(r"R$", "T", r1["row_label"])
                    r2["row_label"] = re.sub(r"U$", "R", r2["row_label"])

                log.append(
                    {
                        "rule": "realign_staggered_area_ab_block",
                        "row_indices": [
                            r0["row_index"],
                            r1["row_index"],
                            r2["row_index"],
                            r3["row_index"],
                        ],
                        "area_col": area_ci,
                        "shifted_tail_cols": tail_cols,
                    }
                )
                pos += 4
                continue

        # Case 2: r1..r3 already hold T, R, U counts while r0 has blank or r1-duplicated counts
        # and shifted T/R/U sector tags (e.g. ['T','R','U',''] or ['T','R','U','U'] or ['T','R','R','U']).
        post_cols = list(range(area_ci + 1, w))
        r0_post_blank_or_dup = all(
            c0[c].strip() == "" or (c0[c].strip() == c1[c].strip() and c3[c].strip() != "")
            for c in post_cols
        )
        r123_populated = any(
            c1[c].strip() != "" and c2[c].strip() != "" and c3[c].strip() != ""
            for c in post_cols
        )
        tru_seq = (
            [c0[0].strip().upper(), c1[0].strip().upper(), c2[0].strip().upper(), c3[0].strip().upper()]
            if area_ci == 1
            else []
        )
        has_shifted_tru = area_ci == 1 and tru_seq in (
            ["T", "R", "U", ""],
            ["T", "R", "U", "U"],
            ["T", "R", "R", "U"],
        )
        has_dup_on_r0 = any(c0[c].strip() != "" and c0[c].strip() == c1[c].strip() for c in post_cols)
        if r0_post_blank_or_dup and r123_populated and (has_shifted_tru or has_dup_on_r0):
            cleared_cols: list[int] = []
            for c in post_cols:
                if c0[c].strip() != "":
                    c0[c] = ""
                    cleared_cols.append(c)
            if area_ci == 1 and (has_shifted_tru or tru_seq[0] == "T"):
                c0[0], c1[0], c2[0], c3[0] = "", "T", "R", "U"

            if r0["row_type"] in ("subtotal", "total", "grand_total") and r1["row_type"] == "data":
                r1["row_type"] = r0["row_type"]
                r0["row_type"] = "data"

            lbl0 = r0["row_label"].strip()
            base_entity = re.sub(r"[\s.…—–\-]+(?:T|Total|\(a\))$", "", lbl0, flags=re.IGNORECASE).strip()
            if re.search(r"[\s.)\]—–\-]T$", lbl0) or lbl0.upper() == "T":
                r0["row_label"] = f"{base_entity} (a)".strip() if base_entity else "(a)"
            lbl1 = r1["row_label"].strip()
            if lbl1.upper() in ("", "R", "T"):
                r1["row_label"] = f"{base_entity} T".strip() if base_entity else "T"
            elif re.search(r"[\s.)\]—–\-]R$", lbl1):
                r1["row_label"] = re.sub(r"R$", "T", lbl1)
            lbl2 = r2["row_label"].strip()
            if lbl2.upper() in ("", "U", "R"):
                r2["row_label"] = "R"
            elif re.search(r"[\s.)\]—–\-]U$", lbl2):
                r2["row_label"] = re.sub(r"U$", "R", lbl2)
            lbl3 = r3["row_label"].strip()
            if not lbl3 or re.fullmatch(r"U(?:\s*\(cont\.?\))?", lbl3, re.IGNORECASE):
                r3["row_label"] = "U"
            elif re.search(r"U\s*\(cont\.?\)$", lbl3, re.IGNORECASE):
                r3["row_label"] = re.sub(r"U\s*\(cont\.?\)$", "U", lbl3, flags=re.IGNORECASE)

            if r0.get("group_path") and not r1.get("group_path"):
                r1["group_path"] = list(r0["group_path"])

            log.append(
                {
                    "rule": "realign_shifted_tru_area_ab_block",
                    "row_indices": [
                        r0["row_index"],
                        r1["row_index"],
                        r2["row_index"],
                        r3["row_index"],
                    ],
                    "area_col": area_ci,
                    "cleared_dup_cols": cleared_cols,
                }
            )
            pos += 4
            continue

        pos += 1


def _unstack_block_diagonal_multi_tier_rows(
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    log: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fold block-diagonal `K`-tier stacked rows (`(K*M) x C` -> `M x C`) when a final leaf stacks horizontal tiers."""
    if len(columns) < 3 or len(rows) < 6:
        return rows
    non_sec_pos = [i for i, r in enumerate(rows) if r.get("row_type") != "section_header"]
    n_data = len(non_sec_pos)
    if n_data < 6:
        return rows

    pnums: list[int] = []
    for c in columns:
        raw_p = str(c.get("printed_col_num") or "").strip().strip("().")
        if not raw_p.isdigit():
            return rows
        pnums.append(int(raw_p))

    runs: list[list[int]] = [[0]]
    for ci in range(1, len(pnums)):
        if pnums[ci] == pnums[ci - 1] + 1:
            runs[-1].append(ci)
        elif pnums[ci] > pnums[ci - 1] + 1:
            runs.append([ci])
        else:
            return rows

    k_tiers = len(runs)
    if k_tiers not in (2, 3) or n_data % k_tiers != 0:
        return rows
    m_rows = n_data // k_tiers
    if m_rows < 3:
        return rows

    n_cols = len(columns)
    for pos_i in non_sec_pos:
        if len(rows[pos_i].get("cells") or []) != n_cols:
            return rows

    for b_idx, col_run in enumerate(runs):
        run_set = set(col_run)
        other_cols = [c for c in range(n_cols) if c not in run_set]
        tier_indices = non_sec_pos[b_idx * m_rows : (b_idx + 1) * m_rows]
        has_any_in_run = False
        for ri in tier_indices:
            rcells = rows[ri]["cells"]
            if any(rcells[oc].strip() != "" for oc in other_cols):
                return rows
            if any(rcells[ic].strip() != "" for ic in col_run):
                has_any_in_run = True
        if not has_any_in_run:
            return rows

    # Keep leading section headers (before tier 1 repeats) and merge cells across the K tiers
    first_tier1_pos = non_sec_pos[m_rows]
    out_rows: list[dict[str, Any]] = []
    data_seen = 0
    for idx in range(first_tier1_pos):
        r = rows[idx]
        if r.get("row_type") == "section_header":
            rc = dict(r)
            rc["row_index"] = len(out_rows)
            out_rows.append(rc)
            continue
        m_pos = data_seen
        data_seen += 1
        merged_cells = list(r["cells"])
        for b_idx in range(1, k_tiers):
            src_row = rows[non_sec_pos[b_idx * m_rows + m_pos]]
            for ci in runs[b_idx]:
                merged_cells[ci] = src_row["cells"][ci]
        rc = dict(r)
        rc["row_index"] = len(out_rows)
        rc["cells"] = merged_cells
        out_rows.append(rc)

    log.append(
        {
            "rule": "unstack_block_diagonal_multi_tier_rows",
            "tiers": k_tiers,
            "rows_before": len(rows),
            "rows_after": len(out_rows),
        }
    )
    return out_rows


def validate_and_coerce_extraction(
    raw: dict[str, Any] | None,
    schema: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate and deterministically coerce a raw VLM extraction against census_table_v1.

    Never mutates `raw` in place. Returns `(coerced_table, post_processing_log)` where every
    deterministic coercion or fallback applied is explicitly recorded in `post_processing_log`.
    """
    log: list[dict[str, Any]] = []

    if schema is None:
        try:
            schema = load_schema()
        except OSError:
            schema = {}

    props = schema.get("properties") or {}
    valid_page_classes = tuple(props.get("page_class", {}).get("enum") or VALID_PAGE_CLASSES)
    valid_spread_halves = tuple(
        props.get("is_facing_spread_half", {}).get("enum") or VALID_SPREAD_HALVES
    )
    valid_row_types = tuple(
        props.get("rows", {})
        .get("items", {})
        .get("properties", {})
        .get("row_type", {})
        .get("enum")
        or VALID_ROW_TYPES
    )
    strict_top = bool(schema.get("additionalProperties") is False or not schema)

    if not isinstance(raw, dict):
        log.append(
            {
                "rule": "null_extraction_fallback",
                "field": "root",
                "from": None if raw is None else type(raw).__name__,
                "to": "empty_prose_only",
            }
        )
        return (
            {
                "page_class": "prose_only",
                "printed_page_number": "",
                "table_title": "",
                "is_facing_spread_half": "none",
                "prose_text": "",
                "columns": [],
                "rows": [],
                "footnotes": [],
            },
            log,
        )

    if strict_top:
        allowed_top = {
            "page_class",
            "printed_page_number",
            "table_title",
            "is_facing_spread_half",
            "prose_text",
            "columns",
            "rows",
            "footnotes",
        }
        for k in list(raw.keys()):
            if k not in allowed_top:
                log.append({"rule": "strip_unexpected_top_key", "key": k})

    printed_page_number = _coerce_str(
        raw.get("printed_page_number"),
        "printed_page_number",
        log,
        missing="printed_page_number" not in raw,
    )
    table_title = _coerce_str(
        raw.get("table_title"),
        "table_title",
        log,
        missing="table_title" not in raw,
    )
    prose_text = _coerce_str(
        raw.get("prose_text"),
        "prose_text",
        log,
        missing="prose_text" not in raw,
    )

    # Normalize columns
    raw_cols = raw.get("columns")
    coerced_cols: list[dict[str, Any]] = []
    if not isinstance(raw_cols, list):
        log.append(
            {
                "rule": "coerce_columns_list",
                "field": "columns",
                "from": None if raw_cols is None else type(raw_cols).__name__,
                "to": [],
            }
        )
    else:
        for idx, col in enumerate(raw_cols):
            if not isinstance(col, dict):
                log.append({"rule": "drop_invalid_column", "col_index": idx, "value": repr(col)})
                continue
            for ck in col:
                if ck not in ("col_index", "printed_col_num", "header_path"):
                    log.append({"rule": "strip_unexpected_col_key", "col_index": idx, "key": ck})
            canonical_col_idx = len(coerced_cols)
            raw_col_idx = _coerce_int(
                col.get("col_index"),
                canonical_col_idx,
                f"columns[{idx}].col_index",
                log,
            )
            if raw_col_idx != canonical_col_idx:
                log.append(
                    {
                        "rule": "canonicalize_col_index",
                        "field": f"columns[{canonical_col_idx}].col_index",
                        "from": raw_col_idx,
                        "to": canonical_col_idx,
                    }
                )
            p_num = _coerce_str(
                col.get("printed_col_num"),
                f"columns[{idx}].printed_col_num",
                log,
                missing="printed_col_num" not in col,
            )
            h_path = _coerce_str_list(col.get("header_path"), f"columns[{idx}].header_path", log)
            coerced_cols.append(
                {
                    "col_index": canonical_col_idx,
                    "printed_col_num": p_num,
                    "header_path": h_path,
                }
            )

    # Normalize rows
    raw_rows = raw.get("rows")
    coerced_rows: list[dict[str, Any]] = []
    if not isinstance(raw_rows, list):
        log.append(
            {
                "rule": "coerce_rows_list",
                "field": "rows",
                "from": None if raw_rows is None else type(raw_rows).__name__,
                "to": [],
            }
        )
    else:
        for idx, row in enumerate(raw_rows):
            if not isinstance(row, dict):
                log.append({"rule": "drop_invalid_row", "row_index": idx, "value": repr(row)})
                continue
            for rk in row:
                if rk not in ("row_index", "row_type", "group_path", "row_label", "cells"):
                    log.append({"rule": "strip_unexpected_row_key", "row_index": idx, "key": rk})
            canonical_row_idx = len(coerced_rows)
            raw_row_idx = _coerce_int(
                row.get("row_index"),
                canonical_row_idx,
                f"rows[{idx}].row_index",
                log,
            )
            if raw_row_idx != canonical_row_idx:
                log.append(
                    {
                        "rule": "canonicalize_row_index",
                        "field": f"rows[{canonical_row_idx}].row_index",
                        "from": raw_row_idx,
                        "to": canonical_row_idx,
                    }
                )
            row_label = _coerce_str(
                row.get("row_label"),
                f"rows[{idx}].row_label",
                log,
                missing="row_label" not in row,
            )
            row_type = _coerce_row_type(
                row.get("row_type"),
                row_label,
                log,
                valid_row_types,
                f"rows[{idx}].row_type",
            )
            group_path = _coerce_str_list(row.get("group_path"), f"rows[{idx}].group_path", log)

            raw_cells = row.get("cells")
            if raw_cells is None:
                if row_type != "section_header":
                    log.append(
                        {"rule": "fill_missing_cells", "field": f"rows[{idx}].cells", "to": []}
                    )
                coerced_cells: list[str] = []
            elif isinstance(raw_cells, list):
                coerced_cells = []
                for c_idx, cell_val in enumerate(raw_cells):
                    c_field = f"rows[{idx}].cells[{c_idx}]"
                    if cell_val is None:
                        log.append(
                            {
                                "rule": "coerce_cell_to_str",
                                "field": c_field,
                                "from": None,
                                "to": "",
                            }
                        )
                        cell_str = ""
                    elif isinstance(cell_val, str):
                        cell_str = _strip_hfill(cell_val, c_field, log)
                    else:
                        cell_str = _strip_hfill(str(cell_val), c_field, log)
                        log.append(
                            {
                                "rule": "coerce_cell_to_str",
                                "field": c_field,
                                "from": cell_val,
                                "to": cell_str,
                            }
                        )
                    cell_str = _normalize_cell_straddle(cell_str, c_field, log)
                    coerced_cells.append(cell_str)
            else:
                cell_str = _normalize_cell_straddle(
                    _coerce_str(raw_cells, f"rows[{idx}].cells[0]", log),
                    f"rows[{idx}].cells[0]",
                    log,
                )
                coerced_cells = [cell_str]
                log.append(
                    {
                        "rule": "coerce_cells_to_list",
                        "field": f"rows[{idx}].cells",
                        "from": type(raw_cells).__name__,
                    }
                )

            # Standardize blank partner column immediately following a `<val> [unsexed]` cell
            for c_idx in range(len(coerced_cells) - 1):
                if coerced_cells[c_idx].endswith("[unsexed]") and coerced_cells[c_idx + 1] == "":
                    coerced_cells[c_idx + 1] = "[spanned]"
                    log.append(
                        {
                            "rule": "fill_spanned_partner_cell",
                            "field": f"rows[{idx}].cells[{c_idx + 1}]",
                            "from": "",
                            "to": "[spanned]",
                        }
                    )

            coerced_rows.append(
                {
                    "row_index": canonical_row_idx,
                    "row_type": row_type,
                    "group_path": group_path,
                    "row_label": row_label,
                    "cells": coerced_cells,
                }
            )

    _realign_shifted_area_ab_blocks(coerced_rows, log)
    coerced_rows = _unstack_block_diagonal_multi_tier_rows(coerced_cols, coerced_rows, log)
    footnotes = _coerce_str_list(raw.get("footnotes"), "footnotes", log)

    spread_half = _coerce_spread_half(
        raw.get("is_facing_spread_half"),
        raw.get("page_class"),
        log,
        valid_spread_halves,
    )
    page_class = _coerce_page_class(
        raw.get("page_class"),
        spread_half,
        prose_text,
        coerced_cols,
        coerced_rows,
        footnotes,
        log,
        valid_page_classes,
    )

    if page_class == "statistical_table_spread_verso" and spread_half == "none":
        log.append(
            {
                "rule": "sync_spread_half_to_page_class",
                "from": spread_half,
                "to": "verso_left",
            }
        )
        spread_half = "verso_left"
    elif page_class == "statistical_table_spread_recto" and spread_half == "none":
        log.append(
            {
                "rule": "sync_spread_half_to_page_class",
                "from": spread_half,
                "to": "recto_right",
            }
        )
        spread_half = "recto_right"

    coerced: dict[str, Any] = {
        "page_class": page_class,
        "printed_page_number": printed_page_number,
        "table_title": table_title,
        "is_facing_spread_half": spread_half,
        "prose_text": prose_text,
        "columns": coerced_cols,
        "rows": coerced_rows,
        "footnotes": footnotes,
    }
    return coerced, log
