"""Vision-Language Model clients enforcing OpenIndica empirical invariants.

Key invariants (verified in OpenIndica EMBER_PLAYBOOK.md & OpenIndica-Census MODEL_ROUTING.md):
- Muse Ember 1.1: ALWAYS set reasoning_effort="minimal" explicitly, temperature=0.0, detail="high".
- Adaptive half-page band-splitting: When a dense/wide table triggers finish_reason=="length"
  or has low math pass rate due to the ~4,049 visual-token cap, split the page into overlapping
  top/bottom bands (stitching the column header strip onto the bottom band) so EACH band gets
  the full ~4,049 visual tokens (2x effective resolution) and half the output tokens.
- Qwen4-Max (DashScope): ALWAYS set enable_thinking=False for archival tables (2x faster,
  37% cheaper, higher accuracy, prevents truncation).
- Gemini 4 Hydrogen: Auto-strip `additionalProperties` from v1beta responseSchema.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import httpx
from dotenv import load_dotenv
from PIL import Image, ImageFilter

load_dotenv()


@dataclass
class ExtractionResult:
    model: str
    content: str
    parsed_json: dict[str, Any] | None
    finish_reason: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    latency_s: float
    cost_usd: float
    raw_response: dict[str, Any]


def extract_json_robust(text: str) -> dict[str, Any] | None:
    """Parse JSON even if wrapped in markdown fences or preceded by stray think tags."""
    s = text.strip()
    if not s:
        return None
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


def encode_pil_image(
    img: Image.Image,
    fmt: str = "WEBP",
    quality: int = 92,
    upscale: float = 1.0,
    sharpen: bool = False,
) -> tuple[str, tuple[int, int]]:
    work = img.convert("RGB")
    if upscale != 1.0:
        new_size = (round(work.width * upscale), round(work.height * upscale))
        work = work.resize(new_size, Image.Resampling.LANCZOS)
    if sharpen:
        work = work.filter(ImageFilter.UnsharpMask(radius=1.0, percent=120, threshold=2))
    buf = io.BytesIO()
    work.save(buf, format=fmt, quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii"), work.size


def encode_image_webp(
    image_path: Path,
    crop_box_px: tuple[int, int, int, int] | None = None,
    upscale: float = 1.0,
    sharpen: bool = False,
) -> tuple[str, tuple[int, int]]:
    """Load an image, optionally crop (left, top, right, bottom) and upscale, return base64 WebP."""
    with Image.open(image_path) as im:
        img = im.convert("RGB")
        if crop_box_px is not None:
            left, top, right, bottom = crop_box_px
            w, h = img.size
            box = (max(0, left), max(0, top), min(w, right), min(h, bottom))
            img = img.crop(box)
        return encode_pil_image(img, fmt="WEBP", quality=92, upscale=upscale, sharpen=sharpen)


def make_header_stitched_bands(
    image_path: Path,
    header_frac: float = 0.22,
    split_frac: float = 0.56,
    overlap_frac: float = 0.04,
) -> tuple[Image.Image, Image.Image]:
    """Create (top_band, bottom_band_with_header) so Ember gets 2x visual token resolution.

    Top band covers [0 .. split_frac + overlap_frac].
    Bottom band stitches [0 .. header_frac] on top of [split_frac - overlap_frac .. 1.0]
    so the model always sees the exact column headers while reading the lower half.
    """
    with Image.open(image_path) as im:
        img = im.convert("RGB")
        w, h = img.size
        y_hdr = round(h * header_frac)
        y_split = round(h * split_frac)
        y_ov = round(h * overlap_frac)

        top_band = img.crop((0, 0, w, min(h, y_split + y_ov)))
        hdr_strip = img.crop((0, 0, w, y_hdr))
        bot_body = img.crop((0, max(y_hdr, y_split - y_ov), w, h))

        bottom_band = Image.new("RGB", (w, hdr_strip.height + bot_body.height), (255, 255, 255))
        bottom_band.paste(hdr_strip, (0, 0))
        bottom_band.paste(bot_body, (0, hdr_strip.height))
        return top_band, bottom_band


def merge_band_tables(top: dict[str, Any], bottom: dict[str, Any]) -> dict[str, Any]:
    """Merge top-half and bottom-half extracted tables, deduplicating overlapping rows."""
    top_rows = list(top.get("rows") or [])
    bot_rows = list(bottom.get("rows") or [])

    # Deduplicate overlap by (row_label_lower, tuple(cells)) against last 8 rows of top
    seen_tail = {
        (str(r.get("row_label", "")).strip().lower(), tuple(str(c).strip() for c in (r.get("cells") or [])))
        for r in top_rows[-10:]
    }
    merged_rows = list(top_rows)
    for r in bot_rows:
        sig = (
            str(r.get("row_label", "")).strip().lower(),
            tuple(str(c).strip() for c in (r.get("cells") or [])),
        )
        if sig in seen_tail:
            continue
        merged_rows.append(r)

    # Re-index sequentially
    for idx, r in enumerate(merged_rows):
        r["row_index"] = idx

    merged = dict(top)
    merged["rows"] = merged_rows
    merged["footnotes"] = list(dict.fromkeys(list(top.get("footnotes") or []) + list(bottom.get("footnotes") or [])))
    return merged


class MuseEmberClient:
    """Meta Muse Ember 1.1 client with strict archival guardrails and retry/backoff."""

    IN_RATE = 0.07
    CACHED_IN_RATE = 0.002
    OUT_RATE = 0.35

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.api_key = api_key or os.environ["META_API_KEY"]
        self.base_url = (base_url or os.environ.get("META_API_BASE_URL", "https://api.meta.ai/v1")).rstrip("/")
        self.model = model or os.environ.get("META_MODEL", "muse-ember-1.1")
        self._client = httpx.Client(
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self._client.close()

    def _call_b64(
        self,
        b64_webp: str,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "census_extraction",
        detail: str = "high",
        reasoning_effort: str = "minimal",
        max_retries: int = 3,
    ) -> ExtractionResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.0,
            "reasoning_effort": reasoning_effort,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/webp;base64,{b64_webp}",
                                "detail": detail,
                            },
                        },
                    ],
                },
            ],
        }
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                },
            }

        resp = None
        t0 = time.perf_counter()
        for attempt in range(max_retries):
            t0 = time.perf_counter()
            resp = self._client.post(f"{self.base_url}/chat/completions", json=payload)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            resp.raise_for_status()
            break
        assert resp is not None
        latency = time.perf_counter() - t0
        data = resp.json()

        choice = data["choices"][0]
        finish_reason = choice.get("finish_reason") or "unknown"
        content = choice.get("message", {}).get("content") or ""
        usage = data.get("usage", {})
        prompt_details = usage.get("prompt_tokens_details") or {}
        comp_details = usage.get("completion_tokens_details") or {}

        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        cached_tok = int(prompt_details.get("cached_tokens", 0))
        reason_tok = int(comp_details.get("reasoning_tokens", 0))
        cost = (
            ((in_tok - cached_tok) / 1e6) * self.IN_RATE
            + (cached_tok / 1e6) * self.CACHED_IN_RATE
            + (out_tok / 1e6) * self.OUT_RATE
        )

        parsed = extract_json_robust(content) if (json_schema is not None and content.strip()) else None

        return ExtractionResult(
            model=self.model,
            content=content,
            parsed_json=parsed,
            finish_reason=finish_reason,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cached_tok,
            reasoning_tokens=reason_tok,
            latency_s=round(latency, 3),
            cost_usd=round(cost, 6),
            raw_response=data,
        )

    def extract_image(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "census_extraction",
        detail: str = "high",
        reasoning_effort: str = "minimal",
        crop_box_px: tuple[int, int, int, int] | None = None,
        upscale: float = 1.0,
        sharpen: bool = False,
    ) -> ExtractionResult:
        b64, _ = encode_image_webp(
            image_path, crop_box_px=crop_box_px, upscale=upscale, sharpen=sharpen
        )
        return self._call_b64(
            b64,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_schema=json_schema,
            schema_name=schema_name,
            detail=detail,
            reasoning_effort=reasoning_effort,
        )

    def extract_image_band_split(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
        schema_name: str = "census_extraction",
    ) -> ExtractionResult:
        """Split a dense/truncated page into 2 header-stitched bands for 2x visual resolution."""
        top_im, bot_im = make_header_stitched_bands(image_path)
        top_b64, _ = encode_pil_image(top_im, fmt="WEBP", quality=92)
        bot_b64, _ = encode_pil_image(bot_im, fmt="WEBP", quality=92)

        r_top = self._call_b64(
            top_b64,
            system_prompt=system_prompt,
            user_prompt=user_prompt + " (This is the TOP HALF of the page; extract all visible rows.)",
            json_schema=json_schema,
            schema_name=schema_name,
        )
        r_bot = self._call_b64(
            bot_b64,
            system_prompt=system_prompt,
            user_prompt=user_prompt + " (This is the BOTTOM HALF of the page with the column header repeated at top; extract all visible rows.)",
            json_schema=json_schema,
            schema_name=schema_name,
        )
        merged = merge_band_tables(r_top.parsed_json or {}, r_bot.parsed_json or {})
        return ExtractionResult(
            model=f"{self.model}:band_split_2x",
            content=json.dumps(merged, ensure_ascii=False),
            parsed_json=merged,
            finish_reason="stop" if (r_top.finish_reason == "stop" and r_bot.finish_reason == "stop") else "length",
            input_tokens=r_top.input_tokens + r_bot.input_tokens,
            output_tokens=r_top.output_tokens + r_bot.output_tokens,
            cached_tokens=r_top.cached_tokens + r_bot.cached_tokens,
            reasoning_tokens=r_top.reasoning_tokens + r_bot.reasoning_tokens,
            latency_s=round(r_top.latency_s + r_bot.latency_s, 3),
            cost_usd=round(r_top.cost_usd + r_bot.cost_usd, 6),
            raw_response={"band_split": True},
        )


class QwenMaxClient:
    """Alibaba DashScope Qwen4-Max client (Tier-2 high-precision specialist, enable_thinking=False)."""

    URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"
    IN_RATE = 1.50
    OUT_RATE = 4.50

    def __init__(self, api_key: str | None = None, model: str = "qwen4-max", timeout: float = 180.0) -> None:
        self.api_key = api_key or os.environ["DASHSCOPE_API_KEY"]
        self.model = model
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self._client.close()

    def extract_image(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        crop_box_px: tuple[int, int, int, int] | None = None,
        upscale: float = 1.0,
    ) -> ExtractionResult:
        with Image.open(image_path) as im:
            img = im.convert("RGB")
            if crop_box_px is not None:
                left, top, right, bottom = crop_box_px
                w, h = img.size
                img = img.crop((max(0, left), max(0, top), min(w, right), min(h, bottom)))
            if max(img.size) > 2400 and upscale == 1.0:
                img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            b64, _ = encode_pil_image(img, fmt="JPEG", quality=90, upscale=upscale)

        payload = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 12000,
            "enable_thinking": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
        }
        t0 = time.perf_counter()
        resp = self._client.post(self.URL, json=payload)
        latency = time.perf_counter() - t0
        resp.raise_for_status()
        data = resp.json()

        choice = data["choices"][0]
        content = choice.get("message", {}).get("content") or ""
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        cost = (in_tok / 1e6) * self.IN_RATE + (out_tok / 1e6) * self.OUT_RATE

        return ExtractionResult(
            model=self.model,
            content=content,
            parsed_json=extract_json_robust(content),
            finish_reason=choice.get("finish_reason") or "unknown",
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=0,
            reasoning_tokens=0,
            latency_s=round(latency, 3),
            cost_usd=round(cost, 6),
            raw_response=data,
        )


def _strip_additional_properties(schema: Any) -> Any:
    """Gemini v1beta responseSchema rejects `additionalProperties`; strip it recursively."""
    if isinstance(schema, dict):
        return {
            k: _strip_additional_properties(v)
            for k, v in schema.items()
            if k != "additionalProperties"
        }
    if isinstance(schema, list):
        return [_strip_additional_properties(v) for v in schema]
    return schema


class GeminiHydrogenClient:
    """Gemini 4 Hydrogen live escalation client (Batch 50% off rate used for cost estimation)."""

    IN_RATE_BATCH = 0.75
    OUT_RATE_BATCH = 3.75

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-4-hydrogen",
        timeout: float = 180.0,
    ) -> None:
        self.api_key = api_key or os.environ["GEMINI_API_KEY"]
        self.model = model
        self._client = httpx.Client(timeout=timeout)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self._client.close()

    def extract_image(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        crop_box_px: tuple[int, int, int, int] | None = None,
        upscale: float = 1.0,
    ) -> ExtractionResult:
        b64, _ = encode_image_webp(image_path, crop_box_px=crop_box_px, upscale=upscale)
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        gen_cfg: dict[str, Any] = {"temperature": 0.0}
        if json_schema is not None:
            gen_cfg["responseMimeType"] = "application/json"
            gen_cfg["responseSchema"] = _strip_additional_properties(json_schema)

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": user_prompt},
                        {"inlineData": {"mimeType": "image/webp", "data": b64}},
                    ],
                }
            ],
            "generationConfig": gen_cfg,
        }

        t0 = time.perf_counter()
        resp = self._client.post(url, json=payload)
        latency = time.perf_counter() - t0
        resp.raise_for_status()
        data = resp.json()

        cand = data["candidates"][0]
        finish_reason = cand.get("finishReason", "UNKNOWN")
        parts = cand.get("content", {}).get("parts", [])
        content = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        usage = data.get("usageMetadata", {})
        in_tok = int(usage.get("promptTokenCount", 0))
        out_tok = int(usage.get("candidatesTokenCount", 0))
        reason_tok = int(usage.get("thoughtsTokenCount", 0))
        cost = (in_tok / 1e6) * self.IN_RATE_BATCH + ((out_tok + reason_tok) / 1e6) * self.OUT_RATE_BATCH

        parsed = extract_json_robust(content) if (json_schema is not None and content.strip()) else None

        return ExtractionResult(
            model=self.model,
            content=content,
            parsed_json=parsed,
            finish_reason=finish_reason,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=int(usage.get("cachedContentTokenCount", 0)),
            reasoning_tokens=reason_tok,
            latency_s=round(latency, 3),
            cost_usd=round(cost, 6),
            raw_response=data,
        )
