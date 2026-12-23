"""Resumable two-stage archival Census digitization pipeline.

Stage 1 (`extract_volume`):
  - Fetches IA custodial metadata, scandata, and page scans (2000px + lazy 3000px high-res).
  - Runs optional PaddleOCR-VL-1.8 sidecars (layout `block_bbox` + $0 witness).
  - Tier 1: Muse Ember 1.1 (`reasoning_effort="minimal"`, `prompt_cache_retention="in_memory"`).
  - Adaptive guardrails: layout-aware 2-band split or 2D column-group x row-band tiling (`cols >= 24`),
    `_w3000` edge-gutter & interior `[illegible]` recovery, surgical 2x row-band crop retries,
    tightened full-page Tier-2 backup escalation (`pass_rate < 0.85` / `width_mismatches > 3`;
    default `gemini-4-hydrogen` with `thinkingLevel="low"`, configurable via `--backup hydrogen|qwen|none`),
    verso-guided recto retry for spread mismatches, and 2x zoomed-crop corroboration before declaring
    `confirmed_source_print_error`.
  - Saves immutable raw model payloads under `stage1/raw/` and crops under `stage1/crops/`.

Stage 2 (`assemble_volume`):
  - Purely deterministic, $0 API cost, offline-rerunnable from `pages/` checkpoints.
  - Validates/coerces schemas, pairs facing spreads, stitches vertical continuations,
    reconciles intra-table & cross-table identities (`II.A <-> II.B`, `III.A <-> III.B`) and
    printed page continuity, remaps errata, and exports all scholarly release formats.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx

from openindica_census import __version__
from openindica_census.export import export_volume_release
from openindica_census.ia_client import IAClient, PageScan
from openindica_census.llm_clients import (
    ExtractionResult,
    GeminiFlashClient,
    GeminiHeliumClient,
    GeminiHydrogenClient,
    MuseEmberClient,
    QwenFlashClient,
    QwenMaxClient,
    extract_json_robust,
)
from openindica_census.paddle_client import (
    PaddleOCRClient,
    PaddlePageResult,
    find_table_bbox,
    load_paddle_sidecar,
    paddle_cross_check_cell,
    paddle_sidecar_path,
)
from openindica_census.prompts import (
    load_prompt,
    load_schema,
    prompt_provenance,
    render_prompt,
    sha256_text,
    validate_and_coerce_extraction,
)
from openindica_census.reconcile import (
    ReconciliationReport,
    check_printed_page_continuity,
    parse_census_number,
    reconcile_cross_tables,
    reconcile_table,
)
from openindica_census.stitch import (
    _first_printed_col_num,
    _last_printed_col_num,
    can_pair_facing_spread,
    detect_spread_mismatch_or_merged_rows,
    merge_band_tables,
    normalize_row_label,
    stitch_facing_spread,
    stitch_vertical_continuations,
)
from openindica_census.tiling import (
    CropSpec,
    crop_edge_gutter,
    crop_row_band,
    make_col_row_tiles,
    make_header_stitched_bands,
    merge_col_row_tiles,
)

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "census_table_v1.json"
_NON_TABLE_CLASSES = frozenset(
    {"blank_or_library_slip", "prose_only", "front_matter_toc_or_map"}
)
_PADDLE_SEM = threading.Semaphore(2)
_GENERIC_ROW_LABELS = frozenset({"", "total", "subtotal", "grand total", "males", "females"})
logger = logging.getLogger(__name__)


def _sha256_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _format_erratum_row_label(row: dict[str, Any] | None, fallback_label: str) -> str:
    lbl = str((row or {}).get("row_label") or fallback_label or "").strip()
    gp = [str(g).strip() for g in ((row or {}).get("group_path") or []) if str(g).strip()]
    clean_low = normalize_row_label(lbl)
    if gp and (not lbl or clean_low in _GENERIC_ROW_LABELS):
        prefix = " > ".join(gp)
        return f"{prefix} > {lbl}" if lbl else prefix
    return lbl


def _format_erratum_col_header(columns: list[dict[str, Any]], col_indices: list[int]) -> str:
    if not col_indices:
        return ""
    valid = [ci for ci in col_indices if 0 <= ci < len(columns)]
    if not valid:
        return str(col_indices)
    if len(valid) == 1:
        return " > ".join(columns[valid[0]].get("header_path") or [f"col_{valid[0]}"])
    first_hdr = " > ".join(columns[valid[0]].get("header_path") or [f"col_{valid[0]}"])
    last_hdr = " > ".join(columns[valid[-1]].get("header_path") or [f"col_{valid[-1]}"])
    p0 = str(columns[valid[0]].get("printed_col_num") or valid[0])
    p1 = str(columns[valid[-1]].get("printed_col_num") or valid[-1])
    if len(valid) <= 3:
        return " | ".join(
            " > ".join(columns[ci].get("header_path") or [f"col_{ci}"]) for ci in valid
        )
    return f"{first_hdr} .. {last_hdr} (cols {p0}..{p1})"


def _detect_confirmed_print_errors(
    table_id: str,
    ember_table: dict[str, Any],
    qwen_table: dict[str, Any],
    source_url: str,
    *,
    crop_image_relpath: str = "",
    crop_sha256: str = "",
) -> list[dict[str, Any]]:
    """Detect two-model agreement on arithmetic failures and format canonical errata records."""
    rep_e = reconcile_table(ember_table)
    rep_q = reconcile_table(qwen_table)
    errata: list[dict[str, Any]] = []

    q_fail_sigs = {
        (
            c.rule,
            normalize_row_label(c.row_label),
            round(c.printed or 0.0, 4),
            round(c.computed or 0.0, 4),
        )
        for c in rep_q.checks
        if c.status == "fail"
    }
    cols = ember_table.get("columns") or []
    rows_by_idx = {
        int(r.get("row_index", idx)): r for idx, r in enumerate(ember_table.get("rows") or [])
    }
    scans = ember_table.get("source_scan_pages") or []
    scan_page = int(scans[0]) if scans else ""
    printed_page = str(ember_table.get("printed_page_number") or "")

    for c in rep_e.checks:
        if c.status != "fail":
            continue
        sig = (
            c.rule,
            normalize_row_label(c.row_label),
            round(c.printed or 0.0, 4),
            round(c.computed or 0.0, 4),
        )
        if sig in q_fail_sigs:
            r_obj = rows_by_idx.get(c.row_index) if c.row_index is not None else None
            row_sp = (r_obj or {}).get("source_scan_page") or scan_page
            row_pp = str((r_obj or {}).get("printed_page") or printed_page)
            col_hdr = _format_erratum_col_header(cols, c.col_indices)
            full_label = _format_erratum_row_label(r_obj, c.row_label)
            errata.append(
                {
                    "table_id": table_id,
                    "scan_page": row_sp,
                    "printed_page": row_pp,
                    "row_index": "" if c.row_index is None else c.row_index,
                    "row_label": full_label,
                    "col_indices": list(c.col_indices),
                    "column_header": col_hdr,
                    "rule": c.rule,
                    "printed_value": c.printed,
                    "expected_value": c.computed,
                    "diff": c.diff,
                    "classification": "confirmed_source_print_error",
                    "evidence": (
                        f"Both muse-ember-1.1 and qwen4-max agreed on printed={c.printed} "
                        f"while {c.rule} computed={c.computed}."
                    ),
                    "crop_image_relpath": crop_image_relpath,
                    "crop_sha256": crop_sha256,
                    "source_page_url": source_url,
                }
            )
    return errata


def _is_better_table(
    cand: dict[str, Any],
    cand_rep: ReconciliationReport,
    cur: dict[str, Any],
    cur_rep: ReconciliationReport,
    *,
    allow_equal_with_more_rows: bool = False,
) -> bool:
    """Return True if candidate extraction strictly improves quality over current table."""
    cand_cols = len(cand.get("columns") or [])
    cur_cols = len(cur.get("columns") or [])
    cand_rows = len(cand.get("rows") or [])
    cur_rows = len(cur.get("rows") or [])

    if cand_cols == 0 or cand_rows == 0:
        return False
    if cur_cols == 0 or cur_rows == 0:
        return True

    # Protect full row count: never let a truncated candidate replace a substantially fuller
    # extraction solely because its pass_rate over fewer rows is higher (unless current table
    # has severe width mismatches that the candidate eliminates).
    cand_data_rows = sum(
        1 for r in (cand.get("rows") or []) if r.get("row_type") != "section_header"
    )
    cur_data_rows = sum(
        1 for r in (cur.get("rows") or []) if r.get("row_type") != "section_header"
    )
    fixes_severe_width = len(cur_rep.width_mismatches) > 3 and len(cand_rep.width_mismatches) == 0
    if cur_data_rows >= 10 and cand_data_rows < int(cur_data_rows * 0.90) and not fixes_severe_width:
        return False

    cand_slash = sum(
        1
        for r in (cand.get("rows") or [])
        for c in (r.get("cells") or [])
        if " / " in str(c)
    )
    cur_slash = sum(
        1
        for r in (cur.get("rows") or [])
        for c in (r.get("cells") or [])
        if " / " in str(c)
    )

    cand_pr = -1.0 if cand_rep.pass_rate is None else cand_rep.pass_rate
    cur_pr = -1.0 if cur_rep.pass_rate is None else cur_rep.pass_rate

    cand_score = (
        -len(cand_rep.width_mismatches),
        round(cand_pr, 4),
        -cand_slash,
        -len(cand_rep.illegible_cells),
        cand_rep.passed,
    )
    cur_score = (
        -len(cur_rep.width_mismatches),
        round(cur_pr, 4),
        -cur_slash,
        -len(cur_rep.illegible_cells),
        cur_rep.passed,
    )
    if cand_score > cur_score:
        return True
    return bool(allow_equal_with_more_rows and cand_score[:4] == cur_score[:4] and cand_rows > cur_rows)


def _save_raw_payload(
    raw_dir: Path,
    scan_page: int,
    tag: str,
    res: ExtractionResult,
    prompt_info: dict[str, Any],
) -> Path:
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / f"n{scan_page:04d}.{tag}.raw.json"
    if not path.exists():
        payload = {
            "model": res.model,
            "endpoint": res.endpoint,
            "params": res.params,
            "prompt_provenance": prompt_info,
            "finish_reason": res.finish_reason,
            "usage": {
                "input_tokens": res.input_tokens,
                "output_tokens": res.output_tokens,
                "cached_tokens": res.cached_tokens,
                "reasoning_tokens": res.reasoning_tokens,
                "latency_s": res.latency_s,
                "cost_usd": res.cost_usd,
            },
            "extracted_at": res.extracted_at,
            "raw_output_sha256": res.raw_output_sha256,
            "content": res.content,
            "raw_response": res.raw_response,
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _has_slash_merged_cells(table: dict[str, Any]) -> bool:
    return any(
        " / " in str(c)
        for r in (table.get("rows") or [])
        for c in (r.get("cells") or [])
    )


def _ensure_highres_scan(
    ia_id: str,
    scan_page: int,
    scans_dir: Path,
    fallback_path: Path,
) -> Path:
    """Lazily fetch or render `_w3000` scan for dense tiling / gutter recovery; fallback cleanly if offline."""
    hi_path = scans_dir / f"n{scan_page:04d}_w3000.jpg"
    if hi_path.is_file():
        return hi_path
    meta_file = scans_dir.parent / "volume_metadata.json"
    if meta_file.is_file():
        try:
            vmeta = json.loads(meta_file.read_text(encoding="utf-8"))
            local_pdf = ((vmeta.get("source") or {}).get("local_pdf_path") or "").strip()
            if local_pdf and Path(local_pdf).is_file():
                from openindica_census.pdf_client import LocalPDFClient

                pdf_client = LocalPDFClient(Path(local_pdf), doc_id=ia_id)
                return pdf_client.render_page_image(
                    scan_page=scan_page,
                    dest_dir=scans_dir,
                    width=3000,
                ).local_path
        except (OSError, ValueError, RuntimeError):
            pass
    try:
        with IAClient(timeout=60.0) as ia:
            hi_scan = ia.fetch_highres_page_image(
                ia_id=ia_id,
                scan_page=scan_page,
                dest_dir=scans_dir,
                width=3000,
            )
            return hi_scan.local_path
    except (httpx.HTTPError, OSError, ValueError, RuntimeError):
        return fallback_path


def _maybe_run_paddle(
    scan: PageScan,
    paddle_dir: Path,
    enable_paddle: bool,
) -> tuple[PaddlePageResult | None, Path | None]:
    if not enable_paddle:
        return None, None
    sidecar = paddle_sidecar_path(paddle_dir, scan.scan_page)
    cached = load_paddle_sidecar(sidecar)
    if cached is not None:
        return cached, sidecar
    if not os.environ.get("PADDLEOCR_API_KEY"):
        return None, None
    try:
        with _PADDLE_SEM, PaddleOCRClient() as pc:
            res = pc.analyze_page(scan.local_path, sidecar_path=sidecar)
            return res, sidecar
    except (httpx.HTTPError, KeyError, OSError, RuntimeError, TimeoutError, ValueError):
        return None, None


def _match_crop_row_to_table_row(
    target_row: dict[str, Any],
    crop_rows: list[dict[str, Any]],
    expected_pos: int | None = None,
    col_map: list[int] | None = None,
) -> dict[str, Any] | None:
    """Align a single row from a zoomed crop back to `target_row` using cell + label signatures."""
    non_sec = [r for r in crop_rows if r.get("row_type") != "section_header"]
    if not non_sec:
        return None

    t_lbl = normalize_row_label(target_row.get("row_label", ""))
    t_type = str(target_row.get("row_type") or "data")
    t_cells = [str(c).strip() for c in (target_row.get("cells") or [])]
    is_generic = (not t_lbl) or (t_lbl in _GENERIC_ROW_LABELS)

    best_row: dict[str, Any] | None = None
    best_score = -1.0
    best_matches = 0
    best_cmp = 0

    for idx, cr in enumerate(non_sec):
        c_lbl = normalize_row_label(cr.get("row_label", ""))
        if t_lbl and c_lbl and not is_generic and c_lbl not in _GENERIC_ROW_LABELS and t_lbl != c_lbl:
            from difflib import SequenceMatcher

            if SequenceMatcher(None, t_lbl, c_lbl).ratio() < 0.78:
                continue

        score = 0.0
        if cr.get("row_type") == t_type:
            score += 0.35
        if t_lbl and c_lbl and t_lbl == c_lbl and not is_generic:
            score += 0.6

        c_cells = [str(c).strip() for c in (cr.get("cells") or [])]
        matches = 0
        n_cmp = 0
        if col_map:
            pairs = [
                (mc_i, tbl_ci)
                for mc_i, tbl_ci in enumerate(col_map)
                if 0 <= tbl_ci < len(t_cells) and mc_i < len(c_cells)
            ]
        else:
            n_min = min(len(t_cells), len(c_cells))
            pairs = [(i, i) for i in range(n_min)]
        n_cmp = len(pairs)

        for mc_i, tbl_ci in pairs:
            tv = t_cells[tbl_ci]
            cv = c_cells[mc_i]
            if tv == cv:
                matches += 1
            else:
                ptv = parse_census_number(tv)
                pcv = parse_census_number(cv)
                if (
                    (
                        ptv.value is not None
                        and pcv.value is not None
                        and abs(ptv.value - pcv.value) <= 1e-6
                    )
                    or (ptv.is_nil and pcv.is_nil)
                ):
                    matches += 1

        if n_cmp > 0:
            score += 2.0 * (matches / n_cmp)
        if expected_pos is not None:
            score -= 0.03 * abs(idx - expected_pos)

        if score > best_score:
            best_score = score
            best_row = cr
            best_matches = matches
            best_cmp = n_cmp

    if best_row is None:
        return None
    if is_generic and best_cmp >= 2 and best_matches == 0:
        return None
    min_score = 0.85 if is_generic else 0.50
    return best_row if best_score >= min_score else None


def _map_crop_cols_to_table(
    table_cols: list[dict[str, Any]],
    crop_cols: list[dict[str, Any]],
    hint_cols: list[int] | None = None,
) -> list[int]:
    """Map crop column indices onto `table_cols` indices using printed_col_num & header_path."""
    if len(crop_cols) == len(table_cols):
        return list(range(len(table_cols)))

    # Match by printed_col_num first
    pnum_to_idx: dict[str, int] = {}
    for idx, col in enumerate(table_cols):
        pn = str(col.get("printed_col_num") or "").strip().rstrip(".")
        if pn.isdigit():
            pnum_to_idx[pn] = idx

    mapped: list[int] = []
    for cc in crop_cols:
        pn = str(cc.get("printed_col_num") or "").strip().rstrip(".")
        if pn in pnum_to_idx:
            mapped.append(pnum_to_idx[pn])
            continue
        hp = [str(h).strip().lower().rstrip(".") for h in (cc.get("header_path") or [])]
        matched_i = -1
        for idx, tc in enumerate(table_cols):
            if idx in mapped:
                continue
            thp = [str(h).strip().lower().rstrip(".") for h in (tc.get("header_path") or [])]
            if hp and thp == hp:
                matched_i = idx
                break
        mapped.append(matched_i)

    if all(m >= 0 for m in mapped):
        return mapped

    # Contiguous slice fallback using hint_cols
    if hint_cols:
        c_start = max(0, min(hint_cols) - 1)
        if c_start + len(crop_cols) <= len(table_cols):
            return list(range(c_start, c_start + len(crop_cols)))
    return []


def _stamp_healed_col(row: dict[str, Any], col_idx: int, crop_rel: str = "") -> None:
    healed = list(row.get("healed_cols") or [])
    if col_idx not in healed:
        healed.append(col_idx)
        row["healed_cols"] = sorted(healed)
    if crop_rel and not row.get("crop_provenance_ref"):
        row["crop_provenance_ref"] = crop_rel


def _recover_illegible_cells(
    *,
    table: dict[str, Any],
    report: ReconciliationReport,
    scan: PageScan,
    scans_dir: Path,
    crops_dir: Path,
    raw_dir: Path,
    paddle_res: PaddlePageResult | None,
    ember: MuseEmberClient,
    sys_prompt: str,
    schema: dict[str, Any],
    tiers_used: list[str],
    crops_provenance: list[dict[str, Any]],
) -> tuple[dict[str, Any], ReconciliationReport, float, list[dict[str, Any]]]:
    """Use `_w3000` edge-gutter & row-band crops + Paddle witness to recover `[illegible]` cells."""
    if not report.illegible_cells:
        return table, report, 0.0, []

    pclass = str(table.get("page_class") or "")
    if pclass in _NON_TABLE_CLASSES:
        return table, report, 0.0, []

    hi_path = _ensure_highres_scan(scan.ia_id, scan.scan_page, scans_dir, scan.local_path)
    paddle_blocks = paddle_res.blocks if paddle_res else None
    rows = table.get("rows") or []
    cols = table.get("columns") or []
    n_cols = len(cols)
    non_sec_rows = [r for r in rows if r.get("row_type") != "section_header"]
    non_sec_pos_by_ridx = {
        int(r.get("row_index", i)): pos for pos, (i, r) in enumerate(enumerate(non_sec_rows))
    }
    rows_by_idx = {int(r.get("row_index", i)): r for i, r in enumerate(rows)}

    # Group illegible cells into left-gutter, right-gutter, or interior row bands
    left_rows: list[int] = []
    right_rows: list[int] = []
    interior_by_row: dict[int, list[int]] = {}
    for r_idx, c_idx, _raw in report.illegible_cells:
        if c_idx <= 1:
            left_rows.append(r_idx)
        elif n_cols >= 4 and c_idx >= n_cols - 2:
            right_rows.append(r_idx)
        else:
            interior_by_row.setdefault(r_idx, []).append(c_idx)

    crop_prompt = load_prompt("census_crop_verify_v1")
    crop_prov = prompt_provenance("census_crop_verify_v1")
    extra_cost = 0.0
    witness_notes: list[dict[str, Any]] = []
    working = json.loads(json.dumps(table))
    w_rows_by_idx = {int(r.get("row_index", i)): r for i, r in enumerate(working.get("rows") or [])}

    def _apply_crop_recovery(
        crop_img: Any,
        spec: CropSpec,
        target_ridxs: list[int],
        hint_cols: list[int] | None,
        tag: str,
    ) -> None:
        nonlocal extra_cost
        crops_provenance.append(spec.to_dict())
        res = ember.extract_pil_image(
            crop_img,
            system_prompt=sys_prompt,
            user_prompt=crop_prompt,
            json_schema=schema,
            schema_name="census_table_v1",
        )
        extra_cost += res.cost_usd
        _save_raw_payload(raw_dir, scan.scan_page, tag, res, crop_prov)
        if not res.parsed_json:
            return
        coerced, _ = validate_and_coerce_extraction(res.parsed_json, schema)
        crop_cols = coerced.get("columns") or []
        crop_rows = coerced.get("rows") or []
        col_map = _map_crop_cols_to_table(cols, crop_cols, hint_cols=hint_cols)
        if not col_map:
            return

        r_min_pos = min(non_sec_pos_by_ridx.get(ri, 0) for ri in target_ridxs)
        ctx_top = max(0, r_min_pos - 1)
        for ri in sorted(set(target_ridxs)):
            orig_r = rows_by_idx.get(ri)
            work_r = w_rows_by_idx.get(ri)
            if not orig_r or not work_r:
                continue
            exp_pos = non_sec_pos_by_ridx.get(ri, 0) - ctx_top
            matched = _match_crop_row_to_table_row(
                orig_r, crop_rows, expected_pos=exp_pos, col_map=col_map
            )
            if not matched:
                continue
            m_cells = matched.get("cells") or []
            w_cells = work_r.get("cells") or []
            for mc_i, tbl_ci in enumerate(col_map):
                if not (0 <= tbl_ci < len(w_cells)) or mc_i >= len(m_cells):
                    continue
                if "[illegible]" not in str(w_cells[tbl_ci]).lower():
                    continue
                cand_val = str(m_cells[mc_i]).strip()
                if cand_val and "[illegible]" not in cand_val.lower():
                    w_cells[tbl_ci] = cand_val
                    _stamp_healed_col(work_r, tbl_ci, spec.crop_image_path)

    # 1. Recover left / right edge gutters using `_w3000` zoomed gutter + header context
    if left_rows:
        if "tier1c_w3000_gutter_recovery" not in tiers_used:
            tiers_used.append("tier1c_w3000_gutter_recovery")
        # Include cols [0, 1, 2] via crop_row_band over all affected rows for crisp header + alignment
        pos_list = sorted({non_sec_pos_by_ridx[ri] for ri in left_rows if ri in non_sec_pos_by_ridx})
        if pos_list:
            crop_im, spec = crop_row_band(
                hi_path,
                row_indices=pos_list,
                total_rows=max(1, len(non_sec_rows)),
                paddle_blocks=paddle_blocks,
                upscale=1.0 if hi_path != scan.local_path else 2.0,
                sharpen=True,
                col_indices=[0, min(2, max(0, n_cols - 1))],
                total_cols=max(1, n_cols),
                context_rows=1,
                out_dir=crops_dir,
                crop_id_prefix=f"n{scan.scan_page:04d}_gutter_left",
            )
            _apply_crop_recovery(crop_im, spec, left_rows, [0, 1, 2], "gutter_left")
        else:
            crop_im, spec = crop_edge_gutter(
                hi_path,
                side="left",
                frac=0.26,
                upscale=1.5,
                sharpen=True,
                out_dir=crops_dir,
                crop_id_prefix=f"n{scan.scan_page:04d}",
            )
            crops_provenance.append(spec.to_dict())

    if right_rows:
        if "tier1c_w3000_gutter_recovery" not in tiers_used:
            tiers_used.append("tier1c_w3000_gutter_recovery")
        pos_list = sorted({non_sec_pos_by_ridx[ri] for ri in right_rows if ri in non_sec_pos_by_ridx})
        if pos_list:
            c0 = max(0, n_cols - 3)
            c1 = max(0, n_cols - 1)
            crop_im, spec = crop_row_band(
                hi_path,
                row_indices=pos_list,
                total_rows=max(1, len(non_sec_rows)),
                paddle_blocks=paddle_blocks,
                upscale=1.0 if hi_path != scan.local_path else 2.0,
                sharpen=True,
                col_indices=[c0, c1],
                total_cols=max(1, n_cols),
                context_rows=1,
                out_dir=crops_dir,
                crop_id_prefix=f"n{scan.scan_page:04d}_gutter_right",
            )
            _apply_crop_recovery(crop_im, spec, right_rows, list(range(c0, c1 + 1)), "gutter_right")

    # 2. Recover interior `[illegible]` rows (e.g. n0326 row 37)
    if interior_by_row:
        if "tier1c_w3000_gutter_recovery" not in tiers_used:
            tiers_used.append("tier1c_w3000_gutter_recovery")
        sorted_ridxs = sorted(interior_by_row)
        clusters: list[list[int]] = []
        for ri in sorted_ridxs:
            if not clusters or ri > clusters[-1][-1] + 4:
                clusters.append([ri])
            else:
                clusters[-1].append(ri)
        for c_idx_cluster, cluster in enumerate(clusters[:3]):
            pos_list = sorted({non_sec_pos_by_ridx[ri] for ri in cluster if ri in non_sec_pos_by_ridx})
            if not pos_list:
                continue
            crop_im, spec = crop_row_band(
                hi_path,
                row_indices=pos_list,
                total_rows=max(1, len(non_sec_rows)),
                paddle_blocks=paddle_blocks,
                upscale=1.0 if hi_path != scan.local_path else 2.0,
                sharpen=True,
                context_rows=1,
                out_dir=crops_dir,
                crop_id_prefix=f"n{scan.scan_page:04d}_ill_{c_idx_cluster}",
            )
            _apply_crop_recovery(crop_im, spec, cluster, None, f"ill_{c_idx_cluster}")

    # 3. $0 Paddle witness log on any remaining illegible cells
    rep_after = reconcile_table(working)
    if paddle_res is not None and rep_after.illegible_cells:
        for ri, ci, raw_ill in rep_after.illegible_cells[:15]:
            r_obj = w_rows_by_idx.get(ri) or {}
            chk = paddle_cross_check_cell(
                paddle_res,
                row_label=str(r_obj.get("row_label") or ""),
                col_index=ci,
                candidate_value=raw_ill,
                expected_cols=n_cols,
                row_index=non_sec_pos_by_ridx.get(ri),
            )
            witness_notes.append({"row_index": ri, "col_index": ci, **chk})

    return working, rep_after, extra_cost, witness_notes


def _surgical_row_crop_retry(
    *,
    table: dict[str, Any],
    report: ReconciliationReport,
    scan: PageScan,
    scans_dir: Path,
    crops_dir: Path,
    raw_dir: Path,
    paddle_res: PaddlePageResult | None,
    ember: MuseEmberClient,
    sys_prompt: str,
    schema: dict[str, Any],
    tiers_used: list[str],
    crops_provenance: list[dict[str, Any]],
) -> tuple[dict[str, Any], ReconciliationReport, float]:
    """Run targeted zoomed `_w3000` row-band crops (column-sliced on wide tables >=15 cols)."""
    if report.failed == 0:
        return table, report, 0.0

    rows = table.get("rows") or []
    cols = table.get("columns") or []
    n_cols = len(cols)

    failing_ridxs = sorted(
        {
            chk.row_index
            for chk in report.checks
            if chk.status == "fail" and chk.row_index is not None
        }
    )
    use_col_sliced = n_cols >= 15
    max_failing_rows = 40 if use_col_sliced else 10
    if not failing_ridxs or len(failing_ridxs) > max_failing_rows:
        return table, report, 0.0

    non_sec = [r for r in rows if r.get("row_type") != "section_header"]
    pos_by_ridx = {int(r.get("row_index", i)): pos for pos, (i, r) in enumerate(enumerate(non_sec))}
    hi_path = _ensure_highres_scan(scan.ia_id, scan.scan_page, scans_dir, scan.local_path)
    paddle_blocks = paddle_res.blocks if paddle_res else None

    def _cluster_rows(ridxs: list[int]) -> list[list[int]]:
        out: list[list[int]] = []
        for ri in sorted(set(ridxs)):
            if not out or (ri - out[-1][-1] > 3) or len(out[-1]) >= 6:
                out.append([ri])
            else:
                out[-1].append(ri)
        return out

    # Build (col_slice_or_None, row_cluster) crop tasks
    crop_tasks: list[tuple[list[int] | None, list[int]]] = []
    if use_col_sliced:
        by_cols: dict[tuple[int, ...], set[int]] = {}
        for chk in report.checks:
            if chk.status != "fail" or chk.row_index is None:
                continue
            ckey = tuple(sorted({int(ci) for ci in chk.col_indices if 0 <= ci < n_cols}))
            rset = by_cols.setdefault(ckey, set())
            rset.add(int(chk.row_index))
            if chk.row_indices and len(chk.row_indices) <= 8:
                rset.update(int(ri) for ri in chk.row_indices)
        for ckey, rset in sorted(by_cols.items()):
            col_hint = list(ckey) if ckey else None
            for cluster in _cluster_rows(list(rset)):
                crop_tasks.append((col_hint, cluster))
        crop_tasks = crop_tasks[:16]
    else:
        target_ridxs: set[int] = set(failing_ridxs)
        for chk in report.checks:
            if chk.status == "fail" and chk.row_indices and len(chk.row_indices) <= 8:
                target_ridxs.update(int(ri) for ri in chk.row_indices)
        for cluster in _cluster_rows(list(target_ridxs))[:3]:
            crop_tasks.append((None, cluster))

    if not crop_tasks:
        return table, report, 0.0

    if "tier1d_surgical_row_crop" not in tiers_used:
        tiers_used.append("tier1d_surgical_row_crop")

    crop_prompt = load_prompt("census_crop_verify_v1")
    crop_prov = prompt_provenance("census_crop_verify_v1")
    working = json.loads(json.dumps(table))
    cur_rep = report
    extra_cost = 0.0

    for idx_c, (col_hint, cluster) in enumerate(crop_tasks):
        pos_list = sorted({pos_by_ridx[ri] for ri in cluster if ri in pos_by_ridx})
        if not pos_list:
            continue
        crop_im, spec = crop_row_band(
            hi_path,
            row_indices=pos_list,
            total_rows=max(1, len(non_sec)),
            paddle_blocks=paddle_blocks,
            upscale=1.0 if hi_path != scan.local_path else 2.0,
            sharpen=True,
            col_indices=col_hint,
            total_cols=n_cols if col_hint else None,
            context_rows=1,
            out_dir=crops_dir,
            crop_id_prefix=f"n{scan.scan_page:04d}_surg_{idx_c}",
        )
        crops_provenance.append(spec.to_dict())
        res = ember.extract_pil_image(
            crop_im,
            system_prompt=sys_prompt,
            user_prompt=crop_prompt,
            json_schema=schema,
            schema_name="census_table_v1",
        )
        extra_cost += res.cost_usd
        _save_raw_payload(raw_dir, scan.scan_page, f"surg_{idx_c}", res, crop_prov)
        if not res.parsed_json:
            continue
        coerced, _ = validate_and_coerce_extraction(res.parsed_json, schema)
        crop_cols = coerced.get("columns") or []
        crop_rows = coerced.get("rows") or []
        col_map = _map_crop_cols_to_table(cols, crop_cols, hint_cols=col_hint)
        if not col_map:
            continue

        cand = json.loads(json.dumps(working))
        c_rows_by_idx = {int(r.get("row_index", i)): r for i, r in enumerate(cand.get("rows") or [])}
        ctx_top = max(0, min(pos_list) - 1)
        allowed_cols = set(col_hint) if col_hint else None
        changed = False
        for ri in cluster:
            work_r = c_rows_by_idx.get(ri)
            if not work_r:
                continue
            exp_pos = pos_by_ridx.get(ri, 0) - ctx_top
            matched = _match_crop_row_to_table_row(
                work_r, crop_rows, expected_pos=exp_pos, col_map=col_map
            )
            if not matched:
                continue
            m_cells = matched.get("cells") or []
            w_cells = work_r.get("cells") or []
            for mc_i, tbl_ci in enumerate(col_map):
                if allowed_cols is not None and tbl_ci not in allowed_cols:
                    continue
                if 0 <= tbl_ci < len(w_cells) and mc_i < len(m_cells):
                    new_val = str(m_cells[mc_i]).strip()
                    if new_val and new_val != str(w_cells[tbl_ci]).strip():
                        w_cells[tbl_ci] = new_val
                        _stamp_healed_col(work_r, tbl_ci, spec.crop_image_path)
                        changed = True

        if changed:
            cand_rep = reconcile_table(cand)
            if cand_rep.failed < cur_rep.failed and len(cand_rep.width_mismatches) <= len(cur_rep.width_mismatches):
                working = cand
                cur_rep = cand_rep

    return working, cur_rep, extra_cost


def _run_2d_col_row_tiling(
    *,
    scan: PageScan,
    scans_dir: Path,
    crops_dir: Path,
    raw_dir: Path,
    paddle_blocks: list[dict[str, Any]] | None,
    n_rows_est: int,
    ember: MuseEmberClient,
    sys_prompt: str,
    schema: dict[str, Any],
    crops_provenance: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float]:
    """Run 2D column-group x row-band tiling on ultra-dense wide tables (cols >= 24)."""
    hi_path = _ensure_highres_scan(scan.ia_id, scan.scan_page, scans_dir, scan.local_path)
    n_col_groups = 2
    n_row_bands = 3 if n_rows_est >= 45 else 2
    tiles = make_col_row_tiles(
        hi_path,
        paddle_blocks=paddle_blocks,
        n_col_groups=n_col_groups,
        n_row_bands=n_row_bands,
        upscale=1.0 if hi_path != scan.local_path else None,
        sharpen=True,
        out_dir=crops_dir,
        crop_id_prefix=f"n{scan.scan_page:04d}",
    )

    tile_prompt = load_prompt("census_col_tile_v1")
    tile_prov = prompt_provenance("census_col_tile_v1")
    tile_tables: list[dict[str, Any]] = []
    cost = 0.0

    for idx, (tile_im, spec) in enumerate(tiles):
        crops_provenance.append(spec.to_dict())
        res = ember.extract_pil_image(
            tile_im,
            system_prompt=sys_prompt,
            user_prompt=tile_prompt,
            json_schema=schema,
            schema_name="census_table_v1",
        )
        cost += res.cost_usd
        _save_raw_payload(raw_dir, scan.scan_page, f"tile_{idx}", res, tile_prov)
        coerced, _ = validate_and_coerce_extraction(res.parsed_json, schema)
        tile_tables.append(coerced)

    if not any(t.get("rows") for t in tile_tables):
        return None, cost

    merged = merge_col_row_tiles(tile_tables, n_row_bands=n_row_bands, n_col_groups=n_col_groups)
    coerced_merged, _ = validate_and_coerce_extraction(merged, schema)
    return coerced_merged, cost


VALID_BACKUP_MODELS: tuple[str, ...] = ("flash", "qwen-flash", "helium", "hydrogen", "qwen", "none")


def _resolve_backup_model(
    backup_model: str | None = None,
    enable_qwen_escalation: bool = True,
) -> str:
    """Resolve backup witness/escalation model (`helium`, `hydrogen`, `qwen`, or `none`)."""
    if backup_model is None:
        return "hydrogen" if enable_qwen_escalation else "none"
    val = backup_model.strip().lower()
    if val not in VALID_BACKUP_MODELS:
        raise ValueError(
            f"Unsupported backup_model={backup_model!r}; expected one of {VALID_BACKUP_MODELS}."
        )
    return val


def _process_single_page(
    scan: PageScan,
    page_cache_path: Path,
    scans_dir: Path,
    raw_dir: Path,
    crops_dir: Path,
    paddle_dir: Path,
    schema: dict[str, Any],
    *,
    enable_band_split: bool = True,
    enable_qwen_escalation: bool = True,
    backup_model: str | None = None,
    enable_paddle: bool = True,
    enable_gutter_recovery: bool = True,
    enable_surgical_row_crops: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Run Stage 1 extraction + guardrails for one scan page (resumable)."""
    if page_cache_path.exists() and not overwrite:
        return json.loads(page_cache_path.read_text(encoding="utf-8"))

    sys_prompt = load_prompt("census_system_v2")
    usr_strict = load_prompt("census_user_strict_v2")
    usr_json = load_prompt("census_user_json_v2")
    strict_prov = prompt_provenance("census_user_strict_v2")
    qwen_prov = prompt_provenance("census_user_json_v2")

    total_cost = 0.0
    tiers_used: list[str] = ["tier1_ember"]
    crops_provenance: list[dict[str, Any]] = []
    paddle_witness_notes: list[dict[str, Any]] = []

    paddle_res, paddle_sidecar = _maybe_run_paddle(scan, paddle_dir, enable_paddle)
    paddle_blocks = paddle_res.blocks if paddle_res else None

    with MuseEmberClient() as ember:
        res: ExtractionResult = ember.extract_image(
            image_path=scan.local_path,
            system_prompt=sys_prompt,
            user_prompt=usr_strict,
            json_schema=schema,
            schema_name="census_table_v1",
            detail="high",
            reasoning_effort="minimal",
        )
        total_cost += res.cost_usd
        _save_raw_payload(raw_dir, scan.scan_page, "tier1_ember", res, strict_prov)

        best_table, post_proc = validate_and_coerce_extraction(res.parsed_json, schema)
        active_prov = strict_prov
        active_result = res

        # Guardrail 0: If Ember classified page as prose_only but Paddle found a table block, extract inset table
        if (
            best_table.get("page_class") == "prose_only"
            and paddle_res is not None
            and paddle_res.table_blocks
        ):
            t_bbox = find_table_bbox(paddle_res, scan.dims_px)
            if t_bbox is not None:
                tiers_used.append("tier1a_paddle_inset_crop")
                res_in = ember.extract_image(
                    image_path=scan.local_path,
                    system_prompt=sys_prompt,
                    user_prompt=usr_strict,
                    json_schema=schema,
                    schema_name="census_table_v1",
                    crop_box_px=t_bbox,
                    upscale=1.5,
                )
                total_cost += res_in.cost_usd
                _save_raw_payload(raw_dir, scan.scan_page, "inset_crop", res_in, strict_prov)
                inset_tbl, _ = validate_and_coerce_extraction(res_in.parsed_json, schema)
                if inset_tbl.get("columns") and inset_tbl.get("rows"):
                    best_table["page_class"] = "prose_with_inset_table"
                    best_table["columns"] = inset_tbl["columns"]
                    best_table["rows"] = inset_tbl["rows"]
                    if inset_tbl.get("table_title") and not best_table.get("table_title"):
                        best_table["table_title"] = inset_tbl["table_title"]

        best_rep = reconcile_table(best_table)
        is_table_page = best_table.get("page_class") not in _NON_TABLE_CLASSES
        n_cols = len(best_table.get("columns") or [])
        n_rows = len(best_table.get("rows") or [])
        pr_now = best_rep.pass_rate

        # Guardrail 1: 2D Col-Row Tiling for ultra-dense wide tables (cols >= 24 or >=18 x 45+ rows)
        is_ultra_dense = n_cols >= 24 or (n_cols >= 18 and n_rows >= 45)
        needs_dense_tiling = (
            enable_band_split
            and is_table_page
            and is_ultra_dense
            and (
                res.finish_reason == "length"
                or res.parsed_json is None
                or (pr_now is not None and pr_now < 0.96)
                or len(best_rep.width_mismatches) > 0
                or len(best_rep.illegible_cells) >= 3
                or _has_slash_merged_cells(best_table)
            )
        )
        if needs_dense_tiling:
            tiers_used.append("tier1b_col_row_tiling")
            tiled_tbl, tile_cost = _run_2d_col_row_tiling(
                scan=scan,
                scans_dir=scans_dir,
                crops_dir=crops_dir,
                raw_dir=raw_dir,
                paddle_blocks=paddle_blocks,
                n_rows_est=max(n_rows, 30),
                ember=ember,
                sys_prompt=sys_prompt,
                schema=schema,
                crops_provenance=crops_provenance,
            )
            total_cost += tile_cost
            if tiled_tbl is not None:
                rep_tile = reconcile_table(tiled_tbl)
                if _is_better_table(
                    tiled_tbl,
                    rep_tile,
                    best_table,
                    best_rep,
                    allow_equal_with_more_rows=(
                        res.finish_reason == "length" or _has_slash_merged_cells(best_table)
                    ),
                ):
                    best_table = tiled_tbl
                    best_rep = rep_tile

        # Guardrail 1b: Layout-aware 2-band split for standard dense or truncated pages
        n_cols = len(best_table.get("columns") or [])
        needs_band_split = (
            enable_band_split
            and not needs_dense_tiling
            and (
                res.finish_reason == "length"
                or res.parsed_json is None
                or (
                    n_cols >= 10
                    and (best_rep.failed >= 3 or len(best_rep.width_mismatches) > 0)
                )
                or _has_slash_merged_cells(best_table)
            )
        )
        if needs_band_split:
            tiers_used.append("tier1b_ember_band_split")
            bands = make_header_stitched_bands(
                scan.local_path,
                n_bands=2,
                paddle_blocks=paddle_blocks,
                out_dir=crops_dir,
                crop_id_prefix=f"n{scan.scan_page:04d}",
            )
            band_tables: list[dict[str, Any]] = []
            for b_idx, (b_im, b_spec) in enumerate(bands):
                crops_provenance.append(b_spec.to_dict())
                pos_note = (
                    f" (This is band {b_idx + 1} of 2"
                    + ("; column header repeated at top" if b_idx > 0 else "")
                    + "; extract all visible rows.)"
                )
                r_band = ember.extract_pil_image(
                    b_im,
                    system_prompt=sys_prompt,
                    user_prompt=usr_strict + pos_note,
                    json_schema=schema,
                    schema_name="census_table_v1",
                )
                total_cost += r_band.cost_usd
                _save_raw_payload(raw_dir, scan.scan_page, f"band_{b_idx}", r_band, strict_prov)
                b_tbl, _ = validate_and_coerce_extraction(r_band.parsed_json, schema)
                band_tables.append(b_tbl)

            if len(band_tables) == 2 and (band_tables[0].get("rows") or band_tables[1].get("rows")):
                merged_bs, bs_pp = validate_and_coerce_extraction(
                    merge_band_tables(band_tables[0], band_tables[1]),
                    schema,
                )
                rep_bs = reconcile_table(merged_bs)
                if _is_better_table(
                    merged_bs,
                    rep_bs,
                    best_table,
                    best_rep,
                    allow_equal_with_more_rows=(
                        res.finish_reason == "length" or _has_slash_merged_cells(best_table)
                    ),
                ):
                    best_table = merged_bs
                    best_rep = rep_bs
                    post_proc.extend(bs_pp)

        # Guardrail 2: `_w3000` gutter & interior `[illegible]` recovery
        if enable_gutter_recovery and best_rep.illegible_cells:
            best_table, best_rep, gut_cost, paddle_witness_notes = _recover_illegible_cells(
                table=best_table,
                report=best_rep,
                scan=scan,
                scans_dir=scans_dir,
                crops_dir=crops_dir,
                raw_dir=raw_dir,
                paddle_res=paddle_res,
                ember=ember,
                sys_prompt=sys_prompt,
                schema=schema,
                tiers_used=tiers_used,
                crops_provenance=crops_provenance,
            )
            total_cost += gut_cost

        # Guardrail 3: Surgical 2x row-band crops for localized math failures
        if enable_surgical_row_crops and best_rep.failed > 0:
            best_table, best_rep, surg_cost = _surgical_row_crop_retry(
                table=best_table,
                report=best_rep,
                scan=scan,
                scans_dir=scans_dir,
                crops_dir=crops_dir,
                raw_dir=raw_dir,
                paddle_res=paddle_res,
                ember=ember,
                sys_prompt=sys_prompt,
                schema=schema,
                tiers_used=tiers_used,
                crops_provenance=crops_provenance,
            )
            total_cost += surg_cost

    # Guardrail 4: Tightened full-page Tier-2 backup escalation
    resolved_backup = _resolve_backup_model(backup_model, enable_qwen_escalation)
    pr_final = best_rep.pass_rate
    escalation_reasons: list[str] = []
    tier1_parse_failed = (
        res.parsed_json is None
        and not best_table.get("rows")
        and not str(best_table.get("prose_text") or "").strip()
    )
    if tier1_parse_failed:
        escalation_reasons.append("tier1_parse_failed")
    elif best_table.get("page_class") not in _NON_TABLE_CLASSES:
        if pr_final is not None and pr_final < 0.85:
            escalation_reasons.append(f"pass_rate={pr_final:.4f}<0.85")
        if len(best_rep.width_mismatches) > 3:
            escalation_reasons.append(f"width_mismatches={len(best_rep.width_mismatches)}>3")

    if escalation_reasons and resolved_backup in ("flash", "helium", "hydrogen"):
        if not os.environ.get("GEMINI_API_KEY"):
            logger.warning(
                "Skipping Tier-2 %s escalation on n%04d: GEMINI_API_KEY is not set.",
                resolved_backup,
                scan.scan_page,
            )
            post_proc.append({"rule": "backup_skipped_missing_key", "backup": resolved_backup})
        else:
            gemini_map = {
                "flash": ("tier2_gemini_flash", GeminiFlashClient, "tier2_flash"),
                "helium": ("tier2_gemini_helium", GeminiHeliumClient, "tier2_helium"),
                "hydrogen": ("tier2_gemini_hydrogen", GeminiHydrogenClient, "tier2_hydrogen"),
            }
            tier_tag, client_cls, raw_tag = gemini_map[resolved_backup]
            tiers_used.append(tier_tag)
            with client_cls(thinking_level="low") as gemini:
                res_g = gemini.extract_image(
                    image_path=scan.local_path,
                    system_prompt=sys_prompt,
                    user_prompt=usr_strict,
                    json_schema=schema,
                )
                total_cost += res_g.cost_usd
                _save_raw_payload(raw_dir, scan.scan_page, raw_tag, res_g, strict_prov)
                if res_g.parsed_json:
                    g_tbl, g_pp = validate_and_coerce_extraction(res_g.parsed_json, schema)
                    rep_g = reconcile_table(g_tbl)
                    if tier1_parse_failed or _is_better_table(g_tbl, rep_g, best_table, best_rep):
                        best_table = g_tbl
                        best_rep = rep_g
                        post_proc.extend(g_pp)
                        active_prov = strict_prov
                        active_result = res_g
    elif escalation_reasons and resolved_backup in ("qwen", "qwen-flash"):
        if not os.environ.get("DASHSCOPE_API_KEY"):
            logger.warning(
                "Skipping Tier-2 %s escalation on n%04d: DASHSCOPE_API_KEY is not set.",
                resolved_backup,
                scan.scan_page,
            )
            post_proc.append({"rule": "backup_skipped_missing_key", "backup": resolved_backup})
        else:
            is_qflash = resolved_backup == "qwen-flash"
            tiers_used.append("tier2_qwen38_flash" if is_qflash else "tier2_qwen4_max_nothink")
            q_cls = QwenFlashClient if is_qflash else QwenMaxClient
            with q_cls() as qwen:
                res_q = qwen.extract_image(
                    image_path=scan.local_path,
                    system_prompt=sys_prompt,
                    user_prompt=usr_json,
                )
                total_cost += res_q.cost_usd
                _save_raw_payload(
                    raw_dir,
                    scan.scan_page,
                    "tier2_qwen_flash" if is_qflash else "tier2_qwen",
                    res_q,
                    qwen_prov,
                )
                if res_q.parsed_json:
                    q_tbl, q_pp = validate_and_coerce_extraction(res_q.parsed_json, schema)
                    rep_q = reconcile_table(q_tbl)
                    if tier1_parse_failed or _is_better_table(q_tbl, rep_q, best_table, best_rep):
                        best_table = q_tbl
                        best_rep = rep_q
                        post_proc.extend(q_pp)
                        active_prov = qwen_prov
                        active_result = res_q

    best_table["source_scan_pages"] = [scan.scan_page]
    printed_page = str(best_table.get("printed_page_number") or "")
    clean_sha = sha256_text(json.dumps(best_table, sort_keys=True, ensure_ascii=False))
    healed_coords = sorted(
        [
            [int(r.get("row_index", idx)), int(ci)]
            for idx, r in enumerate(best_table.get("rows") or [])
            for ci in (r.get("healed_cols") or [])
        ]
    )
    if healed_coords:
        best_table["healed_coords"] = healed_coords

    record: dict[str, Any] = {
        "schema_version": "openindica-census-page-v2",
        "ia_id": scan.ia_id,
        "scan_page": scan.scan_page,
        "printed_page": printed_page,
        "source_page_url": scan.source_page_url,
        "image_sha256": scan.image_sha256,
        "dims_px": list(scan.dims_px),
        "image_provenance": scan.to_image_provenance(
            printed_page=printed_page,
            crop=crops_provenance[-1] if crops_provenance else None,
        )
        | {"crops": crops_provenance},
        "extraction_provenance": {
            "pipeline_version": __version__,
            "git_commit": active_prov.get("git_commit"),
            "model": active_result.model,
            "endpoint": active_result.endpoint,
            "prompt_id": active_prov.get("prompt_id"),
            "prompt_sha256": active_prov.get("prompt_sha256"),
            "schema_sha256": active_prov.get("schema_sha256"),
            "params": active_result.params,
            "usage": {
                "input_tokens": active_result.input_tokens,
                "output_tokens": active_result.output_tokens,
                "cached_tokens": active_result.cached_tokens,
                "reasoning_tokens": active_result.reasoning_tokens,
                "latency_s": active_result.latency_s,
            },
            "extracted_at": active_result.extracted_at,
            "raw_output_sha256": active_result.raw_output_sha256,
        },
        "qa": {
            "verification_tier": (
                "unchecked"
                if best_rep.status == "unchecked"
                else (
                    "tier2_validated"
                    if len(tiers_used) > 1 and best_rep.failed == 0
                    else (
                        "tier2_flagged"
                        if len(tiers_used) > 1
                        else ("tier1_validated" if best_rep.failed == 0 else "tier1_flagged")
                    )
                )
            ),
            "status": best_rep.status,
            "escalated_from_tier1": len(tiers_used) > 1,
            "escalation_reason": "; ".join(escalation_reasons) if escalation_reasons else None,
            "post_processing": post_proc,
            "raw_output_sha256": active_result.raw_output_sha256,
            "clean_output_sha256": clean_sha,
            "healed_cells_count": len(healed_coords),
        },
        "tiers_used": tiers_used,
        "cost_usd": round(total_cost, 6),
        "paddle_sidecar_path": str(paddle_sidecar) if paddle_sidecar else None,
        "paddle_witness_notes": paddle_witness_notes,
        "reconciliation": best_rep.to_dict(),
        "confirmed_errata": [],
        "extraction": best_table,
    }
    page_cache_path.parent.mkdir(parents=True, exist_ok=True)
    page_cache_path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def _retry_mismatched_spreads(
    ordered_records: list[dict[str, Any]],
    scans_dir: Path,
    pages_dir: Path,
    raw_dir: Path,
    crops_dir: Path,
    schema: dict[str, Any],
) -> None:
    """Re-extract recto halves with verso skeleton guidance when spread alignment mismatches."""
    sys_prompt = load_prompt("census_system_v2")
    guided_prov = prompt_provenance("census_recto_guided_v1")

    with MuseEmberClient() as ember:
        i = 0
        while i + 1 < len(ordered_records):
            v_rec = ordered_records[i]
            r_rec = ordered_records[i + 1]
            v_ext = v_rec.get("extraction") or {}
            r_ext = r_rec.get("extraction") or {}
            if not can_pair_facing_spread(v_ext, r_ext):
                i += 1
                continue

            # Recover clipped right-edge / gutter columns on verso (e.g. col 27-28) when col numbering jumps
            v_last = _last_printed_col_num(v_ext)
            r_first = _first_printed_col_num(r_ext)
            col_gap = (r_first - v_last) if (v_last is not None and r_first is not None) else 1
            if col_gap > 1 and "tier1b_col_row_tiling" not in (v_rec.get("tiers_used") or []):
                v_scan_page = int(v_rec["scan_page"])
                v_scan_path = scans_dir / f"n{v_scan_page:04d}.jpg"
                if v_scan_path.is_file():
                    p_side = load_paddle_sidecar(paddle_sidecar_path(pages_dir / "paddle", v_scan_page))
                    v_img_prov = v_rec.get("image_provenance") or {}
                    v_dims = v_img_prov.get("dims_px") or [0, 0]
                    v_scan_obj = PageScan(
                        ia_id=v_rec["ia_id"],
                        scan_page=v_scan_page,
                        local_path=v_scan_path,
                        source_page_url=str(
                            v_rec.get("source_page_url")
                            or f"https://archive.org/details/{v_rec['ia_id']}/page/n{v_scan_page}"
                        ),
                        dims_px=(int(v_dims[0]), int(v_dims[1])),
                        image_mode="RGB",
                        image_sha256=str(v_img_prov.get("image_sha256") or ""),
                    )
                    v_crops = (v_rec.get("image_provenance") or {}).setdefault("crops", [])
                    tiled_v, tile_cost = _run_2d_col_row_tiling(
                        scan=v_scan_obj,
                        scans_dir=scans_dir,
                        crops_dir=crops_dir,
                        raw_dir=raw_dir,
                        paddle_blocks=p_side.blocks if p_side else None,
                        n_rows_est=max(len(v_ext.get("rows") or []), 30),
                        ember=ember,
                        sys_prompt=sys_prompt,
                        schema=schema,
                        crops_provenance=v_crops,
                    )
                    v_rec["cost_usd"] = round(float(v_rec.get("cost_usd", 0.0)) + tile_cost, 6)
                    v_rec.setdefault("tiers_used", []).append("tier1b_col_row_tiling")
                    if tiled_v and len(tiled_v.get("columns") or []) > len(v_ext.get("columns") or []):
                        new_last = _last_printed_col_num(tiled_v)
                        if new_last is not None and (r_first - new_last) < col_gap:
                            tiled_v["source_scan_pages"] = [v_scan_page]
                            v_rec["extraction"] = tiled_v
                            v_ext = tiled_v
                            v_rec["reconciliation"] = reconcile_table(tiled_v).to_dict()
                    (pages_dir / f"n{v_scan_page:04d}.json").write_text(
                        json.dumps(v_rec, indent=2, ensure_ascii=False), encoding="utf-8"
                    )

            diag = detect_spread_mismatch_or_merged_rows(v_ext, r_ext)
            if diag is None or "tier1e_verso_guided_recto" in (r_rec.get("tiers_used") or []):
                i += 2
                continue

            r_scan_page = int(r_rec["scan_page"])
            r_scan_path = scans_dir / f"n{r_scan_page:04d}.jpg"
            if not r_scan_path.is_file():
                i += 2
                continue

            hi_path = _ensure_highres_scan(
                r_rec["ia_id"], r_scan_page, scans_dir, r_scan_path
            )
            skeleton = diag["verso_skeleton"]
            n_expected = len(skeleton)
            guided_tbl: dict[str, Any] | None = None
            guided_cost = 0.0

            if n_expected >= 40:
                # Split dense recto into 2 bands, slicing verso skeleton with overlap
                mid = n_expected // 2
                skel_top = skeleton[: min(n_expected, mid + 3)]
                skel_bot = skeleton[max(0, mid - 3) :]
                bands = make_header_stitched_bands(
                    hi_path,
                    n_bands=2,
                    out_dir=crops_dir,
                    crop_id_prefix=f"n{r_scan_page:04d}_guided",
                )
                band_outs: list[dict[str, Any]] = []
                for b_idx, ((b_im, b_spec), sub_skel) in enumerate(zip(bands, (skel_top, skel_bot))):
                    (r_rec.get("image_provenance") or {}).setdefault("crops", []).append(b_spec.to_dict())
                    u_prompt = render_prompt(
                        "census_recto_guided_v1",
                        expected_rows=len(sub_skel),
                        verso_skeleton=json.dumps(sub_skel, ensure_ascii=False),
                    )
                    res_g = ember.extract_pil_image(
                        b_im,
                        system_prompt=sys_prompt,
                        user_prompt=u_prompt,
                        json_schema=schema,
                        schema_name="census_table_v1",
                    )
                    guided_cost += res_g.cost_usd
                    _save_raw_payload(raw_dir, r_scan_page, f"guided_band_{b_idx}", res_g, guided_prov)
                    b_tbl, _ = validate_and_coerce_extraction(res_g.parsed_json, schema)
                    band_outs.append(b_tbl)
                if len(band_outs) == 2 and (band_outs[0].get("rows") or band_outs[1].get("rows")):
                    guided_tbl, _ = validate_and_coerce_extraction(
                        merge_band_tables(band_outs[0], band_outs[1]), schema
                    )
            else:
                u_prompt = render_prompt(
                    "census_recto_guided_v1",
                    expected_rows=n_expected,
                    verso_skeleton=json.dumps(skeleton, ensure_ascii=False),
                )
                res_g = ember.extract_image(
                    image_path=hi_path,
                    system_prompt=sys_prompt,
                    user_prompt=u_prompt,
                    json_schema=schema,
                    schema_name="census_table_v1",
                )
                guided_cost += res_g.cost_usd
                _save_raw_payload(raw_dir, r_scan_page, "guided_recto", res_g, guided_prov)
                if res_g.parsed_json:
                    guided_tbl, _ = validate_and_coerce_extraction(res_g.parsed_json, schema)

            r_rec["cost_usd"] = round(float(r_rec.get("cost_usd", 0.0)) + guided_cost, 6)
            if "tier1e_verso_guided_recto" not in (r_rec.get("tiers_used") or []):
                r_rec.setdefault("tiers_used", []).append("tier1e_verso_guided_recto")

            if guided_tbl is not None:
                g_rows = [r for r in (guided_tbl.get("rows") or []) if r.get("row_type") != "section_header"]
                old_rows = [r for r in (r_ext.get("rows") or []) if r.get("row_type") != "section_header"]
                old_dist = abs(len(old_rows) - n_expected)
                new_dist = abs(len(g_rows) - n_expected)
                old_slash = sum(1 for r in old_rows for c in (r.get("cells") or []) if " / " in str(c))
                new_slash = sum(1 for r in g_rows for c in (r.get("cells") or []) if " / " in str(c))
                old_empty = sum(1 for r in old_rows if all(not str(c).strip() for c in (r.get("cells") or [])))
                new_empty = sum(1 for r in g_rows if all(not str(c).strip() for c in (r.get("cells") or [])))
                old_rep = reconcile_table(r_ext)
                new_rep = reconcile_table(guided_tbl)
                old_pr = old_rep.pass_rate if old_rep.pass_rate is not None else 1.0
                new_pr = new_rep.pass_rate if new_rep.pass_rate is not None else 1.0
                no_degradation = (
                    len(new_rep.width_mismatches) <= len(old_rep.width_mismatches)
                    and new_empty <= old_empty
                    and new_pr >= old_pr - 0.05
                )
                if (
                    (new_dist < old_dist or new_slash < old_slash)
                    and len(guided_tbl.get("columns") or []) > 0
                    and no_degradation
                ):
                    guided_tbl["source_scan_pages"] = [r_scan_page]
                    r_rec["extraction"] = guided_tbl
                    r_rec["reconciliation"] = new_rep.to_dict()

            (pages_dir / f"n{r_scan_page:04d}.json").write_text(
                json.dumps(r_rec, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            i += 2


def _assemble_tables_from_records(
    ordered_records: list[dict[str, Any]],
    *,
    stitch_continuations: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Pair facing spreads and optionally stitch vertical continuations deterministically."""
    assembled: list[dict[str, Any]] = []
    spread_warnings: list[str] = []

    i = 0
    while i < len(ordered_records):
        rec = ordered_records[i]
        ext = rec.get("extraction") or {}
        pclass = str(ext.get("page_class") or "")
        if pclass in _NON_TABLE_CLASSES or not ext.get("rows"):
            i += 1
            continue

        if i + 1 < len(ordered_records):
            nxt_ext = ordered_records[i + 1].get("extraction") or {}
            if can_pair_facing_spread(ext, nxt_ext):
                stitched, warns = stitch_facing_spread(ext, nxt_ext)
                spread_warnings.extend(warns)
                assembled.append(stitched)
                i += 2
                continue

        assembled.append(json.loads(json.dumps(ext)))
        i += 1

    if stitch_continuations:
        assembled = stitch_vertical_continuations(assembled)
    return assembled, spread_warnings


def _build_half_crop_plan(
    *,
    ia_id: str,
    chk: Any,
    rows_by_idx: dict[int, dict[str, Any]],
    cols: list[dict[str, Any]],
    default_sp: int,
    row_sp: int,
    src_ri: int,
    target_stitched_cols: list[int],
    is_recto_target: bool,
    page_rec: dict[str, Any],
    scans_dir: Path,
    pages_dir: Path,
) -> dict[str, Any] | None:
    """Resolve local row/column coordinates and scan path for one half of a check failure."""
    page_ext = page_rec.get("extraction") or {}
    page_rows = page_ext.get("rows") or []
    page_non_sec = [r for r in page_rows if r.get("row_type") != "section_header"]
    page_pos_by_ridx = {
        int(r.get("row_index", i)): pos for pos, (i, r) in enumerate(enumerate(page_non_sec))
    }
    page_rows_by_idx = {int(r.get("row_index", i)): r for i, r in enumerate(page_rows)}
    if src_ri not in page_rows_by_idx:
        return None

    local_cols = page_ext.get("columns") or []
    if len(local_cols) == len(cols):
        local_col_indices = [ci for ci in target_stitched_cols if 0 <= ci < len(local_cols)]
    elif is_recto_target:
        recto_offset = sum(1 for c in cols if c.get("spread_half") != "recto")
        local_col_indices = [
            ci - recto_offset
            for ci in target_stitched_cols
            if 0 <= (ci - recto_offset) < len(local_cols)
        ]
    else:
        local_col_indices = [
            int(cols[ci].get("source_col_index", ci))
            for ci in target_stitched_cols
            if 0 <= int(cols[ci].get("source_col_index", ci)) < len(local_cols)
        ]
    if not local_col_indices:
        return None

    target_local_ridxs = [src_ri]
    if chk.row_indices and len(chk.row_indices) <= 10:
        for c_ri in chk.row_indices:
            cr_obj = rows_by_idx.get(c_ri)
            if not cr_obj:
                continue
            if is_recto_target:
                if (
                    cr_obj.get("recto_source_scan_page") == row_sp
                    and cr_obj.get("recto_source_row_index") is not None
                ):
                    target_local_ridxs.append(int(cr_obj["recto_source_row_index"]))
            elif int(cr_obj.get("source_scan_page") or default_sp) == row_sp:
                target_local_ridxs.append(int(cr_obj.get("source_row_index", c_ri)))
    target_local_ridxs = sorted(set(target_local_ridxs))
    pos_list = sorted({page_pos_by_ridx[ri] for ri in target_local_ridxs if ri in page_pos_by_ridx})
    if not pos_list:
        return None

    scan_path = scans_dir / f"n{row_sp:04d}.jpg"
    if not scan_path.is_file():
        return None
    hi_path = _ensure_highres_scan(ia_id, row_sp, scans_dir, scan_path)
    paddle_res = load_paddle_sidecar(paddle_sidecar_path(pages_dir / "paddle", row_sp))

    return {
        "row_sp": row_sp,
        "src_ri": src_ri,
        "page_rec": page_rec,
        "page_ext": page_ext,
        "page_rows": page_rows,
        "page_non_sec": page_non_sec,
        "page_pos_by_ridx": page_pos_by_ridx,
        "page_rows_by_idx": page_rows_by_idx,
        "local_cols": local_cols,
        "local_col_indices": local_col_indices,
        "target_local_ridxs": target_local_ridxs,
        "pos_list": pos_list,
        "scan_path": scan_path,
        "hi_path": hi_path,
        "paddle_blocks": paddle_res.blocks if paddle_res else None,
        "cache_key": (row_sp, tuple(pos_list), tuple(local_col_indices)),
    }


def _apply_safe_crop_diff_edits(
    plan: dict[str, Any],
    crop_tbl: dict[str, Any],
    crop_rel: str,
) -> tuple[bool, bool, list[tuple[int, int, str]]]:
    """Compare crop values against stored half cells.

    Returns `(agreed_all, has_diffs, pending_edits)` where `pending_edits` is `[(l_ri, lci, val), ...]`.
    """
    local_cols = plan["local_cols"]
    c_map = _map_crop_cols_to_table(
        local_cols,
        crop_tbl.get("columns") or [],
        hint_cols=plan["local_col_indices"],
    )
    if not c_map:
        return False, False, []

    ctx_top = max(0, min(plan["pos_list"]) - 1)
    agreed_all = True
    pending: list[tuple[int, int, str]] = []
    for l_ri in plan["target_local_ridxs"]:
        orig_r = plan["page_rows_by_idx"].get(l_ri)
        if not orig_r:
            continue
        exp_pos = plan["page_pos_by_ridx"].get(l_ri, 0) - ctx_top
        matched = _match_crop_row_to_table_row(
            orig_r, crop_tbl.get("rows") or [], expected_pos=exp_pos, col_map=c_map
        )
        if not matched:
            agreed_all = False
            continue
        orig_cells = orig_r.get("cells") or []
        c_cells = matched.get("cells") or []
        for lci in plan["local_col_indices"]:
            c_idx = c_map.index(lci) if lci in c_map else -1
            if c_idx < 0 or c_idx >= len(c_cells):
                agreed_all = False
                continue
            cv = str(c_cells[c_idx]).strip()
            ov = str(orig_cells[lci]).strip() if lci < len(orig_cells) else ""
            cv_num = parse_census_number(cv).value
            ov_num = parse_census_number(ov).value
            if cv_num is None:
                agreed_all = False
                continue
            if ov_num is None or abs(cv_num - ov_num) > 1e-6:
                pending.append((l_ri, lci, cv))
                agreed_all = False

    return agreed_all, bool(pending), pending


def _commit_healed_edits(
    plan: dict[str, Any],
    edits: list[tuple[int, int, str]],
    crop_rel: str,
    pages_dir: Path,
    *,
    require_strict_reduce: bool = True,
) -> bool:
    """Apply crop-derived OCR slip fixes only if they do not regress page math checks."""
    if not edits:
        return False
    page_rec = plan["page_rec"]
    page_ext = plan["page_ext"]
    base_rep = reconcile_table(page_ext)
    cand_ext = json.loads(json.dumps(page_ext))
    cand_rows = cand_ext.get("rows") or []
    cand_by_idx = {int(r.get("row_index", i)): r for i, r in enumerate(cand_rows)}
    for l_ri, lci, new_val in edits:
        cr = cand_by_idx.get(l_ri)
        if cr and 0 <= lci < len(cr.get("cells") or []):
            cr["cells"][lci] = new_val
    cand_rep = reconcile_table(cand_ext)
    if require_strict_reduce:
        if cand_rep.failed >= base_rep.failed:
            return False
    elif cand_rep.failed > base_rep.failed:
        return False

    page_rows_by_idx = plan["page_rows_by_idx"]
    for l_ri, lci, new_val in edits:
        orig_r = page_rows_by_idx.get(l_ri)
        if orig_r and 0 <= lci < len(orig_r.get("cells") or []):
            orig_r["cells"][lci] = new_val
            _stamp_healed_col(orig_r, lci, crop_rel)

    page_rec["reconciliation"] = reconcile_table(page_ext).to_dict()
    page_ext["healed_coords"] = sorted(
        [
            [int(r.get("row_index", idx)), int(ci)]
            for idx, r in enumerate(plan["page_rows"])
            for ci in (r.get("healed_cols") or [])
        ]
    )
    row_sp = int(plan["row_sp"])
    (pages_dir / f"n{row_sp:04d}.json").write_text(
        json.dumps(page_rec, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return True


def _load_cached_raw_extraction(
    raw_dir: Path,
    scan_page: int,
    tag: str,
    schema: dict[str, Any],
) -> tuple[bool, dict[str, Any] | None, str]:
    """Load a previously saved Stage 1 raw payload if present; returns `(found, coerced_tbl, model)`."""
    path = raw_dir / f"n{scan_page:04d}.{tag}.raw.json"
    if not path.is_file():
        return False, None, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, None, ""
    content = str(data.get("content") or "")
    parsed = extract_json_robust(content) if content.strip() else None
    tbl = None
    if parsed:
        tbl, _ = validate_and_coerce_extraction(parsed, schema)
    return True, tbl, str(data.get("model") or "")


def _errata_col_sig(pos_list: list[int], local_col_indices: list[int]) -> str:
    raw = f"{pos_list}|{local_col_indices}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _verify_errata_with_zoomed_crops(
    ia_id: str,
    ordered_records: list[dict[str, Any]],
    scans_dir: Path,
    pages_dir: Path,
    crops_dir: Path,
    raw_dir: Path,
    schema: dict[str, Any],
    *,
    stitch_continuations: bool = True,
    backup_model: str = "hydrogen",
    workers: int = 4,
    overwrite: bool = False,
) -> None:
    """Two-stage zoomed errata corroboration ($0.001 Ember first -> backup witness only when needed).

    Collision-free raw/crop keys include a hash of `(pos_list, local_col_indices)`. Reuses on-disk
    `stage1/raw/` payloads on resume (preventing double-billing), runs concurrently across `workers`,
    and flushes every modified `pages/nXXXX.json` so `cost_usd` and `crops` are never lost.
    """
    resolved_backup = _resolve_backup_model(backup_model)
    if resolved_backup == "none":
        return

    rec_by_scan = {int(r["scan_page"]): r for r in ordered_records}
    assembled, _ = _assemble_tables_from_records(
        ordered_records, stitch_continuations=stitch_continuations
    )
    sys_prompt = load_prompt("census_system_v2")
    crop_prompt = load_prompt("census_crop_verify_v1")
    crop_prov = prompt_provenance("census_crop_verify_v1")
    has_qwen = bool(os.environ.get("DASHSCOPE_API_KEY"))
    has_gemini = bool(os.environ.get("GEMINI_API_KEY"))

    use_flash = resolved_backup == "flash" and has_gemini
    use_helium = resolved_backup == "helium" and has_gemini
    use_hydrogen = resolved_backup == "hydrogen" and has_gemini
    use_qwen = resolved_backup in ("qwen", "qwen-flash") and has_qwen
    if not (use_flash or use_helium or use_hydrogen or use_qwen):
        logger.warning(
            "Skipping Stage-1 zoomed errata verification for backup=%s: required API key is not set.",
            resolved_backup,
        )
        return

    # Build deduplicated work items up front so Stage A & Stage B can run in parallel cleanly.
    work_items: list[dict[str, Any]] = []
    for tbl_idx, tbl in enumerate(assembled, start=1):
        rep = reconcile_table(tbl)
        if rep.failed == 0:
            continue

        cols = tbl.get("columns") or []
        rows = tbl.get("rows") or []
        rows_by_idx = {int(r.get("row_index", idx)): r for idx, r in enumerate(rows)}
        tbl_scans = tbl.get("source_scan_pages") or []
        default_sp = int(tbl_scans[0]) if tbl_scans else int(ordered_records[0]["scan_page"])
        table_id = f"{ia_id}_t{tbl_idx:03d}_n{default_sp:04d}"

        inspected_checks: set[tuple[str, int, tuple[int, ...]]] = set()
        for chk in rep.checks:
            if chk.status != "fail" or chk.row_index is None:
                continue
            r_obj = rows_by_idx.get(chk.row_index)
            if r_obj is None:
                continue

            chk_sig = (chk.rule, int(chk.row_index), tuple(chk.col_indices))
            if chk_sig in inspected_checks:
                continue
            inspected_checks.add(chk_sig)

            verso_sp = int(r_obj.get("source_scan_page") or default_sp)
            verso_ri = int(r_obj.get("source_row_index", chk.row_index))
            recto_sp_raw = r_obj.get("recto_source_scan_page")
            recto_ri_raw = r_obj.get("recto_source_row_index")
            recto_sp = int(recto_sp_raw) if recto_sp_raw is not None else None
            recto_ri = int(recto_ri_raw) if recto_ri_raw is not None else None

            half_targets: list[tuple[int, int, list[int], bool]] = []
            verso_cols = [
                ci
                for ci in chk.col_indices
                if 0 <= ci < len(cols) and cols[ci].get("spread_half") != "recto"
            ]
            recto_cols = [
                ci
                for ci in chk.col_indices
                if 0 <= ci < len(cols) and cols[ci].get("spread_half") == "recto"
            ]
            if verso_cols:
                half_targets.append((verso_sp, verso_ri, verso_cols, False))
            if recto_cols and recto_sp is not None and recto_ri is not None:
                half_targets.append((recto_sp, recto_ri, recto_cols, True))
            if not half_targets:
                half_targets.append((verso_sp, verso_ri, list(chk.col_indices), False))

            plans: list[dict[str, Any]] = []
            missing_plan = False
            for r_sp, s_ri, t_cols, is_r in half_targets:
                prec = rec_by_scan.get(r_sp)
                if prec is None:
                    missing_plan = True
                    break
                pl = _build_half_crop_plan(
                    ia_id=ia_id,
                    chk=chk,
                    rows_by_idx=rows_by_idx,
                    cols=cols,
                    default_sp=default_sp,
                    row_sp=r_sp,
                    src_ri=s_ri,
                    target_stitched_cols=t_cols,
                    is_recto_target=is_r,
                    page_rec=prec,
                    scans_dir=scans_dir,
                    pages_dir=pages_dir,
                )
                if pl is None:
                    missing_plan = True
                    break
                pl["col_sig"] = _errata_col_sig(pl["pos_list"], pl["local_col_indices"])
                plans.append(pl)
            if missing_plan or not plans:
                continue

            work_items.append(
                {
                    "table_id": table_id,
                    "cols": cols,
                    "chk": chk,
                    "r_obj": r_obj,
                    "half_targets": half_targets,
                    "plans": plans,
                }
            )

    if not work_items:
        return

    ember_cache: dict[tuple[Any, ...], tuple[Any, CropSpec, dict[str, Any] | None, str]] = {}
    ind_cache: dict[tuple[Any, ...], tuple[dict[str, Any] | None, str]] = {}
    meta_lock = threading.Lock()
    key_locks: dict[tuple[Any, ...], threading.Lock] = {}
    page_locks: dict[int, threading.Lock] = {}
    dirty_pages: set[int] = set()

    def _get_key_lock(ckey: tuple[Any, ...]) -> threading.Lock:
        with meta_lock:
            lk = key_locks.get(ckey)
            if lk is None:
                lk = threading.Lock()
                key_locks[ckey] = lk
            return lk

    def _get_page_lock(sp: int) -> threading.Lock:
        with meta_lock:
            lk = page_locks.get(sp)
            if lk is None:
                lk = threading.Lock()
                page_locks[sp] = lk
            return lk

    def _mark_dirty(sp: int) -> None:
        with meta_lock:
            dirty_pages.add(sp)

    def _append_crop_once(prec: dict[str, Any], spec_dict: dict[str, Any]) -> None:
        crops_list = (prec.get("image_provenance") or {}).setdefault("crops", [])
        cid = spec_dict.get("crop_id")
        csha = spec_dict.get("crop_image_sha256")
        if not any(c.get("crop_id") == cid and c.get("crop_image_sha256") == csha for c in crops_list):
            crops_list.append(spec_dict)

    with MuseEmberClient() as ember:
        qwen = (
            (QwenFlashClient() if resolved_backup == "qwen-flash" else QwenMaxClient())
            if use_qwen
            else None
        )
        gemini: GeminiHydrogenClient | None = None
        if use_flash:
            gemini = GeminiFlashClient(thinking_level="low")
        elif use_helium:
            gemini = GeminiHeliumClient(thinking_level="minimal")
        elif use_hydrogen:
            gemini = GeminiHydrogenClient(thinking_level="low")

        def _process_item(item: dict[str, Any]) -> None:
            table_id: str = item["table_id"]
            cols: list[dict[str, Any]] = item["cols"]
            chk = item["chk"]
            r_obj: dict[str, Any] = item["r_obj"]
            half_targets = item["half_targets"]
            plans: list[dict[str, Any]] = item["plans"]

            # Stage A: Fast Ember zoomed crop across all participating halves ($0.001)
            ember_evals: list[
                tuple[dict[str, Any], CropSpec, dict[str, Any], str, bool, list[tuple[int, int, str]]]
            ] = []
            healed_in_stage_a = False
            all_ember_agreed = True

            for pl in plans:
                ckey = pl["cache_key"]
                r_sp = int(pl["row_sp"])
                s_ri = int(pl["src_ri"])
                col_sig = str(pl["col_sig"])
                prec = pl["page_rec"]
                e_tag = f"errata_e_{s_ri}_{col_sig}"

                with _get_key_lock(("e", ckey)):
                    if ckey in ember_cache:
                        crop_im, spec, e_tbl, e_model = ember_cache[ckey]
                    else:
                        crop_im, spec = crop_row_band(
                            pl["hi_path"],
                            row_indices=pl["pos_list"],
                            total_rows=max(1, len(pl["page_non_sec"])),
                            paddle_blocks=pl["paddle_blocks"],
                            upscale=1.0 if pl["hi_path"] != pl["scan_path"] else 2.0,
                            sharpen=True,
                            col_indices=pl["local_col_indices"],
                            total_cols=max(1, len(pl["local_cols"])),
                            context_rows=1,
                            out_dir=crops_dir,
                            crop_id_prefix=f"n{r_sp:04d}_errata_{chk.rule}_r{s_ri}_{col_sig}",
                        )
                        found_disk, cached_tbl, cached_model = (
                            (False, None, "")
                            if overwrite
                            else _load_cached_raw_extraction(raw_dir, r_sp, e_tag, schema)
                        )
                        if found_disk:
                            e_tbl = cached_tbl
                            e_model = cached_model or ember.model
                        else:
                            res_e = ember.extract_pil_image(
                                crop_im,
                                system_prompt=sys_prompt,
                                user_prompt=crop_prompt,
                                json_schema=schema,
                                schema_name="census_table_v1",
                            )
                            _save_raw_payload(raw_dir, r_sp, e_tag, res_e, crop_prov)
                            with _get_page_lock(r_sp):
                                _append_crop_once(prec, spec.to_dict())
                                prec["cost_usd"] = round(
                                    float(prec.get("cost_usd", 0.0)) + res_e.cost_usd, 6
                                )
                            _mark_dirty(r_sp)
                            e_tbl = None
                            if res_e.parsed_json:
                                e_tbl, _ = validate_and_coerce_extraction(res_e.parsed_json, schema)
                            e_model = res_e.model
                        ember_cache[ckey] = (crop_im, spec, e_tbl, e_model)

                if e_tbl is None:
                    all_ember_agreed = False
                    break

                with _get_page_lock(r_sp):
                    agreed_orig, has_diffs, pending = _apply_safe_crop_diff_edits(
                        pl, e_tbl, spec.crop_image_path
                    )
                    if has_diffs:
                        is_single_half = len(plans) == 1
                        if _commit_healed_edits(
                            pl,
                            pending,
                            spec.crop_image_path,
                            pages_dir,
                            require_strict_reduce=is_single_half,
                        ):
                            _mark_dirty(r_sp)
                            healed_in_stage_a = True
                            all_ember_agreed = False
                            break
                if not agreed_orig:
                    all_ember_agreed = False
                ember_evals.append((pl, spec, e_tbl, e_model, agreed_orig, pending))

            if healed_in_stage_a or not all_ember_agreed or len(ember_evals) != len(plans):
                return

            # Stage B: Independent witness (Helium / Hydrogen / Qwen) ONLY when ALL halves confirmed anomaly
            ind_agreed_all = True
            ind_model_name = ""
            for pl, spec, _e_tbl, _, _, _ in ember_evals:
                ckey = pl["cache_key"]
                r_sp = int(pl["row_sp"])
                s_ri = int(pl["src_ri"])
                col_sig = str(pl["col_sig"])
                prec = pl["page_rec"]
                crop_im = ember_cache[ckey][0]
                ind_tag = f"errata_ind_{s_ri}_{col_sig}"

                with _get_key_lock(("ind", ckey)):
                    if ckey in ind_cache:
                        i_tbl, ind_model_name = ind_cache[ckey]
                    else:
                        found_disk, cached_tbl, cached_model = (
                            (False, None, "")
                            if overwrite
                            else _load_cached_raw_extraction(raw_dir, r_sp, ind_tag, schema)
                        )
                        if found_disk:
                            i_tbl = cached_tbl
                            ind_model_name = cached_model or (
                                qwen.model if qwen is not None else (gemini.model if gemini is not None else resolved_backup)
                            )
                        else:
                            if qwen is not None:
                                res_ind = qwen.extract_pil_image(
                                    crop_im, system_prompt=sys_prompt, user_prompt=crop_prompt
                                )
                            else:
                                assert gemini is not None
                                res_ind = gemini.extract_pil_image(
                                    crop_im,
                                    system_prompt=sys_prompt,
                                    user_prompt=crop_prompt,
                                    json_schema=schema,
                                )
                            _save_raw_payload(raw_dir, r_sp, ind_tag, res_ind, crop_prov)
                            with _get_page_lock(r_sp):
                                prec["cost_usd"] = round(
                                    float(prec.get("cost_usd", 0.0)) + res_ind.cost_usd, 6
                                )
                            _mark_dirty(r_sp)
                            i_tbl = None
                            if res_ind.parsed_json:
                                i_tbl, _ = validate_and_coerce_extraction(res_ind.parsed_json, schema)
                            ind_model_name = res_ind.model
                        ind_cache[ckey] = (i_tbl, ind_model_name)

                if i_tbl is None:
                    ind_agreed_all = False
                    break

                with _get_page_lock(r_sp):
                    agreed_i, _, _ = _apply_safe_crop_diff_edits(
                        pl, i_tbl, spec.crop_image_path
                    )
                if not agreed_i:
                    ind_agreed_all = False
                    break

            if not ind_agreed_all:
                return

            # Both independent zoomed witnesses confirmed ALL halves -> emit 1 authoritative erratum
            primary_pl, primary_spec, _, e_model_name, _, _ = ember_evals[0]
            if chk.col_indices and len(ember_evals) > 1:
                c0 = chk.col_indices[0]
                want_recto = 0 <= c0 < len(cols) and cols[c0].get("spread_half") == "recto"
                for idx_e, (e_pl, e_spec, _, em, _, _) in enumerate(ember_evals):
                    if bool(half_targets[idx_e][3]) == want_recto:
                        primary_pl, primary_spec, e_model_name = e_pl, e_spec, em
                        break

            p_sp = int(primary_pl["row_sp"])
            p_ri = int(primary_pl["src_ri"])
            p_rec = primary_pl["page_rec"]
            p_ext = primary_pl["page_ext"]

            err_row = _format_erratum_row_label(r_obj, chk.row_label)
            col_hdr = _format_erratum_col_header(cols, chk.col_indices)
            err_entry = {
                "table_id": table_id,
                "scan_page": p_sp,
                "printed_page": str(
                    r_obj.get("printed_page") or p_ext.get("printed_page_number") or ""
                ),
                "row_index": chk.row_index,
                "source_row_index": p_ri,
                "row_label": err_row,
                "col_indices": list(chk.col_indices),
                "column_header": col_hdr,
                "rule": chk.rule,
                "printed_value": chk.printed,
                "expected_value": chk.computed,
                "diff": chk.diff,
                "classification": "confirmed_source_print_error",
                "evidence": (
                    f"Zoomed 2x crop corroborated by {e_model_name} and {ind_model_name}: "
                    f"printed={chk.printed}, {chk.rule} computed={chk.computed}."
                ),
                "crop_image_relpath": primary_spec.crop_image_path or "",
                "crop_sha256": primary_spec.crop_image_sha256,
                "source_page_url": str(
                    p_rec.get("source_page_url")
                    or f"https://archive.org/details/{ia_id}/page/n{p_sp}"
                ),
            }
            with _get_page_lock(p_sp):
                existing_errs = p_rec.setdefault("confirmed_errata", [])
                err_sig = (p_sp, p_ri, chk.rule, tuple(chk.col_indices))
                if not any(
                    (
                        int(e.get("scan_page", -1)),
                        int(e.get("source_row_index", e.get("row_index", -1))),
                        e.get("rule"),
                        tuple(e.get("col_indices") or []),
                    )
                    == err_sig
                    for e in existing_errs
                ):
                    existing_errs.append(err_entry)
                    if "tier2_zoomed_errata_proof" not in (p_rec.get("tiers_used") or []):
                        p_rec.setdefault("tiers_used", []).append("tier2_zoomed_errata_proof")
                    _mark_dirty(p_sp)

        try:
            max_w = max(1, workers)
            if max_w == 1 or len(work_items) <= 1:
                for it in work_items:
                    _process_item(it)
            else:
                with ThreadPoolExecutor(max_workers=max_w) as ex:
                    futs = [ex.submit(_process_item, it) for it in work_items]
                    for fut in as_completed(futs):
                        fut.result()
        finally:
            # Always persist all modified pages (cost_usd, crops, healed cells, confirmed_errata)
            for sp in sorted(dirty_pages):
                prec = rec_by_scan.get(sp)
                if prec is not None:
                    with _get_page_lock(sp):
                        (pages_dir / f"n{sp:04d}.json").write_text(
                            json.dumps(prec, indent=2, ensure_ascii=False), encoding="utf-8"
                        )
            if qwen is not None:
                qwen.__exit__(None, None, None)
            if gemini is not None:
                gemini.__exit__(None, None, None)


def extract_volume(
    ia_id: str,
    start_page: int,
    end_page: int,
    out_dir: Path,
    workers: int = 4,
    enable_band_split: bool = True,
    enable_qwen_escalation: bool = True,
    backup_model: str | None = None,
    enable_paddle: bool = True,
    enable_gutter_recovery: bool = True,
    enable_surgical_row_crops: bool = True,
    stitch_continuations: bool = True,
    overwrite: bool = False,
    pdf_path: Path | None = None,
    source_url: str | None = None,
) -> list[dict[str, Any]]:
    """Stage 1: Resumable extraction with immutable raw logs, tiling, gutter recovery, and errata proof."""
    resolved_backup = _resolve_backup_model(backup_model, enable_qwen_escalation)
    schema = load_schema(SCHEMA_PATH)
    scans_dir = out_dir / "scans"
    pages_dir = out_dir / "pages"
    paddle_dir = pages_dir / "paddle"
    raw_dir = out_dir / "stage1" / "raw"
    crops_dir = out_dir / "stage1" / "crops"
    for d in (scans_dir, pages_dir, paddle_dir, raw_dir, crops_dir):
        d.mkdir(parents=True, exist_ok=True)

    meta_cache = out_dir / "volume_metadata.json"
    scandata_cache = out_dir / "scandata.json"
    page_scans: list[PageScan] = []
    if pdf_path is not None:
        from openindica_census.pdf_client import LocalPDFClient

        pdf_client = LocalPDFClient(pdf_path, doc_id=ia_id, source_url=source_url)
        if overwrite or not meta_cache.exists():
            vmeta = pdf_client.build_volume_custodial_metadata()
            meta_cache.write_text(json.dumps(vmeta, indent=2, ensure_ascii=False), encoding="utf-8")
        for p in range(start_page, end_page + 1):
            page_scans.append(pdf_client.render_page_image(scan_page=p, dest_dir=scans_dir, width=2000))
    else:
        with IAClient() as ia:
            if overwrite or not meta_cache.exists():
                try:
                    vmeta = ia.fetch_volume_custodial_metadata(ia_id)
                    meta_cache.write_text(json.dumps(vmeta, indent=2, ensure_ascii=False), encoding="utf-8")
                except (httpx.HTTPError, OSError, ValueError):
                    pass
            if overwrite or not scandata_cache.exists():
                try:
                    sdata = ia.get_scandata(ia_id)
                    scandata_cache.write_text(json.dumps(sdata, indent=2, ensure_ascii=False), encoding="utf-8")
                except (httpx.HTTPError, OSError, ValueError):
                    pass
            for p in range(start_page, end_page + 1):
                page_scans.append(ia.fetch_page_image(ia_id=ia_id, scan_page=p, dest_dir=scans_dir, width=2000))

    page_records: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {
            ex.submit(
                _process_single_page,
                scan,
                pages_dir / f"n{scan.scan_page:04d}.json",
                scans_dir,
                raw_dir,
                crops_dir,
                paddle_dir,
                schema,
                enable_band_split=enable_band_split,
                enable_qwen_escalation=enable_qwen_escalation,
                backup_model=resolved_backup,
                enable_paddle=enable_paddle,
                enable_gutter_recovery=enable_gutter_recovery,
                enable_surgical_row_crops=enable_surgical_row_crops,
                overwrite=overwrite,
            ): scan.scan_page
            for scan in page_scans
        }
        for fut in as_completed(futs):
            rec = fut.result()
            page_records[int(rec["scan_page"])] = rec

    ordered_records = [page_records[p] for p in sorted(page_records)]
    _retry_mismatched_spreads(
        ordered_records,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        raw_dir=raw_dir,
        crops_dir=crops_dir,
        schema=schema,
    )
    _verify_errata_with_zoomed_crops(
        ia_id=ia_id,
        ordered_records=ordered_records,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        crops_dir=crops_dir,
        raw_dir=raw_dir,
        schema=schema,
        stitch_continuations=stitch_continuations,
        backup_model=resolved_backup,
        workers=workers,
        overwrite=overwrite,
    )
    return ordered_records


def _load_stage1_records(
    pages_dir: Path,
    start_page: int | None = None,
    end_page: int | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for p in sorted(pages_dir.glob("n*.json")):
        rec = json.loads(p.read_text(encoding="utf-8"))
        sp = int(rec.get("scan_page", 0))
        if start_page is not None and sp < start_page:
            continue
        if end_page is not None and sp > end_page:
            continue
        records.append(rec)
    records.sort(key=lambda r: int(r.get("scan_page", 0)))
    return records


def _remap_errata_to_assembled_tables(
    raw_errata: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    ia_id: str,
    start_scan: int,
) -> list[dict[str, Any]]:
    """Map Stage 1 per-page errata onto stitched `table_id` and post-stitch `row_index`."""
    # Build (scan_page, source_row_index) -> (table_id, post_row_index, row_dict, cols)
    by_scan_src: dict[tuple[int, int], tuple[str, int, dict[str, Any], list[dict[str, Any]]]] = {}
    by_scan_label: dict[tuple[int, str], tuple[str, int, dict[str, Any], list[dict[str, Any]]]] = {}
    table_meta_by_scan: dict[int, tuple[str, list[dict[str, Any]]]] = {}
    failed_checks_by_tid: dict[str, set[tuple[int | None, str, tuple[int, ...]]]] = {}

    for idx, tbl in enumerate(assembled_tables, start=1):
        scans = tbl.get("source_scan_pages") or []
        p_first = int(scans[0]) if scans else start_scan
        tid = str(tbl.get("table_id") or f"{ia_id}_t{idx:03d}_n{p_first:04d}")
        cols = tbl.get("columns") or []
        rep_tbl = reconcile_table(tbl)
        failed_checks_by_tid[tid] = {
            (chk.row_index, str(chk.rule), tuple(int(c) for c in (chk.col_indices or [])))
            for chk in rep_tbl.checks
            if chk.status == "fail"
        }
        for sp in scans:
            table_meta_by_scan[int(sp)] = (tid, cols)
        for r_pos, r in enumerate(tbl.get("rows") or []):
            r_idx = int(r.get("row_index", r_pos))
            r_sp = int(r.get("source_scan_page") or p_first)
            src_ri = int(r.get("source_row_index", r_idx))
            by_scan_src[(r_sp, src_ri)] = (tid, r_idx, r, cols)
            norm_lbl = normalize_row_label(str(r.get("row_label") or ""))
            if norm_lbl:
                by_scan_label.setdefault((r_sp, norm_lbl), (tid, r_idx, r, cols))
            if r.get("recto_source_scan_page") is not None:
                recto_sp = int(r["recto_source_scan_page"])
                recto_ri = int(
                    r["recto_source_row_index"]
                    if r.get("recto_source_row_index") is not None
                    else src_ri
                )
                by_scan_src.setdefault((recto_sp, recto_ri), (tid, r_idx, r, cols))
                if norm_lbl:
                    by_scan_label.setdefault((recto_sp, norm_lbl), (tid, r_idx, r, cols))

    remapped: list[dict[str, Any]] = []
    for raw_e in raw_errata:
        e = dict(raw_e)
        sp_raw = e.get("scan_page")
        if sp_raw in (None, "") and e.get("table_id"):
            import re

            m = re.search(r"_n(\d+)$", str(e["table_id"]))
            if m:
                sp_raw = int(m.group(1))
        sp_int = int(sp_raw) if sp_raw not in (None, "") else None
        src_ri_raw = e.get("source_row_index", e.get("row_index"))
        src_ri_int = int(src_ri_raw) if src_ri_raw not in (None, "") else None

        match = None
        if sp_int is not None and src_ri_int is not None:
            match = by_scan_src.get((sp_int, src_ri_int))
        if match is None and sp_int is not None and e.get("row_label"):
            match = by_scan_label.get((sp_int, normalize_row_label(str(e["row_label"]))))

        if match is not None:
            tid, post_ri, r_obj, cols = match
            e["table_id"] = tid
            e["row_index"] = post_ri
            e["row_label"] = _format_erratum_row_label(r_obj, str(e.get("row_label") or ""))
            if not e.get("column_header") and e.get("col_indices"):
                e["column_header"] = _format_erratum_col_header(cols, list(e["col_indices"]))
        elif sp_int is not None and sp_int in table_meta_by_scan:
            tid, _ = table_meta_by_scan[sp_int]
            e["table_id"] = tid

        e_tid = str(e.get("table_id") or "")
        e_ri = int(e["row_index"]) if e.get("row_index") not in (None, "") else None
        e_rule = str(e.get("rule") or "")
        raw_ci = e.get("col_indices")
        if isinstance(raw_ci, (list, tuple)):
            e_cols = tuple(int(c) for c in raw_ci)
        else:
            e_cols = ()
        if (
            e_tid in failed_checks_by_tid
            and e_ri is not None
            and e_rule
            and e_cols
            and (e_ri, e_rule, e_cols) not in failed_checks_by_tid[e_tid]
        ):
            # Prune stale Stage-1 errata that no longer fail post-stitch reconciliation (or were healed)
            continue
        remapped.append(e)
    return remapped


def assemble_volume(
    ia_id: str,
    out_dir: Path,
    *,
    start_page: int | None = None,
    end_page: int | None = None,
    stitch_continuations: bool = True,
    volume_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stage 2 ($0 API cost): deterministic validation, stitching, reconciliation & scholarly export."""
    schema = load_schema(SCHEMA_PATH)
    pages_dir = out_dir / "pages"
    scans_dir = out_dir / "scans"
    tables_out = out_dir / "release"
    tables_out.mkdir(parents=True, exist_ok=True)

    meta_file = out_dir / "volume_metadata.json"
    if volume_meta is None and meta_file.is_file():
        volume_meta = json.loads(meta_file.read_text(encoding="utf-8"))

    raw_records = _load_stage1_records(pages_dir, start_page=start_page, end_page=end_page)
    if not raw_records:
        raise FileNotFoundError(f"No Stage 1 page checkpoints found under {pages_dir}")

    # Normalize/coerce every record in memory (without mutating Stage 1 immutable checkpoints)
    normalized_records: list[dict[str, Any]] = []
    for rec in raw_records:
        rec_copy = json.loads(json.dumps(rec))
        ext_coerced, pp_log = validate_and_coerce_extraction(rec_copy.get("extraction"), schema)
        if rec_copy.get("extraction", {}).get("source_scan_pages"):
            ext_coerced["source_scan_pages"] = list(rec_copy["extraction"]["source_scan_pages"])
        else:
            ext_coerced["source_scan_pages"] = [int(rec_copy["scan_page"])]
        if rec_copy.get("extraction", {}).get("healed_coords"):
            ext_coerced["healed_coords"] = list(rec_copy["extraction"]["healed_coords"])
        # Preserve per-row healed_cols / crop_provenance_ref / pre_heal_cells if present
        old_rows = (rec_copy.get("extraction") or {}).get("rows") or []
        for idx, new_r in enumerate(ext_coerced.get("rows") or []):
            if idx < len(old_rows):
                if old_rows[idx].get("healed_cols"):
                    new_r["healed_cols"] = list(old_rows[idx]["healed_cols"])
                if old_rows[idx].get("crop_provenance_ref"):
                    new_r["crop_provenance_ref"] = old_rows[idx]["crop_provenance_ref"]
                if old_rows[idx].get("pre_heal_cells"):
                    new_r["pre_heal_cells"] = dict(old_rows[idx]["pre_heal_cells"])

        rec_copy["extraction"] = ext_coerced
        rep = reconcile_table(ext_coerced)
        rec_copy["reconciliation"] = rep.to_dict()
        qa = dict(rec_copy.get("qa") or {})
        qa["post_processing"] = list(qa.get("post_processing") or []) + pp_log
        qa["clean_output_sha256"] = sha256_text(
            json.dumps(ext_coerced, sort_keys=True, ensure_ascii=False)
        )
        rec_copy["qa"] = qa
        normalized_records.append(rec_copy)

    assembled_tables, spread_warnings = _assemble_tables_from_records(
        normalized_records,
        stitch_continuations=stitch_continuations,
    )
    from openindica_census.paddle_corpus import heal_tables_with_2d_paddle_witness

    paddle_sidecars_dir = (pages_dir / "paddle") if (pages_dir / "paddle").is_dir() else None
    paddle_2d_healed = heal_tables_with_2d_paddle_witness(assembled_tables, paddle_sidecars_dir)
    page_continuity_warnings = check_printed_page_continuity(normalized_records)
    cross_table_checks = reconcile_cross_tables(assembled_tables)

    start_scan = int(normalized_records[0]["scan_page"])
    raw_errata: list[dict[str, Any]] = []
    for rec in normalized_records:
        raw_errata.extend(rec.get("confirmed_errata") or [])
    remapped_errata = _remap_errata_to_assembled_tables(
        raw_errata, assembled_tables, ia_id=ia_id, start_scan=start_scan
    )

    from openindica_census.prompts import get_git_commit

    return export_volume_release(
        ia_id=ia_id,
        ordered_records=normalized_records,
        assembled_tables=assembled_tables,
        out_dir=tables_out,
        volume_meta=volume_meta,
        spread_warnings=spread_warnings,
        errata=remapped_errata,
        scans_dir=scans_dir if scans_dir.is_dir() else None,
        paddle_dir=paddle_sidecars_dir,
        pipeline_version=__version__,
        git_commit=get_git_commit(),
        cross_table_checks=cross_table_checks,
        page_continuity_warnings=page_continuity_warnings,
        paddle_2d_healed=paddle_2d_healed,
        reconcile_fn=reconcile_table,
    )


def run_volume(
    ia_id: str,
    start_page: int,
    end_page: int,
    out_dir: Path,
    workers: int = 4,
    enable_band_split: bool = True,
    enable_qwen_escalation: bool = True,
    backup_model: str | None = None,
    stitch_continuations: bool = True,
    enable_paddle: bool = True,
    enable_gutter_recovery: bool = True,
    enable_surgical_row_crops: bool = True,
    stage2_only: bool = False,
    overwrite: bool = False,
    pdf_path: Path | None = None,
    source_url: str | None = None,
) -> dict[str, Any]:
    """Run Stage 1 extraction (unless `stage2_only=True`) followed by Stage 2 scholarly export."""
    if not stage2_only:
        extract_volume(
            ia_id=ia_id,
            start_page=start_page,
            end_page=end_page,
            out_dir=out_dir,
            workers=workers,
            enable_band_split=enable_band_split,
            enable_qwen_escalation=enable_qwen_escalation,
            backup_model=backup_model,
            enable_paddle=enable_paddle,
            enable_gutter_recovery=enable_gutter_recovery,
            enable_surgical_row_crops=enable_surgical_row_crops,
            stitch_continuations=stitch_continuations,
            overwrite=overwrite,
            pdf_path=pdf_path,
            source_url=source_url,
        )
    return assemble_volume(
        ia_id=ia_id,
        out_dir=out_dir,
        start_page=start_page,
        end_page=end_page,
        stitch_continuations=stitch_continuations,
    )
