"""Resumable, Ember-first tiered volume digitization and mathematical reconciliation pipeline."""

from __future__ import annotations

import csv
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from openindica_census.export import export_table_bundle
from openindica_census.ia_client import IAClient, PageScan
from openindica_census.llm_clients import ExtractionResult, MuseEmberClient, QwenMaxClient
from openindica_census.reconcile import reconcile_table
from openindica_census.stitch import stitch_facing_spread, stitch_vertical_continuations

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "census_table_v1.json"

SYSTEM_PROMPT = """You are an archival statistical transcription engine for the Historical Census of India.
Rules (NON-NEGOTIABLE):
1. Transcribe every number, label, and spelling EXACTLY as printed (diplomatic fidelity). NEVER silently fix original 19th-century print errors or modernize place names.
2. If any digit or word is obscured by an ink blot, tear, or fade, write "[illegible]" — NEVER guess.
3. Preserve Victorian raised mid-dot decimals as printed (e.g. "4·88") and preserve nil/blank dotted leaders as ".." or "......".
4. Every non-section row's `cells` array MUST have the exact same length as `columns` (data columns only; row labels go in `row_label` and `group_path`).
5. Capture hierarchical column headers in `header_path` from outermost super-header to innermost sub-header.
6. Capture hierarchical row grouping (vertical margin labels, curly-brace parents, bold section headers) in `group_path`.
7. Set `is_facing_spread_half` to "verso_left" if this is the left half of a two-page table (title cut off or columns continue on the next page), "recto_right" if it is the right half (especially if row labels are absent or columns continue from the left page), or "none" for standalone tables/prose.
8. If the page is a blank page or library barcode/accession slip, set `page_class` to "blank_or_library_slip" with empty `columns` and `rows`."""

USER_PROMPT_STRICT = (
    "Extract this scanned Census of India page into the strict JSON schema. "
    "Include EVERY data row, subtotal row, and total row verbatim."
)

