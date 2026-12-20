#!/usr/bin/env python3
"""Rigorous multi-model, multi-knob golden benchmark for OpenIndica-Census.

Evaluates build.nvidia.com free NIM models alongside Muse Ember 1.1 and Gemini 4 Hydrogen
across our stratified 6-document multi-era golden set (eval/golden_set.json), plus
a dedicated knob-matrix test (thinking ON vs OFF, json_schema vs prompt-JSON, 2x crop).
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from PIL import Image

from openindica_census.llm_clients import GeminiHydrogenClient, MuseEmberClient
from openindica_census.reconcile import parse_census_number, reconcile_table

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "eval" / "golden_set.json").read_text())
SCHEMA = json.loads((ROOT / "schemas" / "census_table_v1.json").read_text())
OUT_DIR = ROOT / "data" / "golden_benchmark"

SYSTEM_PROMPT = """You are an archival statistical transcription engine for the Historical Census of India.
Rules (NON-NEGOTIABLE):
1. Transcribe every number, label, and spelling EXACTLY as printed (diplomatic fidelity). NEVER silently fix original 19th-century print errors or modernize place names.
2. If any digit or word is obscured by an ink blot, tear, or fade, write "[illegible]" — NEVER guess.
3. Preserve Victorian raised mid-dot decimals as printed (e.g. "4·88") and preserve nil/blank dotted leaders as ".." or "......".
4. Every non-section row's `cells` array MUST have the exact same length as `columns`.
5. Capture hierarchical column headers in `header_path` from outermost super-header to innermost sub-header.
6. Capture hierarchical row grouping (vertical margin labels, curly-brace parents, bold section headers) in `group_path`.
7. If the page is a blank page or library barcode/accession slip (e.g. "UNIVERSAL LIBRARY OU_..."), set `page_class` to "blank_or_library_slip" with empty `columns` and `rows`.
8. If the page is prose-only with no table, set `page_class` to "prose_only", put empty `columns`, and put the full verbatim prose text (including margin notes and footnotes) in `footnotes` as a single string."""

USER_PROMPT_JSON = (
    "Extract this scanned Census of India page into VALID JSON ONLY (no markdown fences, no commentary) "
    "matching this exact top-level structure:\n"
    '{"page_class": "...", "printed_page_number": "...", "table_title": "...", '
    '"is_facing_spread_half": "none|verso_left|recto_right", '
    '"columns": [{"col_index": 0, "printed_col_num": "", "header_path": ["..."]}], '
    '"rows": [{"row_index": 0, "row_type": "data|subtotal|total|grand_total|section_header", '
    '"group_path": ["..."], "row_label": "...", "cells": ["..."]}], '
    '"footnotes": ["..."]}'
)

# Model + Knob configurations to benchmark
NIM_CONFIGS: list[dict[str, Any]] = [
    {
        "label": "nim_qwen4_35b_nothink",
        "model": "qwen/qwen4-35b-a3b",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        "use_json_schema": False,
        "max_tokens": 12000,
    },
    {
        "label": "nim_qwen4_35b_think",
        "model": "qwen/qwen4-35b-a3b",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
        "use_json_schema": False,
        "max_tokens": 16000,
    },
    {
        "label": "nim_nemotron_super_vl_120b_nothink",
        "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        "use_json_schema": False,
        "max_tokens": 12000,
    },
    {
        "label": "nim_nemotron_super_vl_120b_think",
        "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "extra_body": {},
        "use_json_schema": False,
        "max_tokens": 16000,
    },
    {
        "label": "nim_minimax_m31_flash",
        "model": "minimaxai/minimax-m3.1-flash",
        "extra_body": {},
        "use_json_schema": False,
        "max_tokens": 12000,
    },
    {
        "label": "nim_nemotron_nano_omni_30b",
        "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        "use_json_schema": False,
        "max_tokens": 12000,
    },
    {
        "label": "nim_inkling_2_mini_nothink",
        "model": "thinkingmachines/inkling-2-mini",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        "use_json_schema": False,
        "max_tokens": 12000,
    },
    {
        "label": "nim_inkling_2_small_nothink",
        "model": "thinkingmachines/inkling-2-small",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        "use_json_schema": False,
        "max_tokens": 12000,
    },
]


def encode_jpeg(path: Path, max_dim: int = 2400) -> str:
    with Image.open(path) as im:
        img = im.convert("RGB")
        if max(img.size) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def extract_json_robust(text: str) -> dict[str, Any] | None:
    s = text.strip()
    if not s:
        return None
    # Strip <think>...</think> blocks if any leaked into content
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.DOTALL).strip()
    if "```" in s:
        m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, flags=re.DOTALL)
        if m:
            s = m.group(1)
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        return json.loads(s[start : end + 1])
    except json.JSONDecodeError:
        return None


def score_doc(doc: dict[str, Any], parsed: dict[str, Any] | None, raw_text: str) -> dict[str, Any]:
    if parsed is None:
        return {"json_valid": False, "score_summary": "JSON_PARSE_FAIL"}

    mode = doc["check_mode"]
    out: dict[str, Any] = {
        "json_valid": True,
        "page_class": parsed.get("page_class"),
        "page_class_match": parsed.get("page_class") == doc["expected_page_class"],
        "n_cols": len(parsed.get("columns") or []),
        "n_rows": len(parsed.get("rows") or []),
    }

    if mode == "router_only":
        out["passed"] = int(out["page_class_match"] and out["n_rows"] == 0)
        out["total"] = 1
        return out

    if mode == "prose_markers":
        blob = raw_text + " " + json.dumps(parsed, ensure_ascii=False)
        hits = [s for s in doc["required_substrings"] if s.lower() in blob.lower()]
        out["passed"] = len(hits)
        out["total"] = len(doc["required_substrings"])
        out["missed"] = [s for s in doc["required_substrings"] if s not in hits]
        return out

    if mode in ("m_f_total_and_col_sum", "livelihood_identities"):
        rep = reconcile_table(parsed)
        out["width_mismatches"] = len(rep.width_mismatches)
        out["passed"] = rep.passed
        out["total"] = rep.passed + rep.failed
        out["failed"] = rep.failed
        # Check hard cells & print-error preservation on G1
        if doc["id"] == "G1_1872_dense_table":
            rows_by_lbl = {str(r.get("row_label", "")).lower(): r.get("cells") or [] for r in parsed.get("rows") or []}
            kamal = next((v for k, v in rows_by_lbl.items() if "kámál" in k or "kamal" in k), [])
            bada = next((v for k, v in rows_by_lbl.items() if "bádá" in k or "bada" in k), [])
            pirp = next((v for k, v in rows_by_lbl.items() if "pirp" in k), [])
            out["kamal_print_err_preserved_61"] = len(kamal) >= 3 and str(kamal[2]).strip() == "61"
            out["bada_exact_246"] = len(bada) >= 4 and str(bada[3]).strip().replace(",", "") == "246"
            out["pirpatho_exact_213"] = len(pirp) >= 4 and str(pirp[3]).strip().replace(",", "") == "213"
        return out

    if mode == "group_subtotals":
        running = 0.0
        passed = 0
        failed = 0
        for r in parsed.get("rows") or []:
            cells = r.get("cells") or []
            if not cells:
                continue
            pc = parse_census_number(str(cells[0]))
            if r.get("row_type") == "data":
                if pc.value is not None:
                    running += pc.value
            elif r.get("row_type") in ("subtotal", "total", "grand_total"):
                if pc.value is not None:
                    if abs(running - pc.value) < 1e-6:
                        passed += 1
                    else:
                        failed += 1
                running = 0.0
        out["passed"] = passed
        out["total"] = passed + failed
        out["failed"] = failed
        return out

    if mode == "pct_100_sum":
        # Check how many rows have cols 0..8 summing to 100.0 +- 0.25
        passed = 0
        failed = 0
        illegible_hits = 0
        for r in parsed.get("rows") or []:
            if r.get("row_type") == "section_header":
                continue
            cells = r.get("cells") or []
            if any("[illegible]" in str(c).lower() for c in cells):
                illegible_hits += 1
            if len(cells) >= 9:
                vals = [parse_census_number(str(c)).value for c in cells[:9]]
                if all(v is not None for v in vals):
                    s = sum(vals)  # type: ignore[arg-type]
                    if 99.7 <= s <= 100.3:
                        passed += 1
                    else:
                        failed += 1
        out["passed"] = passed
        out["total"] = passed + failed
        out["failed"] = failed
        out["illegible_rows"] = illegible_hits
        return out

    return out


def run_nim_one(cfg: dict[str, Any], doc: dict[str, Any], api_key: str) -> dict[str, Any]:
    b64 = encode_jpeg(ROOT / doc["image_path"])
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "temperature": 0.0,
        "max_tokens": cfg["max_tokens"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": USER_PROMPT_JSON},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
    }
    payload.update(cfg.get("extra_body") or {})
    t0 = time.perf_counter()
    try:
        r = None
        for attempt in range(4):
            r = httpx.post(
                "https://integrate.api.nvidia.com/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=150.0,
            )
            if r.status_code == 429:
                wait = 3.0 * (attempt + 1)
                time.sleep(wait)
                t0 = time.perf_counter()
                continue
            break
        if r is None:
            raise httpx.RequestError("No HTTP response received")
        dt = round(time.perf_counter() - t0, 2)
        if r.status_code != 200:
            return {
                "config": cfg["label"],
                "model": cfg["model"],
                "doc_id": doc["id"],
                "ok": False,
                "status": r.status_code,
                "latency_s": dt,
                "error": r.text[:250],
            }
        data = r.json()
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
        usage = data.get("usage") or {}
        parsed = extract_json_robust(content)
        score = score_doc(doc, parsed, content)
        return {
            "config": cfg["label"],
            "model": cfg["model"],
            "doc_id": doc["id"],
            "ok": True,
            "finish_reason": choice.get("finish_reason"),
            "latency_s": dt,
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "reasoning_chars": len(reasoning),
            "cost_usd": 0.0,  # Free tier on build.nvidia.com
            "score": score,
            "parsed": parsed,
        }
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
        return {
            "config": cfg["label"],
            "model": cfg["model"],
            "doc_id": doc["id"],
            "ok": False,
            "latency_s": round(time.perf_counter() - t0, 2),
            "error": str(e)[:250],
        }


def run_paid_baseline(provider: str, doc: dict[str, Any]) -> dict[str, Any]:
    img = ROOT / doc["image_path"]
    try:
        if provider == "muse_ember_1_1":
            with MuseEmberClient() as client:
                res = client.extract_image(
                    image_path=img,
                    system_prompt=SYSTEM_PROMPT,
                    user_prompt="Extract this Census page into the strict JSON schema.",
                    json_schema=SCHEMA,
                    schema_name="census_table_v1",
                    detail="high",
                    reasoning_effort="minimal",
                )
            cost = (
                ((res.input_tokens - res.cached_tokens) / 1e6) * 0.07
                + (res.cached_tokens / 1e6) * 0.002
                + (res.output_tokens / 1e6) * 0.35
            )
        else:
            with GeminiHydrogenClient() as client:
                res = client.extract_image(
                    image_path=img,
                    system_prompt=SYSTEM_PROMPT,
                    user_prompt="Extract this Census page into the strict JSON schema.",
                    json_schema=SCHEMA,
                )
            # Batch API 50% off rate ($0.75 in / $3.75 out)
            cost = (res.input_tokens / 1e6) * 0.75 + ((res.output_tokens + res.reasoning_tokens) / 1e6) * 3.75

        score = score_doc(doc, res.parsed_json, res.content)
        return {
            "config": provider,
            "model": res.model,
            "doc_id": doc["id"],
            "ok": True,
            "finish_reason": res.finish_reason,
            "latency_s": res.latency_s,
            "prompt_tokens": res.input_tokens,
            "completion_tokens": res.output_tokens,
            "reasoning_tokens": res.reasoning_tokens,
            "cost_usd": round(cost, 6),
            "score": score,
            "parsed": res.parsed_json,
        }
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError, OSError) as e:
        return {"config": provider, "doc_id": doc["id"], "ok": False, "error": str(e)[:250]}


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    nv_key = os.environ["NVIDIA_API_KEY"]
    docs = GOLDEN["documents"]

    # Run all (config, doc) jobs concurrently with polite per-provider concurrency
    tasks: list[tuple[str, Any, dict[str, Any]]] = []
    for cfg in NIM_CONFIGS:
        for d in docs:
            tasks.append(("nim", cfg, d))
    for prov in ("muse_ember_1_1", "gemini_4_hydrogen"):
        for d in docs:
            tasks.append(("paid", prov, d))

    print(f"Launching {len(tasks)} golden benchmark evaluations (polite NIM concurrency=2 with 429 backoff)...", flush=True)
    results = []
    # Run paid baselines (Ember + Hydrogen) concurrently while pacing NIM at max_workers=2
    with ThreadPoolExecutor(max_workers=2) as nim_ex, ThreadPoolExecutor(max_workers=4) as paid_ex:
        futs = []
        for kind, cfg, d in tasks:
            if kind == "nim":
                futs.append(nim_ex.submit(run_nim_one, cfg, d, nv_key))
            else:
                futs.append(paid_ex.submit(run_paid_baseline, cfg, d))

        for fut in as_completed(futs):
            res = fut.result()
            # Save full parsed extraction separately; keep compact summary in list
            parsed = res.pop("parsed", None)
            if parsed is not None:
                (OUT_DIR / f"{res['config']}__{res['doc_id']}.json").write_text(
                    json.dumps(parsed, indent=2, ensure_ascii=False)
                )
            results.append(res)
            sc = res.get("score") or {}
            p = sc.get("passed", "-")
            t = sc.get("total", "-")
            print(
                f"  {res['config']:34s} | {res['doc_id']:20s} | ok={res.get('ok')!s:5s} | "
                f"{res.get('latency_s', 0):5.1f}s | {p}/{t} | err={res.get('error', '')[:40]}",
                flush=True,
            )

    results.sort(key=lambda x: (x["doc_id"], x["config"]))
    (OUT_DIR / "golden_benchmark_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False)
    )
    print(f"\nSaved {len(results)} results to {OUT_DIR / 'golden_benchmark_results.json'}")


if __name__ == "__main__":
    main()
