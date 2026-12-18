#!/usr/bin/env python3
"""Controlled multi-era canary experiment: Muse Ember 1.1 (strict JSON) + deterministic math checks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from openindica_census.llm_clients import GeminiHydrogenClient, MuseEmberClient

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "census_table_v1.json").read_text())
OUT_DIR = ROOT / "data" / "canary_experiments"

SYSTEM_PROMPT = """You are an archival statistical transcription engine for the Historical Census of India.
Rules (NON-NEGOTIABLE):
1. Transcribe every number, label, and spelling EXACTLY as printed (diplomatic fidelity). NEVER silently fix original 19th-century print errors or modernize place names.
2. If any digit or word is obscured by an ink blot, tear, or fade, write "[illegible]" (or e.g. "1[illegible]0") — NEVER guess.
3. Preserve Victorian raised mid-dot decimals as printed (e.g. "4·88" or "4.88") and preserve nil/blank dotted leaders as ".." or "......".
4. Every row's `cells` array MUST have the exact same length as `columns` (excluding the row-label column(s), i.e., `cells` contains ONLY the data columns matching `columns` in order).
5. Capture hierarchical column headers in `header_path` from outermost super-header to innermost sub-header (e.g. ["Hindoos", "Males"]).
6. Capture hierarchical row grouping (rotated left-margin collectorate/state names, curly-brace parent talukas, bold section headers) in `group_path` from outermost to innermost.
7. Mark subtotal, total, grand_total, and section_header rows accurately via `row_type`."""

USER_PROMPT = (
    "Extract the statistical table(s) on this scanned Census of India page into the strict JSON schema. "
    "Include EVERY data row, subtotal row, and total row verbatim."
)

CANARIES = [
    {
        "name": "1872_bombay_n0321_religions",
        "image": ROOT / "data/canary_scans/1872_bombay_oxford/n0321.jpg",
        "check_mode": "m_f_total_and_col_sum",
    },
    {
        "name": "1891_cornell_n0153_inset_languages",
        "image": ROOT / "data/canary_scans/1891_general_report_cornell/n0153.jpg",
        "check_mode": "group_subtotals",
    },
    {
        "name": "1951_dli_n0120_livelihood_b2",
        "image": ROOT / "data/canary_scans/1951_vol1_pt2b_dli/n0120.jpg",
        "check_mode": "livelihood_identities",
    },
]


def parse_num(raw: str) -> float | None:
    s = raw.strip()
    if not s or re.fullmatch(r"[.\-—–_]+", s):
        return 0.0
    if "[illegible]" in s.lower():
        return None
    # Normalize Victorian raised mid-dot decimal and strip thousands commas/spaces
    s = s.replace("·", ".").replace(",", "").replace(" ", "")
    try:
        return float(s)
    except ValueError:
        return None


def audit_extraction(data: dict[str, Any], check_mode: str) -> dict[str, Any]:
    cols = data.get("columns", [])
    rows = data.get("rows", [])
    n_cols = len(cols)
    width_mismatches = [
        r["row_index"]
        for r in rows
        if r.get("row_type") != "section_header" and len(r.get("cells", [])) != n_cols
    ]

    checks: list[dict[str, Any]] = []
    passed = 0
    failed = 0

    if check_mode == "m_f_total_and_col_sum" and n_cols >= 6:
        # Check Males + Females == Total for each 3-col group (0,1->2; 3,4->5; 6,7->8)
        for r in rows:
            if r.get("row_type") == "section_header" or len(r.get("cells", [])) < 6:
                continue
            for base in range(0, n_cols - 2, 3):
                m = parse_num(r["cells"][base])
                f = parse_num(r["cells"][base + 1])
                t = parse_num(r["cells"][base + 2])
                if m is None or f is None or t is None:
                    continue
                ok = abs((m + f) - t) < 1e-6
                passed += int(ok)
                failed += int(not ok)
                if not ok:
                    checks.append(
                        {
                            "rule": "horizontal_m_plus_f",
                            "row": r["row_label"],
                            "cols": [base, base + 1, base + 2],
                            "computed": m + f,
                            "printed": t,
                            "diff": (m + f) - t,
                        }
                    )
        # Vertical column sums against bottom total row
        data_rows = [r for r in rows if r.get("row_type") == "data" and len(r.get("cells", [])) == n_cols]
        tot_rows = [r for r in rows if r.get("row_type") in ("total", "grand_total") and len(r.get("cells", [])) == n_cols]
        if tot_rows and data_rows:
            tot = tot_rows[-1]
            for c in range(n_cols):
                vals = [parse_num(r["cells"][c]) for r in data_rows]
                printed_tot = parse_num(tot["cells"][c])
                if any(v is None for v in vals) or printed_tot is None:
                    continue
                comp = sum(vals)  # type: ignore[arg-type]
                ok = abs(comp - printed_tot) < 1e-6
                passed += int(ok)
                failed += int(not ok)
                if not ok:
                    checks.append(
                        {
                            "rule": "vertical_col_sum",
                            "col": c,
                            "header": " > ".join(cols[c]["header_path"]),
                            "computed": comp,
                            "printed": printed_tot,
                            "diff": comp - printed_tot,
                        }
                    )

    elif check_mode == "group_subtotals" and n_cols >= 1:
        # Sum consecutive data rows into each subtotal/total row
        running = 0.0
        has_none = False
        for r in rows:
            if r.get("row_type") == "data" and r.get("cells"):
                v = parse_num(r["cells"][0])
                if v is None:
                    has_none = True
                else:
                    running += v
            elif r.get("row_type") in ("subtotal", "total", "grand_total") and r.get("cells"):
                printed = parse_num(r["cells"][0])
                if not has_none and printed is not None:
                    ok = abs(running - printed) < 1e-6
                    passed += int(ok)
                    failed += int(not ok)
                    if not ok:
                        checks.append(
                            {
                                "rule": "group_subtotal",
                                "row": r["row_label"],
                                "computed": running,
                                "printed": printed,
                                "diff": running - printed,
                            }
                        )
                running = 0.0
                has_none = False

    elif check_mode == "livelihood_identities" and n_cols == 6:
        # Col 0 (Total Males) = Col 2 (Self-supporting Males) + Col 4 (Earning dependants Males)
        # Col 1 (Total Females) = Col 3 (Self-supporting Females) + Col 5 (Earning dependants Females)
        for r in rows:
            if r.get("row_type") == "section_header" or len(r.get("cells", [])) != 6:
                continue
            vals = [parse_num(c) for c in r["cells"]]
            if any(v is None for v in vals):
                continue
            for label, tot_i, a_i, b_i in [("males", 0, 2, 4), ("females", 1, 3, 5)]:
                ok = abs(vals[tot_i] - (vals[a_i] + vals[b_i])) < 1e-6  # type: ignore[operator]
                passed += int(ok)
                failed += int(not ok)
                if not ok:
                    checks.append(
                        {
                            "rule": f"livelihood_{label}",
                            "row": r["row_label"],
                            "computed": vals[a_i] + vals[b_i],  # type: ignore[operator]
                            "printed": vals[tot_i],
                            "diff": (vals[a_i] + vals[b_i]) - vals[tot_i],  # type: ignore[operator]
                        }
                    )

    return {
        "columns": n_cols,
        "rows": len(rows),
        "width_mismatches": width_mismatches,
        "checks_passed": passed,
        "checks_failed": failed,
        "failures": checks,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = []

    with MuseEmberClient() as ember:
        for c in CANARIES:
            print(f"\n=== Running Muse Ember 1.1 on {c['name']} ===", flush=True)
            res = ember.extract_image(
                image_path=c["image"],
                system_prompt=SYSTEM_PROMPT,
                user_prompt=USER_PROMPT,
                json_schema=SCHEMA,
                schema_name="census_table_v1",
                detail="high",
                reasoning_effort="minimal",
            )
            audit = audit_extraction(res.parsed_json or {}, c["check_mode"])
            cost_usd = (
                ((res.input_tokens - res.cached_tokens) / 1e6) * 0.07
                + (res.cached_tokens / 1e6) * 0.002
                + (res.output_tokens / 1e6) * 0.35
            )
            record = {
                "canary": c["name"],
                "model": res.model,
                "finish_reason": res.finish_reason,
                "latency_s": res.latency_s,
                "input_tokens": res.input_tokens,
                "cached_tokens": res.cached_tokens,
                "output_tokens": res.output_tokens,
                "reasoning_tokens": res.reasoning_tokens,
                "est_cost_usd": round(cost_usd, 6),
                "audit": audit,
            }
            summary.append(record)
            (OUT_DIR / f"{c['name']}_ember.json").write_text(
                json.dumps({"meta": record, "extraction": res.parsed_json}, indent=2, ensure_ascii=False)
            )
            print(
                f"  finish={res.finish_reason} | {res.latency_s}s | "
                f"in={res.input_tokens} out={res.output_tokens} | cost=${cost_usd:.5f} | "
                f"cols={audit['columns']} rows={audit['rows']} | "
                f"math={audit['checks_passed']}/{audit['checks_passed'] + audit['checks_failed']} passed",
                flush=True,
            )
            for fail in audit["failures"][:10]:
                print(f"    FAIL: {fail}", flush=True)

    (OUT_DIR / "canary_summary_ember.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print("\nSaved data/canary_experiments/canary_summary_ember.json")


if __name__ == "__main__":
    main()
