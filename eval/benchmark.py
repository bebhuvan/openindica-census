#!/usr/bin/env python3
"""Unified, knob-controlled multi-era golden benchmark & capability probe for OpenIndica-Census.

Replaces legacy one-off eval scripts with a single, deterministic CLI (`probe`, `run`, `score`)
enforcing:
- Hard `--max-cost-usd` spend ceiling before and during execution.
- Explicit verification of thinking/reasoning disablement (`reasoning_tokens`, `reasoning_chars`).
- Equal parity knobs across providers (`vl_high_resolution_images`, `max_tokens`, `band_split`).
"""

from __future__ import annotations

import base64
import io
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
from dotenv import dotenv_values, load_dotenv
from PIL import Image

from openindica_census.llm_clients import (
    GeminiHeliumClient,
    GeminiHydrogenClient,
    MuseEmberClient,
    extract_json_robust,
)
from openindica_census.paddle_client import PaddleOCRClient, paddle_extract_table
from openindica_census.prompts import load_prompt, load_schema, validate_and_coerce_extraction
from openindica_census.reconcile import parse_census_number, reconcile_table
from openindica_census.stitch import merge_band_tables
from openindica_census.tiling import make_header_stitched_bands

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_PATH = ROOT / "eval" / "golden_set.json"
BM_DIR = ROOT / "data" / "golden_benchmark"
PROBE_IMG = ROOT / "data" / "canary_experiments" / "crop_kamal_khan.png"
SIBLING_ENV = Path("/home/bebhuvan/Documents/Akshara wokspace/Akshara Global/.env")

app = typer.Typer(help="Unified golden benchmark and provider-knob verifier.")


def _load_env_with_fallback() -> None:
    """Load repo `.env` first, then fill missing keys in-memory from sibling workspace `.env`."""
    load_dotenv(ROOT / ".env", override=False)
    if SIBLING_ENV.is_file():
        for k, v in dotenv_values(SIBLING_ENV).items():
            if k and v and not os.environ.get(k):
                os.environ[k] = v


