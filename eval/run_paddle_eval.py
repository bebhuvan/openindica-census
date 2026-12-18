#!/usr/bin/env python3
"""Benchmark PaddleOCR-VL-1.8 (official hosted API) on the 6-document golden set."""

from __future__ import annotations

import json
import os
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

from eval.run_golden_benchmark import GOLDEN, OUT_DIR, ROOT

load_dotenv()

JOB_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"


class SimpleHTMLTableParser(HTMLParser):
    """Parse HTML <table> into 2D grid expanding colspan and rowspan."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._cur_row: list[tuple[int, int, str]] = []
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._rowspan = 1
        self._colspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._cur_row = []
        elif t in ("td", "th"):
            self._in_cell = True
            self._cell_buf = []
            amap = dict(attrs)
            self._rowspan = int(amap.get("rowspan") or 1)
            self._colspan = int(amap.get("colspan") or 1)

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = " ".join("".join(self._cell_buf).split())
            self._cur_row.append((self._rowspan, self._colspan, txt))
        elif t == "tr" and self._cur_row:
            self.rows.append(self._cur_row)  # type: ignore[arg-type]
            self._cur_row = []

    def to_grid(self) -> list[list[str]]:
        grid: list[list[str]] = []
        pending: dict[tuple[int, int], str] = {}
        for r_idx, raw_row in enumerate(self.rows):
            out_row: list[str] = []
            c_idx = 0
            for rs, cs, txt in raw_row:  # type: ignore[misc]
                while (r_idx, c_idx) in pending:
                    out_row.append(pending.pop((r_idx, c_idx)))
                    c_idx += 1
                for dc in range(cs):
                    out_row.append(txt if dc == 0 else "")
                    for dr in range(1, rs):
                        pending[(r_idx + dr, c_idx + dc)] = txt if dc == 0 else ""
                c_idx += cs
            while (r_idx, c_idx) in pending:
                out_row.append(pending.pop((r_idx, c_idx)))
                c_idx += 1
            grid.append(out_row)
        return grid


def html_table_to_schema(html: str, expected_cols: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    parser = SimpleHTMLTableParser()
    parser.feed(html)
    grid = parser.to_grid()
    if not grid:
        return [], []
    # Find max width and treat leading non-numeric rows as headers
    max_w = max(len(r) for r in grid)
    norm_grid = [r + [""] * (max_w - len(r)) for r in grid]

    # Heuristic: first row with >= 2 numeric-looking cells starts data
    data_start = 0
    for i, r in enumerate(norm_grid):
        num_like = sum(1 for c in r if re.search(r"\d", c) and not re.fullmatch(r"\(?\d{1,2}\)?\.?", c.strip()))
        if num_like >= (1 if expected_cols <= 2 else 2):
            data_start = i
            break

    header_rows = norm_grid[:data_start]
    data_rows = norm_grid[data_start:]

    # Build columns (skip first col as row_label if max_w > expected_cols)
    label_cols = max(0, max_w - expected_cols) if expected_cols > 0 else 1
    if label_cols > 2:
        label_cols = 1
    columns = []
    for ci in range(label_cols, max_w):
        hp = [hr[ci] for hr in header_rows if hr[ci].strip()]
        columns.append({"col_index": ci - label_cols, "printed_col_num": "", "header_path": hp or [f"col_{ci}"]})

    rows = []
    for ri, r in enumerate(data_rows):
        lbl = " ".join(x for x in r[:label_cols] if x.strip()).strip()
        cells = r[label_cols:]
        low = lbl.lower()
        if "grand total" in low:
            rtype = "grand_total"
        elif "total" in low:
            rtype = "total"
        else:
            rtype = "data"
        rows.append(
            {
                "row_index": ri,
                "row_type": rtype,
                "group_path": [],
                "row_label": lbl,
                "cells": cells,
            }
        )
    return columns, rows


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
    except Exception as e:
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
            f"  paddleocr_vl_1_8 | {d['id']:20s} | ok={str(res.get('ok')):5s} | "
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
