#!/usr/bin/env python3
"""Benchmark Qwen4-Max (DashScope) on the 6-document golden set and merge into golden_benchmark_results.json."""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
from dotenv import load_dotenv

from eval.run_golden_benchmark import (
    GOLDEN,
    OUT_DIR,
    ROOT,
    SYSTEM_PROMPT,
    USER_PROMPT_JSON,
    encode_jpeg,
    extract_json_robust,
    score_doc,
)

load_dotenv()

DASHSCOPE_URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"

QWEN_MAX_CONFIGS: list[dict[str, Any]] = [
    {
        "label": "dashscope_qwen4_max_nothink",
        "model": "qwen4-max",
        "extra_body": {"enable_thinking": False},
        "max_tokens": 12000,
    },
    {
        "label": "dashscope_qwen4_max_think",
        "model": "qwen4-max",
        "extra_body": {"enable_thinking": True},
        "max_tokens": 16000,
    },
]


def run_one(cfg: dict[str, Any], doc: dict[str, Any], api_key: str, in_rate: float, out_rate: float) -> dict[str, Any]:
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
    payload.update(cfg["extra_body"])
    t0 = time.perf_counter()
    try:
        r = httpx.post(DASHSCOPE_URL, headers=headers, json=payload, timeout=180.0)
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
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        cost = (in_tok / 1e6) * in_rate + (out_tok / 1e6) * out_rate
        parsed = extract_json_robust(content)
        score = score_doc(doc, parsed, content)
        if parsed is not None:
            (OUT_DIR / f"{cfg['label']}__{doc['id']}.json").write_text(
                json.dumps(parsed, indent=2, ensure_ascii=False)
            )
        return {
            "config": cfg["label"],
            "model": cfg["model"],
            "doc_id": doc["id"],
            "ok": True,
            "finish_reason": choice.get("finish_reason"),
            "latency_s": dt,
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "cost_usd": round(cost, 6),
            "score": score,
        }
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError, OSError) as e:
        return {
            "config": cfg["label"],
            "model": cfg["model"],
            "doc_id": doc["id"],
            "ok": False,
            "latency_s": round(time.perf_counter() - t0, 2),
            "error": str(e)[:250],
        }


def main() -> None:
    api_key = os.environ["DASHSCOPE_API_KEY"]
    # Pricing fallback updated from akshara_new/config/pricing.json after read
    in_rate = float(os.environ.get("QWEN4_MAX_IN_RATE", "1.50"))
    out_rate = float(os.environ.get("QWEN4_MAX_OUT_RATE", "4.50"))

    docs = GOLDEN["documents"]
    new_results = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(run_one, cfg, d, api_key, in_rate, out_rate) for cfg in QWEN_MAX_CONFIGS for d in docs]
        for f in as_completed(futs):
            res = f.result()
            new_results.append(res)
            sc = res.get("score") or {}
            print(
                f"  {res['config']:30s} | {res['doc_id']:20s} | ok={res.get('ok')!s:5s} | "
                f"{res.get('latency_s', 0):5.1f}s | {sc.get('passed','-')}/{sc.get('total','-')} | "
                f"${res.get('cost_usd', 0):.5f} | {res.get('error', '')[:45]}",
                flush=True,
            )

    res_path = OUT_DIR / "golden_benchmark_results.json"
    existing = [
        r for r in json.loads(res_path.read_text()) if not r["config"].startswith("dashscope_qwen4_max")
    ]
    merged = sorted(existing + new_results, key=lambda x: (x["doc_id"], x["config"]))
    res_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False))
    print(f"\nMerged {len(new_results)} Qwen4-Max results into {res_path}")


if __name__ == "__main__":
    main()