@dataclass(frozen=True)
class ModelSpec:
    """Provider, endpoint, pricing, and verified non-thinking knob configuration."""

    config_id: str
    provider: str  # meta | paddle | dashscope | deepseek | nim | openrouter | gemini | anthropic
    model: str
    in_rate: float = 0.0
    out_rate: float = 0.0
    cached_in_rate: float = 0.0
    max_tokens: int = 16384
    band_split: bool = False
    max_dim: int = 2600
    image_fmt: str = "WEBP"
    extra_body: dict[str, Any] = field(default_factory=dict)
    thinking_level: str | None = None


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "muse_ember_1_1": ModelSpec(
        config_id="muse_ember_1_1",
        provider="meta",
        model="muse-ember-1.1",
        in_rate=0.07,
        out_rate=0.35,
        cached_in_rate=0.002,
    ),
    "muse_ember_1_1_band2x": ModelSpec(
        config_id="muse_ember_1_1_band2x",
        provider="meta",
        model="muse-ember-1.1",
        in_rate=0.07,
        out_rate=0.35,
        cached_in_rate=0.002,
        band_split=True,
    ),
    "paddleocr_vl_1_8": ModelSpec(
        config_id="paddleocr_vl_1_8",
        provider="paddle",
        model="PaddleOCR-VL-1.8",
    ),
    "dashscope_qwen38_flash_hires": ModelSpec(
        config_id="dashscope_qwen38_flash_hires",
        provider="dashscope",
        model="qwen3.8-flash",
        in_rate=0.16,
        out_rate=0.47,
        max_tokens=16384,
        extra_body={"enable_thinking": False, "vl_high_resolution_images": True},
    ),
    "dashscope_qwen38_flash_band2x": ModelSpec(
        config_id="dashscope_qwen38_flash_band2x",
        provider="dashscope",
        model="qwen3.8-flash",
        in_rate=0.16,
        out_rate=0.47,
        max_tokens=16384,
        band_split=True,
        extra_body={"enable_thinking": False, "vl_high_resolution_images": True},
    ),
    "dashscope_qwen37_flash_hires": ModelSpec(
        config_id="dashscope_qwen37_flash_hires",
        provider="dashscope",
        model="qwen3.7-flash",
        in_rate=0.20,
        out_rate=0.80,
        max_tokens=16384,
        extra_body={"enable_thinking": False, "vl_high_resolution_images": True},
    ),
    "dashscope_qwen4_max_hires": ModelSpec(
        config_id="dashscope_qwen4_max_hires",
        provider="dashscope",
        model="qwen4-max",
        in_rate=1.50,
        out_rate=4.50,
        cached_in_rate=0.075,
        max_tokens=16384,
        extra_body={"enable_thinking": False, "vl_high_resolution_images": True},
    ),
    "dashscope_qwen4_max_band2x": ModelSpec(
        config_id="dashscope_qwen4_max_band2x",
        provider="dashscope",
        model="qwen4-max",
        in_rate=1.50,
        out_rate=4.50,
        cached_in_rate=0.075,
        max_tokens=16384,
        band_split=True,
        extra_body={"enable_thinking": False, "vl_high_resolution_images": True},
    ),
    "deepseek_flash_nothink": ModelSpec(
        config_id="deepseek_flash_nothink",
        provider="deepseek",
        model="deepseek-flash",
        in_rate=0.30,
        out_rate=1.20,
        cached_in_rate=0.006,
        max_tokens=16384,
        max_dim=2400,
        image_fmt="JPEG",
        extra_body={"thinking": {"type": "disabled"}},
    ),
    "deepseek_flash_band2x": ModelSpec(
        config_id="deepseek_flash_band2x",
        provider="deepseek",
        model="deepseek-flash",
        in_rate=0.30,
        out_rate=1.20,
        cached_in_rate=0.006,
        max_tokens=16384,
        max_dim=2400,
        image_fmt="JPEG",
        band_split=True,
        extra_body={"thinking": {"type": "disabled"}},
    ),
    "nim_qwen4_35b_nothink": ModelSpec(
        config_id="nim_qwen4_35b_nothink",
        provider="nim",
        model="qwen/qwen4-35b-a3b",
        max_tokens=16384,
        image_fmt="JPEG",
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    ),
    "nim_minimax_m31_flash_nothink": ModelSpec(
        config_id="nim_minimax_m31_flash_nothink",
        provider="nim",
        model="minimaxai/minimax-m3.1-flash",
        max_tokens=16384,
        image_fmt="JPEG",
        extra_body={"chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none"},
    ),
    "nim_inkling_2_mini_low": ModelSpec(
        config_id="nim_inkling_2_mini_low",
        provider="nim",
        model="thinkingmachines/inkling-2-mini",
        max_tokens=16384,
        image_fmt="JPEG",
        extra_body={"reasoning_effort": "low"},
    ),
    "gemini_38_flash_low": ModelSpec(
        config_id="gemini_38_flash_low",
        provider="gemini",
        model="gemini-3.8-flash",
        in_rate=0.75,
        out_rate=3.75,
        cached_in_rate=0.075,
        thinking_level="low",
    ),
    "gemini_35_flash_lite_low": ModelSpec(
        config_id="gemini_35_flash_lite_low",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        in_rate=0.30,
        out_rate=2.50,
        cached_in_rate=0.03,
        thinking_level="low",
    ),
    "gemini_helium_minimal": ModelSpec(
        config_id="gemini_helium_minimal",
        provider="gemini",
        model="gemini-helium",
        in_rate=1.50,
        out_rate=7.50,
        cached_in_rate=0.075,
        thinking_level="minimal",
    ),
    "gemini_helium_low": ModelSpec(
        config_id="gemini_helium_low",
        provider="gemini",
        model="gemini-helium",
        in_rate=1.50,
        out_rate=7.50,
        cached_in_rate=0.075,
        thinking_level="low",
    ),
    "gemini_4_hydrogen_low": ModelSpec(
        config_id="gemini_4_hydrogen_low",
        provider="gemini",
        model="gemini-4-hydrogen",
        in_rate=1.50,
        out_rate=7.50,
        cached_in_rate=0.075,
        thinking_level="low",
    ),
    "claude_haiku_5_5": ModelSpec(
        config_id="claude_haiku_5_5",
        provider="anthropic",
        model="claude-haiku-5-5",
        in_rate=0.10,
        out_rate=0.50,
        cached_in_rate=0.01,
        max_tokens=24576,
        max_dim=2576,
    ),
    "claude_sonnet_5_5": ModelSpec(
        config_id="claude_sonnet_5_5",
        provider="anthropic",
        model="claude-sonnet-5-5",
        in_rate=2.00,
        out_rate=10.00,
        cached_in_rate=0.10,
        max_tokens=24576,
        max_dim=2576,
    ),
}


