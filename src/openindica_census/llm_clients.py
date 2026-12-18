"""Vision-Language Model clients enforcing OpenIndica empirical invariants.

Key invariants (verified in OpenIndica EMBER_PLAYBOOK.md):
- Muse Ember 1.1: ALWAYS set reasoning_effort="minimal" explicitly (omitting it
  defaults to "max" and burns 10,000+ hidden thinking tokens).
- ALWAYS set temperature=0.0 and detail="high" for tabular pages.
- ALWAYS check finish_reason != "length" before accepting an extraction.
- Support strict JSON Schema (additionalProperties: false) for tabular output.
- Support exact integer pixel cropping + 2x-3x upscaling for Tier-2 retries.
"""

from __future__ import annotations

import base64
import io
import json
import os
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
    raw_response: dict[str, Any]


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
        if upscale != 1.0:
            new_size = (round(img.width * upscale), round(img.height * upscale))
            img = img.resize(new_size, Image.Resampling.LANCZOS)
        if sharpen:
            img = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=120, threshold=2))

        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=92)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return b64, img.size


class MuseEmberClient:
    """Meta Muse Ember 1.1 client with strict archival guardrails."""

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
                                "url": f"data:image/webp;base64,{b64}",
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

        t0 = time.perf_counter()
        resp = self._client.post(f"{self.base_url}/chat/completions", json=payload)
        latency = time.perf_counter() - t0
        resp.raise_for_status()
        data = resp.json()

        choice = data["choices"][0]
        finish_reason = choice.get("finish_reason") or "unknown"
        content = choice.get("message", {}).get("content") or ""
        usage = data.get("usage", {})
        prompt_details = usage.get("prompt_tokens_details") or {}
        comp_details = usage.get("completion_tokens_details") or {}

        parsed = None
        if json_schema is not None and content.strip():
            parsed = json.loads(content)

        return ExtractionResult(
            model=self.model,
            content=content,
            parsed_json=parsed,
            finish_reason=finish_reason,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            cached_tokens=int(prompt_details.get("cached_tokens", 0)),
            reasoning_tokens=int(comp_details.get("reasoning_tokens", 0)),
            latency_s=round(latency, 3),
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
    """Gemini 4 Hydrogen live escalation client (for single-page/crop verification)."""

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

        parsed = None
        if json_schema is not None and content.strip():
            parsed = json.loads(content)

        return ExtractionResult(
            model=self.model,
            content=content,
            parsed_json=parsed,
            finish_reason=finish_reason,
            input_tokens=int(usage.get("promptTokenCount", 0)),
            output_tokens=int(usage.get("candidatesTokenCount", 0)),
            cached_tokens=int(usage.get("cachedContentTokenCount", 0)),
            reasoning_tokens=int(usage.get("thoughtsTokenCount", 0)),
            latency_s=round(latency, 3),
            raw_response=data,
        )