USER_PROMPT_QWEN = (
    "Extract this scanned Census of India page into VALID JSON ONLY (no markdown fences) "
    'matching: {"page_class": "...", "printed_page_number": "...", "table_title": "...", '
    '"is_facing_spread_half": "none|verso_left|recto_right", '
    '"columns": [{"col_index": 0, "printed_col_num": "", "header_path": ["..."]}], '
    '"rows": [{"row_index": 0, "row_type": "data|subtotal|total|grand_total|section_header", '
    '"group_path": ["..."], "row_label": "...", "cells": ["..."]}], '
    '"footnotes": ["..."]}. Include EVERY row verbatim.'
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_confirmed_print_errors(
    table_id: str,
    ember_table: dict[str, Any],
    qwen_table: dict[str, Any],
    source_url: str,
) -> list[dict[str, Any]]:
    """When two independent models agree on a cell that still fails math, flag as source_print_error."""
    rep_e = reconcile_table(ember_table)
    rep_q = reconcile_table(qwen_table)
    errata: list[dict[str, Any]] = []

    q_fail_sigs = {
        (c.rule, c.row_label.strip().lower(), round(c.printed or 0.0, 4), round(c.computed or 0.0, 4))
        for c in rep_q.checks
        if c.status == "fail"
    }
    cols = ember_table.get("columns") or []
    for c in rep_e.checks:
        if c.status != "fail":
            continue
        sig = (c.rule, c.row_label.strip().lower(), round(c.printed or 0.0, 4), round(c.computed or 0.0, 4))
        if sig in q_fail_sigs:
            col_hdr = (
                " > ".join(cols[c.col_indices[-1]].get("header_path") or [])
                if c.col_indices and c.col_indices[-1] < len(cols)
                else str(c.col_indices)
            )
            errata.append(
                {
                    "table_id": table_id,
                    "row_label": c.row_label,
                    "column_header": col_hdr,
                    "printed_value": c.printed,
                    "expected_value": c.computed,
                    "diff": c.diff,
                    "classification": "confirmed_source_print_error",
                    "evidence": f"Both muse-ember-1.1 and qwen4-max agreed on printed={c.printed} while {c.rule} computed={c.computed}.",
                    "source_page_url": source_url,
                }
            )
    return errata


def _process_single_page(
    scan: PageScan,
    page_cache_path: Path,
    schema: dict[str, Any],
    enable_band_split: bool = True,
    enable_qwen_escalation: bool = True,
) -> dict[str, Any]:
    """Extract, reconcile, band-split if needed, and surgically escalate a single page (resumable)."""
    if page_cache_path.exists():
        return json.loads(page_cache_path.read_text(encoding="utf-8"))

    total_cost = 0.0
    tiers_used: list[str] = ["tier1_ember"]
    confirmed_errata: list[dict[str, Any]] = []

    with MuseEmberClient() as ember:
        res: ExtractionResult = ember.extract_image(
            image_path=scan.local_path,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=USER_PROMPT_STRICT,
            json_schema=schema,
            schema_name="census_table_v1",
            detail="high",
            reasoning_effort="minimal",
        )
        total_cost += res.cost_usd
        best_table = res.parsed_json or {"page_class": "prose_only", "columns": [], "rows": [], "footnotes": []}
        best_rep = reconcile_table(best_table)

        # Guardrail 1: Adaptive 2x Header-Stitched Band-Split on truncation or wide-table math drops
        needs_band_split = (
            enable_band_split
            and (
                res.finish_reason == "length"
                or res.parsed_json is None
                or (
                    len(best_table.get("columns") or []) >= 10
                    and (best_rep.failed >= 3 or len(best_rep.width_mismatches) > 0)
                )
            )
        )
        if needs_band_split:
            tiers_used.append("tier1b_ember_band_split")
            res_bs = ember.extract_image_band_split(
                image_path=scan.local_path,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=USER_PROMPT_STRICT,
                json_schema=schema,
                schema_name="census_table_v1",
            )
            total_cost += res_bs.cost_usd
            if res_bs.parsed_json:
                rep_bs = reconcile_table(res_bs.parsed_json)
                if (rep_bs.pass_rate > best_rep.pass_rate) or (
                    len(res_bs.parsed_json.get("rows") or []) > len(best_table.get("rows") or [])
                    and res.finish_reason == "length"
                ):
                    best_table = res_bs.parsed_json
                    best_rep = rep_bs

    # Guardrail 2: Surgical Tier-2 Qwen4-Max (nothink) escalation ONLY on unresolved math/width failures
    needs_qwen = (
        enable_qwen_escalation
        and best_table.get("page_class") not in ("blank_or_library_slip", "prose_only", "front_matter_toc_or_map")
        and (best_rep.failed >= 2 or len(best_rep.width_mismatches) > 0)
    )
    if needs_qwen:
        tiers_used.append("tier2_qwen4_max_nothink")
        with QwenMaxClient() as qwen:
            res_q = qwen.extract_image(
                image_path=scan.local_path,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=USER_PROMPT_QWEN,
            )
            total_cost += res_q.cost_usd
            if res_q.parsed_json:
                rep_q = reconcile_table(res_q.parsed_json)
                # Detect two-model agreement on original print errors before choosing winner
                confirmed_errata = _detect_confirmed_print_errors(
                    table_id=f"{scan.ia_id}_n{scan.scan_page:04d}",
                    ember_table=best_table,
                    qwen_table=res_q.parsed_json,
                    source_url=scan.source_page_url,
                )
                if rep_q.pass_rate > best_rep.pass_rate and len(rep_q.width_mismatches) <= len(best_rep.width_mismatches):
                    best_table = res_q.parsed_json
                    best_rep = rep_q

    best_table["source_scan_pages"] = [scan.scan_page]
    record = {
        "ia_id": scan.ia_id,
        "scan_page": scan.scan_page,
        "source_page_url": scan.source_page_url,
        "image_sha256": scan.image_sha256,
        "dims_px": list(scan.dims_px),
        "tiers_used": tiers_used,
        "cost_usd": round(total_cost, 6),
        "reconciliation": best_rep.to_dict(),
        "confirmed_errata": confirmed_errata,
        "extraction": best_table,
    }
    page_cache_path.parent.mkdir(parents=True, exist_ok=True)
    page_cache_path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def run_volume(
    ia_id: str,
    start_page: int,
    end_page: int,
    out_dir: Path,
    workers: int = 4,
    enable_band_split: bool = True,
    enable_qwen_escalation: bool = True,
    stitch_continuations: bool = True,
) -> dict[str, Any]:
    """Run the full resumable volume digitization, stitching, reconciliation, and export pipeline."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    scans_dir = out_dir / "scans"
    pages_dir = out_dir / "pages"
    tables_out = out_dir / "release"
    for d in (scans_dir, pages_dir, tables_out):
        d.mkdir(parents=True, exist_ok=True)

    # 1. Fetch page scans (cached locally with SHA-256)
    page_scans: list[PageScan] = []
    with IAClient() as ia:
        for p in range(start_page, end_page + 1):
            page_scans.append(ia.fetch_page_image(ia_id=ia_id, scan_page=p, dest_dir=scans_dir, width=2000))

    # 2. Extract pages concurrently with resumable per-page checkpoints
    page_records: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {
            ex.submit(
                _process_single_page,
                scan,
                pages_dir / f"n{scan.scan_page:04d}.json",
                schema,
                enable_band_split,
                enable_qwen_escalation,
            ): scan.scan_page
            for scan in page_scans
        }
        for fut in as_completed(futs):
            rec = fut.result()
            page_records[rec["scan_page"]] = rec

    ordered_records = [page_records[p] for p in sorted(page_records)]

    # 3. Pair facing two-page spreads (verso_left + recto_right)
    assembled_tables: list[dict[str, Any]] = []
    spread_warnings: list[str] = []
    i = 0
    while i < len(ordered_records):
        rec = ordered_records[i]
        ext = rec["extraction"]
        pclass = ext.get("page_class", "")
        if pclass in ("blank_or_library_slip", "prose_only", "front_matter_toc_or_map") or not ext.get("rows"):
            i += 1
            continue

        # Check if facing spread pair (explicit verso_left + recto_right, or verso followed by recto)
        if i + 1 < len(ordered_records):
            nxt_ext = ordered_records[i + 1]["extraction"]
            is_pair = (
                ext.get("is_facing_spread_half") == "verso_left"
                and nxt_ext.get("is_facing_spread_half") == "recto_right"
            ) or (
                pclass == "statistical_table_spread_verso"
                and nxt_ext.get("page_class") == "statistical_table_spread_recto"
            )
            if is_pair:
                stitched, warns = stitch_facing_spread(ext, nxt_ext)
                spread_warnings.extend(warns)
                assembled_tables.append(stitched)
                i += 2
                continue

        assembled_tables.append(ext)
        i += 1

    # 4. Optionally stitch vertical multi-page continuations
    if stitch_continuations:
        assembled_tables = stitch_vertical_continuations(assembled_tables)

    # 5. Export each assembled table + build combined volume Parquet & DuckDB + QA report
    all_errata: list[dict[str, Any]] = []
    for rec in ordered_records:
        all_errata.extend(rec.get("confirmed_errata") or [])

    tables_manifest: list[dict[str, Any]] = []
    all_tidy_frames: list[pa.Table] = []

    for idx, tbl in enumerate(assembled_tables, start=1):
        scan_pages = tbl.get("source_scan_pages") or []
        p_first = scan_pages[0] if scan_pages else start_page
        table_id = f"{ia_id}_t{idx:03d}_n{p_first:04d}"
        src_url = f"https://archive.org/details/{ia_id}/page/n{p_first}"
        rep = reconcile_table(tbl)
        exp = export_table_bundle(
            table=tbl,
            report=rep,
            out_dir=tables_out,
            table_id=table_id,
            source_page_url=src_url,
        )
        if exp["parquet"]:
            all_tidy_frames.append(pq.read_table(exp["parquet"]))
        tables_manifest.append(
            {
                "table_id": table_id,
                "table_title": tbl.get("table_title", ""),
                "printed_pages": tbl.get("printed_page_number", ""),
                "scan_pages": scan_pages,
                "source_url": src_url,
                "columns": rep.n_columns,
                "rows": rep.n_rows,
                "checks_passed": rep.passed,
                "checks_failed": rep.failed,
                "pass_rate": round(rep.pass_rate, 4),
                "illegible_count": len(rep.illegible_cells),
                "tidy_row_count": exp["tidy_row_count"],
            }
        )

    # Write combined volume Parquet + DuckDB
    vol_pq = tables_out / "volume_tidy.parquet"
    vol_db = tables_out / "volume.duckdb"
    if all_tidy_frames:
        combined = pa.concat_tables(all_tidy_frames, promote_options="default")
        pq.write_table(combined, vol_pq, compression="zstd")
        if vol_db.exists():
            vol_db.unlink()
        con = duckdb.connect(str(vol_db))
        con.execute(f"CREATE TABLE census_cells AS SELECT * FROM read_parquet('{vol_pq}')")
        con.close()

    # Write volume-level errata ledger
    errata_path = tables_out / "errata_ledger.csv"
    with errata_path.open("w", newline="", encoding="utf-8") as f:
        ew = csv.DictWriter(
            f,
            fieldnames=[
                "table_id",
                "row_label",
                "column_header",
                "printed_value",
                "expected_value",
                "diff",
                "classification",
                "evidence",
                "source_page_url",
            ],
        )
        ew.writeheader()
        ew.writerows(all_errata)

    # Write tables_manifest.json & QA_REPORT.json
    (tables_out / "tables_manifest.json").write_text(
        json.dumps(tables_manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    total_cost = round(sum(r["cost_usd"] for r in ordered_records), 6)
    band_split_pages = sum(1 for r in ordered_records if "tier1b_ember_band_split" in r["tiers_used"])
    qwen_pages = sum(1 for r in ordered_records if "tier2_qwen4_max_nothink" in r["tiers_used"])
    total_checks_pass = sum(t["checks_passed"] for t in tables_manifest)
    total_checks_fail = sum(t["checks_failed"] for t in tables_manifest)

    qa_report = {
        "ia_id": ia_id,
        "page_range": [start_page, end_page],
        "pages_processed": len(ordered_records),
        "tables_assembled": len(tables_manifest),
        "band_split_pages": band_split_pages,
        "qwen_escalated_pages": qwen_pages,
        "confirmed_print_errors": len(all_errata),
        "total_math_checks_passed": total_checks_pass,
        "total_math_checks_failed": total_checks_fail,
        "overall_math_pass_rate": round(
            total_checks_pass / max(1, total_checks_pass + total_checks_fail), 4
        ),
        "total_cost_usd": total_cost,
        "est_cost_per_1k_pages_usd": round((total_cost / max(1, len(ordered_records))) * 1000, 2),
        "spread_warnings": spread_warnings,
    }
    (tables_out / "QA_REPORT.json").write_text(
        json.dumps(qa_report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Volume-level MANIFEST.sha256
    hash_targets = sorted(
        p for p in tables_out.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256"
    )
    (tables_out / "MANIFEST.sha256").write_text(
        "\n".join(f"{_sha256(p)}  {p.relative_to(tables_out)}" for p in hash_targets) + "\n",
        encoding="utf-8",
    )
    return qa_report