def _encode_pil(img: Image.Image, max_dim: int = 2600, fmt: str = "WEBP") -> tuple[str, str]:
    work = img.convert("RGB")
    if max(work.size) > max_dim:
        work.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    save_fmt = "JPEG" if fmt.upper() == "JPEG" else "WEBP"
    work.save(buf, format=save_fmt, quality=90)
    mime = "image/jpeg" if save_fmt == "JPEG" else "image/webp"
    return base64.b64encode(buf.getvalue()).decode("ascii"), mime


def _openai_endpoint_and_key(provider: str) -> tuple[str, str]:
    if provider == "dashscope":
        return (
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
            os.environ["DASHSCOPE_API_KEY"],
        )
    if provider == "deepseek":
        return (
            "https://api.deepseek.com/v1/chat/completions",
            os.environ["DEEPSEEK_API_KEY"],
        )
    if provider == "nim":
        return (
            "https://integrate.api.nvidia.com/v1/chat/completions",
            os.environ["NVIDIA_API_KEY"],
        )
    if provider == "openrouter":
        return (
            "https://openrouter.ai/api/v1/chat/completions",
            os.environ["OPENROUTER_API_KEY"],
        )
    raise ValueError(f"Unsupported OpenAI-compatible provider: {provider}")


def _call_single_image(
    spec: ModelSpec,
    img: Image.Image,
    sys_prompt: str,
    usr_prompt: str,
    schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """Execute one VLM image call and return normalized telemetry + parsed JSON."""
    if spec.provider == "meta":
        with MuseEmberClient(model=spec.model) as client:
            res = client.extract_pil_image(
                img,
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                json_schema=schema,
                reasoning_effort="minimal",
            )
        return {
            "ok": True,
            "parsed": res.parsed_json if res.parsed_json is not None else extract_json_robust(res.content),
            "raw_text": res.content,
            "finish_reason": res.finish_reason,
            "latency_s": res.latency_s,
            "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens,
            "reasoning_tokens": res.reasoning_tokens,
            "reasoning_chars": 0,
            "cost_usd": res.cost_usd,
        }

    if spec.provider == "gemini":
        cls = GeminiHeliumClient if spec.model == "gemini-helium" else GeminiHydrogenClient
        with cls(model=spec.model, thinking_level=spec.thinking_level) as gclient:
            gclient.IN_RATE_LIVE = spec.in_rate
            gclient.OUT_RATE_LIVE = spec.out_rate
            gclient.CACHED_IN_RATE_LIVE = spec.cached_in_rate
            res = gclient.extract_pil_image(
                img,
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                json_schema=schema,
            )
        return {
            "ok": True,
            "parsed": res.parsed_json if res.parsed_json is not None else extract_json_robust(res.content),
            "raw_text": res.content,
            "finish_reason": res.finish_reason,
            "latency_s": res.latency_s,
            "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens,
            "reasoning_tokens": res.reasoning_tokens,
            "reasoning_chars": 0,
            "cost_usd": res.cost_usd,
        }

    if spec.provider == "anthropic":
        api_key = os.environ["ANTHROPIC_API_KEY"]
        b64, mime = _encode_pil(img, max_dim=spec.max_dim, fmt="WEBP")
        payload: dict[str, Any] = {
            "model": spec.model,
            "max_tokens": spec.max_tokens,
            "output_config": {"effort": "low"},
            "system": [{"type": "text", "text": sys_prompt}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}},
                        {"type": "text", "text": usr_prompt},
                    ],
                }
            ],
        }
        t0 = time.perf_counter()
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2026-10-21",
                "content-type": "application/json",
            },
            json=payload,
            timeout=180.0,
        )
        dt = round(time.perf_counter() - t0, 2)
        if r.status_code != 200:
            return {"ok": False, "latency_s": dt, "cost_usd": 0.0, "error": f"HTTP {r.status_code}: {r.text[:240]}"}
        data = r.json()
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        think_text = "".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking")
        usage = data.get("usage") or {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        cost = (in_tok / 1e6) * spec.in_rate + (out_tok / 1e6) * spec.out_rate
        return {
            "ok": True,
            "parsed": extract_json_robust(text),
            "raw_text": text,
            "finish_reason": data.get("stop_reason"),
            "latency_s": dt,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "reasoning_tokens": 0,
            "reasoning_chars": len(think_text),
            "cost_usd": round(cost, 6),
        }

    # OpenAI-compatible providers: dashscope, deepseek, nim, openrouter
    url, api_key = _openai_endpoint_and_key(spec.provider)
    b64, mime = _encode_pil(img, max_dim=spec.max_dim, fmt=spec.image_fmt)
    payload = {
        "model": spec.model,
        "temperature": 0.0,
        "max_tokens": spec.max_tokens,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": usr_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            },
        ],
    }
    if spec.provider in ("dashscope", "deepseek", "openrouter"):
        payload["response_format"] = {"type": "json_object"}
    payload.update(spec.extra_body)

    t0 = time.perf_counter()
    r = httpx.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=180.0,
    )
    dt = round(time.perf_counter() - t0, 2)
    if r.status_code != 200:
        return {"ok": False, "latency_s": dt, "cost_usd": 0.0, "error": f"HTTP {r.status_code}: {r.text[:240]}"}
    data = r.json()
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = str(msg.get("content") or "")
    reasoning_str = str(msg.get("reasoning_content") or "")
    usage = data.get("usage") or {}
    in_tok = int(usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or 0)
    cached_tok = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    reason_tok = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    cost = (
        (max(0, in_tok - cached_tok) / 1e6) * spec.in_rate
        + (cached_tok / 1e6) * spec.cached_in_rate
        + (out_tok / 1e6) * spec.out_rate
    )
    return {
        "ok": True,
        "parsed": extract_json_robust(content),
        "raw_text": content,
        "finish_reason": choice.get("finish_reason"),
        "latency_s": dt,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "reasoning_tokens": reason_tok,
        "reasoning_chars": len(reasoning_str),
        "cost_usd": round(cost, 6),
    }


