#!/usr/bin/env python3
"""Benchmark PaddleOCR-VL-1.8 (official hosted API) on the 6-document golden set."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
from dotenv import load_dotenv

from eval.run_golden_benchmark import GOLDEN, OUT_DIR, ROOT
from openindica_census.paddle_client import html_table_to_schema

load_dotenv()

JOB_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"


def run_paddle_one(doc: dict[str, Any], token: str) -> dict[str, Any]:
    img_path = ROOT / doc["image_path"]
    headers = {"Authorization": f"bearer {token}"}
    t0 = time.perf_counter()
    try:
        with img_path.open("rb") as f:
            files = {"file": (img_path.name, f, "image/jpeg")}
            data = {
                "model": "PaddleOCR-VL-1.8",
                "optionalPayload": json.dumps(
                    {
                        "useDocOrientationClassify": False,
                        "useDocUnwarping": False,
                        "useChartRecognition": False,
                    }
                ),
            }
            resp = httpx.post(JOB_URL, headers=headers, data=data, files=files, timeout=60.0)
        if resp.status_code != 200:
            return {
                "config": "paddleocr_vl_1_8",
                "model": "PaddleOCR-VL-1.8",
                "doc_id": doc["id"],
                "ok": False,
                "status": resp.status_code,
                "latency_s": round(time.perf_counter() - t0, 2),
                "error": resp.text[:250],
            }
        job_id = resp.json()["data"]["jobId"]

        # Poll job
        jsonl_url = None
        for _ in range(90):
            pr = httpx.get(f"{JOB_URL}/{job_id}", headers=headers, timeout=30.0)
            pr.raise_for_status()
            jdata = pr.json()["data"]
            state = jdata.get("state")
            if state == "done":
                jsonl_url = jdata["resultUrl"]["jsonUrl"]
                break
            if state in ("failed", "error"):
                return {
                    "config": "paddleocr_vl_1_8",
                    "model": "PaddleOCR-VL-1.8",
                    "doc_id": doc["id"],
                    "ok": False,
                    "latency_s": round(time.perf_counter() - t0, 2),
                    "error": f"job {state}: {jdata.get('errorMsg')}",
                }
            time.sleep(1.5)

        if not jsonl_url:
            return {
                "config": "paddleocr_vl_1_8",
                "model": "PaddleOCR-VL-1.8",
                "doc_id": doc["id"],
                "ok": False,
                "latency_s": round(time.perf_counter() - t0, 2),
                "error": "poll timeout",
            }

        jr = httpx.get(jsonl_url, timeout=60.0)
        jr.raise_for_status()
        dt = round(time.perf_counter() - t0, 2)
        first_line = json.loads(jr.text.strip().splitlines()[0])
        res0 = first_line["result"]["layoutParsingResults"][0]
        md_text = (res0.get("markdown") or {}).get("text") or ""
        blocks = (res0.get("prunedResult") or {}).get("parsing_res_list") or []
        table_blocks = [b for b in blocks if b.get("block_label") == "table"]

        columns: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []
        if table_blocks:
            # Pick the largest table block on the page
            best_tbl = max(table_blocks, key=lambda b: len(b.get("block_content", "")))
            columns, rows = html_table_to_schema(
                best_tbl.get("block_content", ""), expected_cols=int(doc.get("expected_columns") or 0)
            )

        # Infer page_class from Paddle layout blocks
        non_empty_text = " ".join(b.get("block_content", "") for b in blocks).strip()
        if "universal library" in non_empty_text.lower() and not table_blocks:
            page_class = "blank_or_library_slip"
        elif table_blocks and any(b.get("block_label") == "text" for b in blocks):
            page_class = "prose_with_inset_table"
        elif table_blocks:
            page_class = "statistical_table_single"
        else:
            page_class = "prose_only"

        parsed = {
            "page_class": page_class,
            "printed_page_number": "",
            "table_title": "",
            "is_facing_spread_half": "none",
            "columns": columns,
            "rows": rows,
            "footnotes": [md_text],
        }
        (OUT_DIR / f"paddleocr_vl_1_8__{doc['id']}.json").write_text(
            json.dumps(parsed, indent=2, ensure_ascii=False)
        )

        # Score prose/router inline; table scoring runs via score_golden_results.py
        score: dict[str, Any] = {"json_valid": True, "n_cols": len(columns), "n_rows": len(rows)}
        if doc["check_mode"] == "prose_markers":
            hits = [s for s in doc["required_substrings"] if s.lower() in md_text.lower()]
            score["passed"] = len(hits)
            score["total"] = len(doc["required_substrings"])
            score["missed"] = [s for s in doc["required_substrings"] if s not in hits]
        elif doc["check_mode"] == "router_only":
            score["passed"] = int(page_class == "blank_or_library_slip" and len(rows) == 0)
            score["total"] = 1

        return {
            "config": "paddleocr_vl_1_8",
            "model": "PaddleOCR-VL-1.8",
            "doc_id": doc["id"],
            "ok": True,
            "latency_s": dt,
            "cost_usd": 0.0,  # Official free tier: 20,000 pages/day
            "table_blocks_found": len(table_blocks),
            "score": score,
        }
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError, OSError) as e:
        return {
            "config": "paddleocr_vl_1_8",
            "model": "PaddleOCR-VL-1.8",
            "doc_id": doc["id"],
            "ok": False,
            "latency_s": round(time.perf_counter() - t0, 2),
            "error": str(e)[:250],
        }


def main() -> None:
    token = os.environ["PADDLEOCR_API_KEY"]
    new_results = []
    for d in GOLDEN["documents"]:
        res = run_paddle_one(d, token)
        new_results.append(res)
        print(
            f"  paddleocr_vl_1_8 | {d['id']:20s} | ok={res.get('ok')!s:5s} | "
            f"{res.get('latency_s', 0):5.1f}s | tbl_blocks={res.get('table_blocks_found', '-')} | "
            f"err={res.get('error', '')[:50]}",
            flush=True,
        )

    res_path = OUT_DIR / "golden_benchmark_results.json"
    existing = [r for r in json.loads(res_path.read_text()) if r["config"] != "paddleocr_vl_1_8"]
    merged = sorted(existing + new_results, key=lambda x: (x["doc_id"], x["config"]))
    res_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False))
    print(f"\nMerged {len(new_results)} PaddleOCR-VL-1.8 results into {res_path}")


if __name__ == "__main__":
    main()
