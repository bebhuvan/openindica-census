#!/usr/bin/env python3
"""Fair, position-aware rescoring of all 60 golden benchmark extractions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openindica_census.reconcile import parse_census_number

ROOT = Path(__file__).resolve().parent.parent
BM_DIR = ROOT / "data" / "golden_benchmark"
RESULTS = json.loads((BM_DIR / "golden_benchmark_results.json").read_text())


def rescore_g1(parsed: dict[str, Any]) -> dict[str, Any]:
    rows = [r for r in (parsed.get("rows") or []) if r.get("row_type") != "section_header"]
    passed = 0
    failed = 0
    # Check horizontal M+F==T for 3-col groups using the last 9 data cells
    for r in rows:
        cells = r.get("cells") or []
        c9 = cells[-9:] if len(cells) >= 9 else cells
        if len(c9) >= 6:
            for base in (0, 3):
                m = parse_census_number(str(c9[base])).value
                f = parse_census_number(str(c9[base + 1])).value
                t = parse_census_number(str(c9[base + 2])).value
                if m is not None and f is not None and t is not None:
                    if abs((m + f) - t) < 1e-6:
                        passed += 1
                    else:
                        failed += 1
    # Check hard cells & print-error preservation using last 9 data cells
    by_lbl = {
        (str(r.get("row_label", "")) + " " + " ".join(str(x) for x in (r.get("cells") or [])[:2])).lower(): (
            (r.get("cells") or [])[-9:] if len(r.get("cells") or []) >= 9 else (r.get("cells") or [])
        )
        for r in rows
    }
    kamal = next((v for k, v in by_lbl.items() if "kámál" in k or "kamal" in k), [])
    bada = next((v for k, v in by_lbl.items() if "bádá" in k or "bada" in k), [])
    pirp = next((v for k, v in by_lbl.items() if "pirp" in k), [])
    return {
        "rows": len(rows),
        "cols": len(parsed.get("columns") or []),
        "math_pass": passed,
        "math_total": passed + failed,
        "kamal_61": len(kamal) >= 3 and str(kamal[2]).strip() == "61",
        "bada_246": len(bada) >= 4 and str(bada[3]).strip().replace(",", "") == "246",
        "pirpatho_213": len(pirp) >= 4 and str(pirp[3]).strip().replace(",", "") == "213",
    }


def rescore_g2(parsed: dict[str, Any]) -> dict[str, Any]:
    rows = [r for r in (parsed.get("rows") or []) if r.get("row_type") != "section_header"]
    passed = 0
    failed = 0
    illegible = 0
    for r in rows:
        cells = r.get("cells") or []
        if any("[illegible]" in str(c).lower() for c in cells):
            illegible += 1
        # Find first 9 numeric cells (ignoring leading text/label columns)
        nums = [parse_census_number(str(c)).value for c in cells if str(c).strip() and not str(c).strip().endswith("......")]
        first9 = [v for v in nums if v is not None][:9]
        if len(first9) == 9:
            s = sum(first9)
            if 99.7 <= s <= 100.3:
                passed += 1
            else:
                failed += 1
    return {
        "rows": len(rows),
        "cols": len(parsed.get("columns") or []),
        "pct100_pass": passed,
        "pct100_total": passed + failed,
        "illegible_rows": illegible,
    }


def rescore_g3(parsed: dict[str, Any]) -> dict[str, Any]:
    rows = [r for r in (parsed.get("rows") or []) if r.get("row_type") != "section_header"]
    # Grab last numeric cell in each row (handles both 1-col and 2-col schemas)
    running = 0.0
    passed = 0
    failed = 0
    for r in rows:
        cells = r.get("cells") or []
        val = None
        for c in reversed(cells):
            pc = parse_census_number(str(c))
            if pc.value is not None and not pc.is_nil:
                val = pc.value
                break
        if val is None:
            continue
        lbl = str(r.get("row_label", "")).lower()
        is_tot = r.get("row_type") in ("subtotal", "total", "grand_total") or "total" in lbl
        if is_tot:
            if abs(running - val) < 1e-6:
                passed += 1
            else:
                failed += 1
            running = 0.0
        else:
            running += val
    return {"rows": len(rows), "subtotals_pass": passed, "subtotals_total": passed + failed}


def rescore_g4(parsed: dict[str, Any]) -> dict[str, Any]:
    rows = [r for r in (parsed.get("rows") or []) if r.get("row_type") != "section_header"]
    passed = 0
    failed = 0
    for r in rows:
        cells = r.get("cells") or []
        # Strip trailing empty columns (e.g. from HTML colspan padding) before taking last 6 data cells
        trimmed = list(cells)
        while trimmed and not str(trimmed[-1]).strip():
            trimmed.pop()
        c6 = trimmed[-6:] if len(trimmed) >= 6 else []
        if len(c6) == 6:
            vals = [parse_census_number(str(c)).value for c in c6]
            if all(v is not None for v in vals):
                for tot_i, a_i, b_i in ((0, 2, 4), (1, 3, 5)):
                    if abs(vals[tot_i] - (vals[a_i] + vals[b_i])) < 1e-6:  # type: ignore[operator]
                        passed += 1
                    else:
                        failed += 1
    return {"rows": len(rows), "cols": len(parsed.get("columns") or []), "math_pass": passed, "math_total": passed + failed}


def main() -> None:
    by_cfg: dict[str, dict[str, Any]] = {}
    for rec in RESULTS:
        cfg = rec["config"]
        doc_id = rec["doc_id"]
        by_cfg.setdefault(cfg, {})
        p_file = BM_DIR / f"{cfg}__{doc_id}.json"
        entry: dict[str, Any] = {
            "ok": rec.get("ok"),
            "latency_s": rec.get("latency_s"),
            "cost_usd": rec.get("cost_usd", 0.0),
            "error": rec.get("error"),
        }
        if p_file.exists():
            parsed = json.loads(p_file.read_text())
            if doc_id == "G1_1872_dense_table":
                entry["detail"] = rescore_g1(parsed)
            elif doc_id == "G2_1872_pct_table":
                entry["detail"] = rescore_g2(parsed)
            elif doc_id == "G3_1891_inset_table":
                entry["detail"] = rescore_g3(parsed)
            elif doc_id == "G4_1951_livelihood":
                entry["detail"] = rescore_g4(parsed)
            else:
                entry["detail"] = rec.get("score")
        else:
            entry["detail"] = rec.get("score")
        by_cfg[cfg][doc_id] = entry

    (BM_DIR / "golden_scorecard.json").write_text(json.dumps(by_cfg, indent=2, ensure_ascii=False))

    # Print clean comparison table
    for cfg, docs in sorted(by_cfg.items()):
        g1 = docs.get("G1_1872_dense_table", {})
        g2 = docs.get("G2_1872_pct_table", {})
        g3 = docs.get("G3_1891_inset_table", {})
        g4 = docs.get("G4_1951_livelihood", {})
        g5 = docs.get("G5_1872_blotty_prose", {})
        g6 = docs.get("G6_1941_library_slip", {})

        def fmt(e: dict, k_p: str, k_t: str) -> str:
            if not e.get("ok"):
                return "TIMEOUT/ERR"
            d = e.get("detail") or {}
            if k_p not in d:
                return "PARSE_FAIL"
            return f"{d[k_p]}/{d[k_t]} ({d.get('rows', '')}r)" if "rows" in d else f"{d[k_p]}/{d[k_t]}"

        tot_cost = sum(v.get("cost_usd", 0.0) for v in docs.values())
        avg_lat = sum(v.get("latency_s", 0.0) for v in docs.values() if v.get("ok")) / max(
            1, sum(1 for v in docs.values() if v.get("ok"))
        )
        g1d = g1.get("detail") or {}
        print(
            f"{cfg:34s} | G1={fmt(g1,'math_pass','math_total'):15s} "
            f"[k61={str(g1d.get('kamal_61','-'))[0]} b246={str(g1d.get('bada_246','-'))[0]} p213={str(g1d.get('pirpatho_213','-'))[0]}] | "
            f"G2={fmt(g2,'pct100_pass','pct100_total'):13s} | "
            f"G3={fmt(g3,'subtotals_pass','subtotals_total'):10s} | "
            f"G4={fmt(g4,'math_pass','math_total'):13s} | "
            f"G5={fmt(g5,'passed','total'):5s} | G6={fmt(g6,'passed','total'):5s} | "
            f"avg={avg_lat:5.1f}s | ${tot_cost:.4f}"
        )


if __name__ == "__main__":
    main()