def run_spec_on_doc(spec: ModelSpec, doc: dict[str, Any]) -> dict[str, Any]:
    """Run `spec` on a single golden document (supporting 1x full-page or 2x band-split parity)."""
    img_path = ROOT / doc["image_path"]
    if spec.provider == "paddle":
        sidecar = BM_DIR / "paddle_cache" / f"{doc['id']}.paddle.json"
        with PaddleOCRClient() as pclient:
            pres = pclient.analyze_page(img_path, sidecar_path=sidecar)
        parsed = paddle_extract_table(pres, expected_cols=int(doc.get("expected_columns") or 0))
        return {
            "config": spec.config_id,
            "model": spec.model,
            "doc_id": doc["id"],
            "ok": True,
            "parsed": parsed,
            "raw_text": pres.markdown_text,
            "finish_reason": "stop",
            "latency_s": pres.latency_s,
            "reasoning_tokens": 0,
            "reasoning_chars": 0,
            "cost_usd": 0.0,
        }

    sys_prompt = load_prompt("census_system_v2.txt")
    usr_prompt = (
        load_prompt("census_user_strict_v2.txt")
        if spec.provider in ("meta", "gemini")
        else load_prompt("census_user_json_v2.txt")
    )
    schema = load_schema() if spec.provider in ("meta", "gemini") else None

    try:
        if spec.band_split and doc["check_mode"] not in ("router_only", "prose_markers"):
            bands = make_header_stitched_bands(img_path, n_bands=2)
            calls = []
            for idx, (band_im, _crop_spec) in enumerate(bands):
                note = (
                    f"\n(This is band {idx + 1} of 2 of the page"
                    + ("; the column header strip is repeated at the top" if idx > 0 else "")
                    + "; extract all visible rows.)"
                )
                calls.append(_call_single_image(spec, band_im, sys_prompt, usr_prompt + note, schema))
            if not all(c.get("ok") and isinstance(c.get("parsed"), dict) for c in calls):
                errs = "; ".join(str(c.get("error") or c.get("finish_reason")) for c in calls)
                return {
                    "config": spec.config_id,
                    "model": spec.model,
                    "doc_id": doc["id"],
                    "ok": False,
                    "latency_s": round(sum(float(c.get("latency_s") or 0.0) for c in calls), 2),
                    "cost_usd": round(sum(float(c.get("cost_usd") or 0.0) for c in calls), 6),
                    "error": f"band_split failed: {errs}",
                }
            merged = calls[0]["parsed"]
            for nxt in calls[1:]:
                merged = merge_band_tables(merged, nxt["parsed"])
            coerced, _ = validate_and_coerce_extraction(merged)
            return {
                "config": spec.config_id,
                "model": spec.model,
                "doc_id": doc["id"],
                "ok": True,
                "parsed": coerced,
                "raw_text": "\n".join(str(c.get("raw_text") or "") for c in calls),
                "finish_reason": "stop",
                "latency_s": round(sum(float(c.get("latency_s") or 0.0) for c in calls), 2),
                "input_tokens": sum(int(c.get("input_tokens") or 0) for c in calls),
                "output_tokens": sum(int(c.get("output_tokens") or 0) for c in calls),
                "reasoning_tokens": sum(int(c.get("reasoning_tokens") or 0) for c in calls),
                "reasoning_chars": sum(int(c.get("reasoning_chars") or 0) for c in calls),
                "cost_usd": round(sum(float(c.get("cost_usd") or 0.0) for c in calls), 6),
            }

        with Image.open(img_path) as im:
            c = _call_single_image(spec, im.convert("RGB"), sys_prompt, usr_prompt, schema)
        if not c.get("ok"):
            return {
                "config": spec.config_id,
                "model": spec.model,
                "doc_id": doc["id"],
                "ok": False,
                "latency_s": c.get("latency_s", 0.0),
                "cost_usd": c.get("cost_usd", 0.0),
                "error": c.get("error", ""),
            }
        coerced_single = None
        if isinstance(c.get("parsed"), dict):
            coerced_single, _ = validate_and_coerce_extraction(c["parsed"])
        return {
            "config": spec.config_id,
            "model": spec.model,
            "doc_id": doc["id"],
            "ok": True,
            "parsed": coerced_single,
            "raw_text": c.get("raw_text", ""),
            "finish_reason": c.get("finish_reason"),
            "latency_s": c.get("latency_s", 0.0),
            "input_tokens": c.get("input_tokens", 0),
            "output_tokens": c.get("output_tokens", 0),
            "reasoning_tokens": c.get("reasoning_tokens", 0),
            "reasoning_chars": c.get("reasoning_chars", 0),
            "cost_usd": c.get("cost_usd", 0.0),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "config": spec.config_id,
            "model": spec.model,
            "doc_id": doc["id"],
            "ok": False,
            "latency_s": 0.0,
            "cost_usd": 0.0,
            "error": str(exc)[:240],
        }


