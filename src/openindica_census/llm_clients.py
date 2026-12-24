"""Vision-Language Model clients enforcing OpenIndica empirical invariants.

Key invariants (verified in OpenIndica EMBER_PLAYBOOK.md & OpenIndica-Census MODEL_ROUTING.md):
- Muse Ember 1.1: ALWAYS set reasoning_effort="minimal" explicitly, temperature=0.0, detail="high",
  and prompt_cache_retention="in_memory", keeping max_tokens unset.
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
import contextlib
import hashlib
import io
import json
import os
import random
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import httpx
from dotenv import load_dotenv
from PIL import Image, ImageFilter

from openindica_census.stitch import merge_band_tables

load_dotenv()

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


@dataclass
class ExtractionResult:
    """Structured VLM response with cost, usage, and Layer 3 provenance metadata."""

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
    raw_output_sha256: str = ""
    endpoint: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    extracted_at: str = ""
    error: str | None = None


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sleep_backoff(attempt: int, base_delay: float = 2.5, retry_after: str | None = None) -> None:
    if retry_after:
        with contextlib.suppress(ValueError):
            ra_val = float(retry_after.strip())
            if ra_val > 0:
                time.sleep(min(90.0, ra_val))
                return
    delay = min(32.0, base_delay * (2**attempt))
    jitter = random.uniform(0.2, min(3.0, 0.25 * delay))
    time.sleep(delay + jitter)


def _post_with_retry(
    client: httpx.Client,
    url: str,
    payload: dict[str, Any],
    max_retries: int = 6,
    base_delay: float = 2.5,
) -> tuple[httpx.Response, float]:
    """POST JSON payload with exponential backoff + jitter on 429/5xx and transient httpx errors."""
    for attempt in range(max_retries):
        t0 = time.perf_counter()
        try:
            resp = client.post(url, json=payload)
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt >= max_retries - 1:
                raise
            _sleep_backoff(attempt, base_delay=base_delay)
            continue

        latency = time.perf_counter() - t0
        if resp.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries - 1:
            _sleep_backoff(
                attempt,
                base_delay=base_delay,
                retry_after=resp.headers.get("Retry-After"),
            )
            continue
        resp.raise_for_status()
        return resp, latency
    raise RuntimeError(f"Exhausted {max_retries} retries calling {url}")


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
    """Encode a PIL Image to base64 after optional Lanczos upscaling and unsharp masking."""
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
        max_retries: int = 6,
    ) -> None:
        self.api_key = api_key or os.environ["META_API_KEY"]
        self.base_url = (
            base_url or os.environ.get("META_API_BASE_URL", "https://api.meta.ai/v1")
        ).rstrip("/")
        self.model = model or os.environ.get("META_MODEL", "muse-ember-1.1")
        self.max_retries = max_retries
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
        self.close()

    def close(self) -> None:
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
        max_retries: int | None = None,
    ) -> ExtractionResult:
        endpoint = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.0,
            "reasoning_effort": reasoning_effort,
            "prompt_cache_retention": "in_memory",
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

        retries = max_retries if max_retries is not None else self.max_retries
        resp, latency = _post_with_retry(self._client, endpoint, payload, max_retries=retries)
        data = resp.json()

        choices = data.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        finish_reason = choice.get("finish_reason") or "unknown"
        msg = choice.get("message") or {}
        content = (msg.get("content") if isinstance(msg, dict) else "") or ""
        usage = data.get("usage") or {}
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

        parsed = (
            extract_json_robust(content) if (json_schema is not None and content.strip()) else None
        )
        params = {
            "reasoning_effort": reasoning_effort,
            "temperature": 0.0,
            "detail": detail,
            "prompt_cache_retention": "in_memory",
            "response_format": schema_name if json_schema is not None else None,
        }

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
            raw_output_sha256=_sha256_text(content),
            endpoint=endpoint,
            params=params,
            extracted_at=_utc_iso_now(),
        )

    def extract_pil_image(
        self,
        image: Image.Image,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "census_extraction",
        detail: str = "high",
        reasoning_effort: str = "minimal",
        upscale: float = 1.0,
        sharpen: bool = False,
    ) -> ExtractionResult:
        """Extract structured JSON from an in-memory PIL image."""
        b64, _ = encode_pil_image(image, fmt="WEBP", quality=92, upscale=upscale, sharpen=sharpen)
        return self._call_b64(
            b64,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_schema=json_schema,
            schema_name=schema_name,
            detail=detail,
            reasoning_effort=reasoning_effort,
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
        """Load `image_path` (with optional crop/upscale/sharpen) and run Muse Ember extraction."""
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
        paddle_blocks: list[dict[str, Any]] | None = None,
        n_bands: int = 2,
    ) -> ExtractionResult:
        """Split a dense/truncated page into header-stitched bands for 2x visual resolution."""
        from openindica_census.tiling import make_header_stitched_bands as layout_bands

        bands = layout_bands(image_path, n_bands=n_bands, paddle_blocks=paddle_blocks)
        band_results: list[ExtractionResult] = []
        for idx, (band_im, _spec) in enumerate(bands):
            b64, _ = encode_pil_image(band_im, fmt="WEBP", quality=92)
            pos_note = (
                f" (This is band {idx + 1} of {n_bands} of the page"
                + ("; the column header strip is repeated at the top" if idx > 0 else "")
                + "; extract all visible rows.)"
            )
            band_results.append(
                self._call_b64(
                    b64,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt + pos_note,
                    json_schema=json_schema,
                    schema_name=schema_name,
                )
            )

        merged = band_results[0].parsed_json or {}
        for r_next in band_results[1:]:
            merged = merge_band_tables(merged, r_next.parsed_json or {})

        merged_content = json.dumps(merged, ensure_ascii=False)
        return ExtractionResult(
            model=f"{self.model}:band_split_{n_bands}x",
            content=merged_content,
            parsed_json=merged,
            finish_reason="stop"
            if all(r.finish_reason == "stop" for r in band_results)
            else "length",
            input_tokens=sum(r.input_tokens for r in band_results),
            output_tokens=sum(r.output_tokens for r in band_results),
            cached_tokens=sum(r.cached_tokens for r in band_results),
            reasoning_tokens=sum(r.reasoning_tokens for r in band_results),
            latency_s=round(sum(r.latency_s for r in band_results), 3),
            cost_usd=round(sum(r.cost_usd for r in band_results), 6),
            raw_response={
                "band_split": n_bands,
                "band_raw_output_sha256": [r.raw_output_sha256 for r in band_results],
            },
            raw_output_sha256=_sha256_text(merged_content),
            endpoint=band_results[0].endpoint,
            params={**band_results[0].params, "band_split": n_bands},
            extracted_at=_utc_iso_now(),
        )


class QwenMaxClient:
    """Alibaba DashScope Qwen4-Max client (Tier-2 specialist, enable_thinking=False)."""

    URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"
    IN_RATE = 1.50
    OUT_RATE = 4.50

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "qwen4-max",
        timeout: float = 180.0,
        max_retries: int = 6,
    ) -> None:
        self.api_key = api_key or os.environ["DASHSCOPE_API_KEY"]
        self.model = model
        self.max_retries = max_retries
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _call_b64_jpeg(
        self,
        b64_jpeg: str,
        system_prompt: str,
        user_prompt: str,
        max_retries: int | None = None,
    ) -> ExtractionResult:
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 16384,
            "enable_thinking": False,
            "vl_high_resolution_images": True,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"},
                        },
                    ],
                },
            ],
        }
        retries = max_retries if max_retries is not None else self.max_retries
        resp, latency = _post_with_retry(self._client, self.URL, payload, max_retries=retries)
        data = resp.json()

        choices = data.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        msg = choice.get("message") or {}
        content = (msg.get("content") if isinstance(msg, dict) else "") or ""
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
            raw_output_sha256=_sha256_text(content),
            endpoint=self.URL,
            params={
                "enable_thinking": False,
                "vl_high_resolution_images": True,
                "temperature": 0.0,
                "max_tokens": 16384,
            },
            extracted_at=_utc_iso_now(),
        )

    def extract_pil_image(
        self,
        image: Image.Image,
        system_prompt: str,
        user_prompt: str,
        upscale: float = 1.0,
        sharpen: bool = False,
    ) -> ExtractionResult:
        """Extract JSON from an in-memory PIL image using Qwen4-Max (`enable_thinking=False`)."""
        img = image.convert("RGB")
        if max(img.size) > 2400 and upscale == 1.0:
            img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        b64, _ = encode_pil_image(img, fmt="JPEG", quality=90, upscale=upscale, sharpen=sharpen)
        return self._call_b64_jpeg(b64, system_prompt=system_prompt, user_prompt=user_prompt)

    def extract_image(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        crop_box_px: tuple[int, int, int, int] | None = None,
        upscale: float = 1.0,
    ) -> ExtractionResult:
        """Load `image_path` (with optional crop/upscale) and extract JSON via Qwen4-Max."""
        with Image.open(image_path) as im:
            img = im.convert("RGB")
            if crop_box_px is not None:
                left, top, right, bottom = crop_box_px
                w, h = img.size
                img = img.crop((max(0, left), max(0, top), min(w, right), min(h, bottom)))
            return self.extract_pil_image(
                img,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                upscale=upscale,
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
    """Gemini 4 Hydrogen live escalation client with configurable thinkingLevel."""

    IN_RATE_LIVE = 1.50
    CACHED_IN_RATE_LIVE = 0.075
    OUT_RATE_LIVE = 7.50
    IN_RATE_BATCH = 0.75
    CACHED_IN_RATE_BATCH = 0.0375
    OUT_RATE_BATCH = 3.75

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-4-hydrogen",
        thinking_level: str | None = "low",
        use_batch_pricing: bool = False,
        timeout: float = 180.0,
        max_retries: int = 6,
    ) -> None:
        self.api_key = api_key or os.environ["GEMINI_API_KEY"]
        self.model = model
        self.thinking_level = thinking_level
        self.use_batch_pricing = use_batch_pricing
        self.max_retries = max_retries
        self._client = httpx.Client(
            headers={"x-goog-api-key": self.api_key},
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _build_payload(
        self,
        b64_webp: str,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        gen_cfg: dict[str, Any] = {"temperature": 0.0}
        if self.thinking_level:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": self.thinking_level}
        if json_schema is not None:
            gen_cfg["responseMimeType"] = "application/json"
            gen_cfg["responseSchema"] = _strip_additional_properties(json_schema)

        return {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": user_prompt},
                        {"inlineData": {"mimeType": "image/webp", "data": b64_webp}},
                    ],
                }
            ],
            "generationConfig": gen_cfg,
        }

    def _call_b64_webp(
        self,
        b64_webp: str,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        max_retries: int | None = None,
    ) -> ExtractionResult:
        clean_endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        payload = self._build_payload(
            b64_webp=b64_webp,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_schema=json_schema,
        )

        retries = max_retries if max_retries is not None else self.max_retries
        resp, latency = _post_with_retry(self._client, clean_endpoint, payload, max_retries=retries)
        data = resp.json()

        candidates = data.get("candidates") or []
        cand = candidates[0] if candidates and isinstance(candidates[0], dict) else {}
        feedback = data.get("promptFeedback") or {}
        block_reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
        finish_reason = str(cand.get("finishReason") or block_reason or "UNKNOWN")
        content_obj = cand.get("content")
        raw_parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
        parts = raw_parts if isinstance(raw_parts, list) else []
        content = "".join(
            str(p.get("text") or "")
            for p in parts
            if isinstance(p, dict) and not p.get("thought")
        )
        err_msg: str | None = None
        if not candidates:
            err_msg = f"Gemini returned empty candidates (blockReason={block_reason or 'none'})"
        elif not content and finish_reason not in ("STOP", "UNKNOWN"):
            err_msg = f"Gemini returned empty content (finishReason={finish_reason})"
        usage = data.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount", 0))
        cached_tok = int(usage.get("cachedContentTokenCount", 0))
        out_tok = int(usage.get("candidatesTokenCount", 0))
        reason_tok = int(usage.get("thoughtsTokenCount", 0))
        in_rate = self.IN_RATE_BATCH if self.use_batch_pricing else self.IN_RATE_LIVE
        cached_rate = (
            self.CACHED_IN_RATE_BATCH if self.use_batch_pricing else self.CACHED_IN_RATE_LIVE
        )
        out_rate = self.OUT_RATE_BATCH if self.use_batch_pricing else self.OUT_RATE_LIVE
        cost = (
            (max(0, in_tok - cached_tok) / 1e6) * in_rate
            + (cached_tok / 1e6) * cached_rate
            + ((out_tok + reason_tok) / 1e6) * out_rate
        )

        parsed = (
            extract_json_robust(content) if (json_schema is not None and content.strip()) else None
        )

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
            raw_output_sha256=_sha256_text(content),
            endpoint=clean_endpoint,
            params={
                "temperature": 0.0,
                "thinking_level": self.thinking_level,
                "response_mime_type": "application/json" if json_schema is not None else None,
            },
            extracted_at=_utc_iso_now(),
            error=err_msg,
        )

    def extract_pil_image(
        self,
        image: Image.Image,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        upscale: float = 1.0,
        sharpen: bool = False,
    ) -> ExtractionResult:
        """Extract structured JSON from an in-memory PIL image via Gemini 4 Hydrogen."""
        b64, _ = encode_pil_image(image, fmt="WEBP", quality=92, upscale=upscale, sharpen=sharpen)
        return self._call_b64_webp(
            b64,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_schema=json_schema,
        )

    def extract_image(
        self,
        image_path: Path,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        crop_box_px: tuple[int, int, int, int] | None = None,
        upscale: float = 1.0,
    ) -> ExtractionResult:
        """Load `image_path` (with optional crop/upscale) and extract JSON via Gemini 4 Hydrogen."""
        b64, _ = encode_image_webp(image_path, crop_box_px=crop_box_px, upscale=upscale)
        return self._call_b64_webp(
            b64,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_schema=json_schema,
        )


class GeminiHeliumClient(GeminiHydrogenClient):
    """Gemini Helium (`gemini-helium`) live escalation client with configurable thinkingLevel."""

    IN_RATE_LIVE = 1.50
    CACHED_IN_RATE_LIVE = 0.075
    OUT_RATE_LIVE = 7.50
    IN_RATE_BATCH = 0.75
    CACHED_IN_RATE_BATCH = 0.0375
    OUT_RATE_BATCH = 3.75

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-helium",
        thinking_level: str | None = "low",
        use_batch_pricing: bool = False,
        timeout: float = 180.0,
        max_retries: int = 6,
    ) -> None:
        super().__init__(
            api_key=api_key,
            model=model,
            thinking_level=thinking_level,
            use_batch_pricing=use_batch_pricing,
            timeout=timeout,
            max_retries=max_retries,
        )


class GeminiFlashClient(GeminiHydrogenClient):
    """Gemini 3.8 Flash (`gemini-3.8-flash`) low-cost escalation & witness client."""

    IN_RATE_LIVE = 0.75
    CACHED_IN_RATE_LIVE = 0.075
    OUT_RATE_LIVE = 3.75
    IN_RATE_BATCH = 0.375
    CACHED_IN_RATE_BATCH = 0.0375
    OUT_RATE_BATCH = 1.875

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gemini-3.8-flash",
        thinking_level: str | None = "low",
        use_batch_pricing: bool = False,
        timeout: float = 180.0,
        max_retries: int = 6,
    ) -> None:
        super().__init__(
            api_key=api_key,
            model=model,
            thinking_level=thinking_level,
            use_batch_pricing=use_batch_pricing,
            timeout=timeout,
            max_retries=max_retries,
        )


class QwenFlashClient(QwenMaxClient):
    """DashScope Qwen 3.8 Flash (`qwen3.8-flash`) ultra-low-cost high-res witness client."""

    IN_RATE = 0.16
    OUT_RATE = 0.47

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "qwen3.8-flash",
        timeout: float = 180.0,
        max_retries: int = 6,
    ) -> None:
        super().__init__(
            api_key=api_key,
            model=model,
            timeout=timeout,
            max_retries=max_retries,
        )
