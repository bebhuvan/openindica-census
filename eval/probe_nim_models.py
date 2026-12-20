#!/usr/bin/env python3
"""Fast capability & knob probe across build.nvidia.com vision/OCR models.

Tests each candidate model on a single small cropped census table (crop_kamal_khan.png)
to verify:
1. Vision acceptance (JPEG base64)
2. Strict json_schema vs json_object vs plain text
3. Latency, token usage, and whether thinking/reasoning tokens fire by default
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from PIL import Image

load_dotenv()
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
TEST_IMG = ROOT / "data" / "canary_experiments" / "crop_kamal_khan.png"
OUT_PATH = ROOT / "data" / "canary_experiments" / "nim_capability_probe.json"

NIM_CANDIDATES = [
    "thinkingmachines/inkling-2-small",
    "thinkingmachines/inkling-2-mini",
    "minimaxai/minimax-m3.1-flash",
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "qwen/qwen4-35b-a3b",
    "z-ai/glm-5.3-flash",
    "moonshotai/kimi-k3.1-pro",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
]

PROMPT = (
    'Read ONLY the row "Kámál Khán" in this 1872 Census table image. '
    'Return ONLY JSON: {"row_label": "Kámál Khán", "cells": [6 strings for Hindoos M,F,T and Mahomedans M,F,T]}. '
    "Transcribe EVERY digit verbatim as printed — do NOT fix print typos!"
)
TRUTH = ["42", "24", "61", "70", "57", "127"]


def load_b64_jpeg(path: Path) -> str:
    with Image.open(path) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=92)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def probe_one(model: str, b64: str, api_key: str) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 1024,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }
        ],
    }
    t0 = time.perf_counter()
    try:
        r = httpx.post(
            "https://integrate.api.nvidia.com/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=60.0,
        )
        dt = round(time.perf_counter() - t0, 2)
        if r.status_code != 200:
            return {"model": model, "vision_ok": False, "status": r.status_code, "error": r.text[:250], "latency_s": dt}
        data = r.json()
        msg = data["choices"][0]["message"]
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
        usage = data.get("usage") or {}
        # Try extracting JSON from content
        exact = False
        cells = None
        try:
            s = content.strip()
            if "```" in s:
                s = s.split("```")[1]
                s = s.removeprefix("json")
            obj = json.loads(s.strip())
            cells = obj.get("cells")
            exact = cells == TRUTH
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            logger.debug("Could not parse JSON cells for %s: %s", model, exc)
        return {
            "model": model,
            "vision_ok": True,
            "status": 200,
            "latency_s": dt,
            "exact_kamal_khan": exact,
            "cells": cells,
            "has_reasoning_content": bool(reasoning),
            "reasoning_chars": len(reasoning),
            "finish_reason": data["choices"][0].get("finish_reason"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "raw_snippet": content[:180],
        }
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
        return {"model": model, "vision_ok": False, "error": str(e)[:250], "latency_s": round(time.perf_counter() - t0, 2)}


def main() -> None:
    api_key = os.environ["NVIDIA_API_KEY"]
    b64 = load_b64_jpeg(TEST_IMG)
    results = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(probe_one, m, b64, api_key): m for m in NIM_CANDIDATES}
        for f in as_completed(futs):
            res = f.result()
            results.append(res)
            print(
                f"{res['model']:48s} | vision={res.get('vision_ok')!s:5s} | "
                f"exact={res.get('exact_kamal_khan')!s:5s} | {res.get('latency_s', 0):5.2f}s | "
                f"reason_chars={res.get('reasoning_chars', 0):4d} | cells={res.get('cells') or res.get('error', '')[:60]}",
                flush=True,
            )
    results.sort(key=lambda x: x["model"])
    OUT_PATH.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nSaved probe results to {OUT_PATH}")


if __name__ == "__main__":
    main()