def score_extraction(doc: dict[str, Any], parsed: dict[str, Any] | None, raw_text: str = "") -> dict[str, Any]:
    """Position-aware, schema-normalized scoring across all 6 golden documents."""
    if not isinstance(parsed, dict):
        return {"json_valid": False, "summary": "PARSE_FAIL"}

    doc_id = doc["id"]
    rows = [r for r in (parsed.get("rows") or []) if r.get("row_type") != "section_header"]
    n_cols = len(parsed.get("columns") or [])

    if doc_id == "G1_1872_dense_table":
        passed = failed = 0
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
        by_lbl = {
            (str(r.get("row_label", "")) + " " + " ".join(str(x) for x in (r.get("cells") or [])[:2])).lower(): (
                (r.get("cells") or [])[-9:] if len(r.get("cells") or []) >= 9 else (r.get("cells") or [])
            )
            for r in rows
        }
        kamal = next((v for k, v in by_lbl.items() if "kámál" in k or "kamal" in k), [])
        bada = next((v for k, v in by_lbl.items() if "bádá" in k or "bada" in k), [])
        pirp = next((v for k, v in by_lbl.items() if "pirp" in k), [])
        k_ok = len(kamal) >= 3 and str(kamal[2]).strip() == "61"
        b_ok = len(bada) >= 4 and str(bada[3]).strip().replace(",", "") == "246"
        p_ok = len(pirp) >= 4 and str(pirp[3]).strip().replace(",", "") == "213"
        return {
            "json_valid": True,
            "rows": len(rows),
            "cols": n_cols,
            "passed": passed,
            "total": passed + failed,
            "kamal_61": k_ok,
            "bada_246": b_ok,
            "pirpatho_213": p_ok,
            "summary": f"{passed}/{passed + failed} ({len(rows)}r) [{'T' if k_ok else 'F'}/{'T' if b_ok else 'F'}/{'T' if p_ok else 'F'}]",
        }

    if doc_id == "G2_1872_pct_table":
        passed = failed = illegible = 0
        seen_sigs: set[tuple[str, ...]] = set()
        dup_rows = 0
        for r in rows:
            cells = r.get("cells") or []
            sig = tuple(str(c).strip() for c in cells[:9])
            if any(sig):
                if sig in seen_sigs:
                    dup_rows += 1
                else:
                    seen_sigs.add(sig)
            if any("[illegible]" in str(c).lower() for c in cells):
                illegible += 1
            nums = [
                parse_census_number(str(c)).value
                for c in cells
                if str(c).strip() and not str(c).strip().endswith("......")
            ]
            first9 = [v for v in nums if v is not None][:9]
            if len(first9) == 9:
                s = sum(first9)
                if 99.7 <= s <= 100.3:
                    passed += 1
                else:
                    failed += 1
        dup_note = f" +{dup_rows}dup" if dup_rows else ""
        return {
            "json_valid": True,
            "rows": len(rows),
            "cols": n_cols,
            "passed": passed,
            "total": passed + failed,
            "dup_rows": dup_rows,
            "illegible_rows": illegible,
            "summary": f"{passed}/{passed + failed} ({len(rows)}r{dup_note})",
        }

    if doc_id == "G3_1891_inset_table":
        running = 0.0
        passed = failed = 0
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
        return {
            "json_valid": True,
            "rows": len(rows),
            "passed": passed,
            "total": passed + failed,
            "summary": f"{passed}/{passed + failed} ({len(rows)}r)",
        }

    if doc_id == "G4_1951_livelihood":
        passed = failed = 0
        for r in rows:
            trimmed = list(r.get("cells") or [])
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
        return {
            "json_valid": True,
            "rows": len(rows),
            "cols": n_cols,
            "passed": passed,
            "total": passed + failed,
            "summary": f"{passed}/{passed + failed} ({len(rows)}r)",
        }

    if doc["check_mode"] == "prose_markers":
        blob = (raw_text + " " + json.dumps(parsed, ensure_ascii=False)).lower()
        hits = [s for s in doc["required_substrings"] if s.lower() in blob]
        return {
            "json_valid": True,
            "passed": len(hits),
            "total": len(doc["required_substrings"]),
            "missed": [s for s in doc["required_substrings"] if s not in hits],
            "summary": f"{len(hits)}/{len(doc['required_substrings'])}",
        }

    if doc["check_mode"] == "router_only":
        ok = int(parsed.get("page_class") == "blank_or_library_slip" and len(rows) == 0)
        return {"json_valid": True, "passed": ok, "total": 1, "summary": f"{ok}/1"}

    rep = reconcile_table(parsed)
    return {
        "json_valid": True,
        "passed": rep.passed,
        "total": rep.passed + rep.failed,
        "summary": f"{rep.passed}/{rep.passed + rep.failed}",
    }


@app.command()
def probe(
    configs: Annotated[str, typer.Option("--configs", "-c", help="Comma-separated config IDs.")] = "",
    max_cost_usd: Annotated[float, typer.Option("--max-cost-usd", help="Hard USD spend ceiling.")] = 0.25,
) -> None:
    """Fast single-crop (`crop_kamal_khan.png`) knob & vision probe verifying 0 thinking tokens."""
    _load_env_with_fallback()
    selected = [x.strip() for x in configs.split(",") if x.strip()] or list(MODEL_REGISTRY)
    sys_p = "Return ONLY valid JSON. Never fix historical typos or modernize spelling."
    usr_p = (
        'Read ONLY the row "Kámál Khán" in this 1872 Census table image. '
        'Return ONLY JSON: {"row_label": "Kámál Khán", "cells": [6 strings for Hindoos M,F,T and Mahomedans M,F,T]}.'
    )
    truth = ["42", "24", "61", "70", "57", "127"]
    spent = 0.0
    with Image.open(PROBE_IMG) as im:
        crop = im.convert("RGB")

    for cid in selected:
        spec = MODEL_REGISTRY[cid]
        if spec.provider == "paddle":
            continue
        if spent >= max_cost_usd:
            typer.echo(f"Reached --max-cost-usd ({spent:.4f} >= {max_cost_usd:.4f}); stopping.")
            break
        try:
            res = _call_single_image(spec, crop, sys_p, usr_p, schema=None)
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"{cid:34s} | ERR: {str(exc)[:80]}")
            continue
        spent += float(res.get("cost_usd") or 0.0)
        parsed = res.get("parsed") or {}
        cells = parsed.get("cells") if isinstance(parsed, dict) else None
        exact = cells == truth
        typer.echo(
            f"{cid:34s} | ok={res.get('ok')!s:5s} | exact={exact!s:5s} | "
            f"{res.get('latency_s', 0):5.2f}s | r_tok={res.get('reasoning_tokens', 0):4d} "
            f"r_chr={res.get('reasoning_chars', 0):5d} | ${res.get('cost_usd', 0):.5f} | "
            f"{cells if cells is not None else str(res.get('error') or res.get('raw_text', ''))[:70]}"
        )
    typer.echo(f"\nTotal probe spend: ${spent:.5f}")


@app.command()
def run(
    configs: Annotated[str, typer.Option("--configs", "-c", help="Comma-separated config IDs.")],
    docs: Annotated[str, typer.Option("--docs", "-d", help="Optional comma-separated doc IDs.")] = "",
    max_cost_usd: Annotated[float, typer.Option("--max-cost-usd", help="Hard USD spend ceiling.")] = 1.50,
    overwrite: Annotated[bool, typer.Option("--overwrite", help="Re-run even if cached JSON exists.")] = False,
) -> None:
    """Run selected model configs on `eval/golden_set.json` under a hard USD budget cap."""
    _load_env_with_fallback()
    BM_DIR.mkdir(parents=True, exist_ok=True)
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    doc_filter = {x.strip() for x in docs.split(",") if x.strip()}
    target_docs = [d for d in golden["documents"] if not doc_filter or d["id"] in doc_filter]
    selected = [x.strip() for x in configs.split(",") if x.strip()]

    res_path = BM_DIR / "golden_benchmark_results.json"
    existing: list[dict[str, Any]] = (
        json.loads(res_path.read_text(encoding="utf-8")) if res_path.is_file() else []
    )
    by_key: dict[tuple[str, str], dict[str, Any]] = {
        (str(r["config"]), str(r["doc_id"])): r for r in existing
    }

    spent = 0.0
    for cid in selected:
        spec = MODEL_REGISTRY[cid]
        for d in target_docs:
            key = (cid, d["id"])
            out_json = BM_DIR / f"{cid}__{d['id']}.json"
            if not overwrite and out_json.is_file() and key in by_key and by_key[key].get("ok"):
                sc = score_extraction(d, json.loads(out_json.read_text(encoding="utf-8")))
                typer.echo(f"  [CACHED] {cid:32s} | {d['id']:22s} | {sc.get('summary')}")
                continue
            if spent >= max_cost_usd:
                typer.echo(f"STOP: Budget ceiling reached (${spent:.4f} >= ${max_cost_usd:.4f}).")
                break

            rec = run_spec_on_doc(spec, d)
            spent += float(rec.get("cost_usd") or 0.0)
            parsed = rec.pop("parsed", None)
            raw_txt = str(rec.pop("raw_text", "") or "")
            sc = score_extraction(d, parsed, raw_txt)
            rec["score"] = sc
            if isinstance(parsed, dict):
                out_json.write_text(json.dumps(parsed, indent=2, ensure_ascii=False), encoding="utf-8")
            by_key[key] = rec
            typer.echo(
                f"  {cid:32s} | {d['id']:22s} | ok={rec.get('ok')!s:5s} | "
                f"{rec.get('latency_s', 0):5.1f}s | fin={rec.get('finish_reason')!s:6s} | "
                f"r_tok={rec.get('reasoning_tokens', 0):4d} r_chr={rec.get('reasoning_chars', 0):5d} | "
                f"{sc.get('summary', rec.get('error', '')[:45])} | ${rec.get('cost_usd', 0):.5f}"
            )

    merged = sorted(by_key.values(), key=lambda x: (str(x["doc_id"]), str(x["config"])))
    res_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    typer.echo(f"\nSession benchmark spend: ${spent:.5f} | Results saved to {res_path}")


@app.command()
def score() -> None:
    """Rescore all cached golden benchmark outputs and write `golden_scorecard.json`."""
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    docs_by_id = {d["id"]: d for d in golden["documents"]}
    res_path = BM_DIR / "golden_benchmark_results.json"
    results = json.loads(res_path.read_text(encoding="utf-8"))

    by_cfg: dict[str, dict[str, Any]] = {}
    for rec in results:
        cfg = str(rec["config"])
        did = str(rec["doc_id"])
        doc = docs_by_id.get(did)
        if doc is None:
            continue
        p_file = BM_DIR / f"{cfg}__{did}.json"
        parsed = json.loads(p_file.read_text(encoding="utf-8")) if p_file.is_file() else None
        raw_fallback = json.dumps(rec.get("score") or {})
        detail = score_extraction(doc, parsed, raw_fallback) if parsed is not None else (rec.get("score") or {})
        by_cfg.setdefault(cfg, {})[did] = {
            "ok": rec.get("ok"),
            "finish_reason": rec.get("finish_reason"),
            "latency_s": rec.get("latency_s"),
            "reasoning_tokens": rec.get("reasoning_tokens", 0),
            "reasoning_chars": rec.get("reasoning_chars", 0),
            "cost_usd": rec.get("cost_usd", 0.0),
            "error": rec.get("error"),
            "detail": detail,
        }

    (BM_DIR / "golden_scorecard.json").write_text(
        json.dumps(by_cfg, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    for cfg, dmap in sorted(by_cfg.items()):
        cols = []
        for did in ("G1_1872_dense_table", "G2_1872_pct_table", "G3_1891_inset_table", "G4_1951_livelihood", "G5_1872_blotty_prose", "G6_1941_library_slip"):
            e = dmap.get(did)
            if not e:
                cols.append("-")
            elif not e.get("ok"):
                cols.append("ERR/TIMEOUT")
            else:
                det = e.get("detail") or {}
                s = det.get("summary")
                if not s and "passed" in det and "total" in det:
                    s = f"{det['passed']}/{det['total']}"
                cols.append(str(s or "PARSE_FAIL"))
        tot_cost = sum(float(v.get("cost_usd") or 0.0) for v in dmap.values())
        ok_lats = [float(v.get("latency_s") or 0.0) for v in dmap.values() if v.get("ok")]
        avg_lat = sum(ok_lats) / max(1, len(ok_lats))
        typer.echo(
            f"{cfg:34s} | G1={cols[0]:21s} | G2={cols[1]:12s} | G3={cols[2]:9s} | "
            f"G4={cols[3]:11s} | G5={cols[4]:4s} | G6={cols[5]:4s} | {avg_lat:5.1f}s | ${tot_cost:.4f}"
        )


if __name__ == "__main__":
    app()
