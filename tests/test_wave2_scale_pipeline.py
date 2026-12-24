from __future__ import annotations

import hashlib
import io
import json
import logging
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from PIL import Image, ImageDraw, ImageFont

import openindica_census.llm_clients as llm_mod
import openindica_census.pipeline as pipeline_mod
import openindica_census.stitch as stitch_mod
from openindica_census.ia_client import IAClient, PageScan, detect_broadsheet_rotation_cw
from openindica_census.llm_clients import ExtractionResult, GeminiHydrogenClient, _post_with_retry
from openindica_census.paddle_client import (
    PaddlePageResult,
    html_table_to_schema,
    save_paddle_sidecar,
)
from openindica_census.pdf_client import LocalPDFClient
from openindica_census.pipeline import (
    SCHEMA_PATH,
    _assemble_tables_from_records,
    _ensure_highres_scan,
    _match_crop_row_to_table_row,
    _maybe_run_paddle,
    _surgical_row_crop_retry,
    _verify_errata_with_zoomed_crops,
    extract_volume,
)
from openindica_census.prompts import load_schema
from openindica_census.reconcile import reconcile_table
from openindica_census.tiling import crop_row_band, detect_table_layout


def _make_jpeg_bytes(width: int = 800, height: int = 1000, color: tuple[int, int, int] = (250, 250, 250)) -> bytes:
    im = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(im)
    draw.rectangle((40, 40, width - 40, height - 40), outline=(20, 20, 20), width=2)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_extraction_table(
    title: str = "Table A-1",
    rows: list[dict[str, Any]] | None = None,
    printed_page_number: str = "1",
) -> dict[str, Any]:
    if rows is None:
        rows = [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "District A", "cells": ["100", "60", "40"]},
            {"row_index": 1, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["100", "60", "40"]},
        ]
    return {
        "page_class": "data_table",
        "printed_page_number": printed_page_number,
        "table_title": title,
        "continues_from_prev_page": False,
        "continues_to_next_page": False,
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Persons"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Males"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Females"]},
        ],
        "rows": rows,
        "footnotes": [],
        "prose_text": "",
    }


def _make_page_record(
    ia_id: str,
    scan_page: int,
    scan_path: Path,
    extraction: dict[str, Any],
    *,
    cost_usd: float = 0.0025,
    paddle_sidecar: str | None = None,
) -> dict[str, Any]:
    sha = hashlib.sha256(scan_path.read_bytes()).hexdigest()
    with Image.open(scan_path) as im:
        dims = list(im.size)
    ext = json.loads(json.dumps(extraction))
    ext["source_scan_pages"] = [scan_page]
    rep = reconcile_table(ext)
    return {
        "schema_version": "openindica-census-page-v2",
        "ia_id": ia_id,
        "scan_page": scan_page,
        "printed_page": str(ext.get("printed_page_number") or ""),
        "source_page_url": f"https://archive.org/details/{ia_id}/page/n{scan_page}",
        "image_sha256": sha,
        "dims_px": dims,
        "image_provenance": {
            "scan_page": scan_page,
            "printed_page": str(ext.get("printed_page_number") or ""),
            "source_page_url": f"https://archive.org/details/{ia_id}/page/n{scan_page}",
            "render_method": "local_pdf_pdftoppm",
            "dims_px": dims,
            "image_sha256": sha,
            "crop": None,
            "crops": [],
        },
        "extraction_provenance": {"model": "muse-ember-1.1"},
        "qa": {"status": rep.status, "post_processing": []},
        "tiers_used": ["tier1_ember"],
        "cost_usd": cost_usd,
        "paddle_sidecar_path": paddle_sidecar,
        "paddle_witness_notes": [],
        "reconciliation": rep.to_dict(),
        "confirmed_errata": [],
        "extraction": ext,
    }


def _make_result(tbl: dict[str, Any], *, model: str = "muse-ember-1.1", cost_usd: float = 0.0015) -> ExtractionResult:
    content = json.dumps(tbl, ensure_ascii=False)
    return ExtractionResult(
        model=model,
        content=content,
        parsed_json=tbl,
        finish_reason="stop",
        input_tokens=100,
        output_tokens=60,
        cached_tokens=0,
        reasoning_tokens=0,
        latency_s=0.05,
        cost_usd=cost_usd,
        raw_response={"ok": True},
        raw_output_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        endpoint="https://example.invalid/v1",
    )


def _draw_printed_table_image(
    width: int = 1400,
    height: int = 1900,
    rotate_ccw_deg: int = 0,
    multi_level_header: bool = False,
    num_rows: int = 18,
) -> Image.Image:
    """Create a crisp synthetic printed census table with real English words and numbers."""
    im = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    scale = max(1.0, min(width, height) / 1400.0)
    sz_lg = round(28 * scale)
    sz_md = round(22 * scale)
    font_lg: ImageFont.ImageFont | ImageFont.FreeTypeFont
    font_md: ImageFont.ImageFont | ImageFont.FreeTypeFont
    for cand_bold, cand_reg in (
        ("/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf", "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"),
        ("/usr/share/fonts/TTF/DejaVuSerif-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSerif.ttf"),
        ("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf"),
        ("/usr/share/fonts/noto/NotoSans-Bold.ttf", "/usr/share/fonts/noto/NotoSans-Regular.ttf"),
    ):
        if Path(cand_bold).is_file() and Path(cand_reg).is_file():
            font_lg = ImageFont.truetype(cand_bold, sz_lg)
            font_md = ImageFont.truetype(cand_reg, sz_md)
            break
    else:
        font_lg = ImageFont.load_default(size=sz_lg)
        font_md = ImageFont.load_default(size=sz_md)

    draw.text((120, 60), "CENSUS OF INDIA — PRIMARY CENSUS ABSTRACT", fill=(0, 0, 0), font=font_lg)
    draw.text((120, 100), "Statement showing Total Population, Males and Females in Districts and Towns", fill=(0, 0, 0), font=font_md)

    x0, x1 = round(80 * scale), width - round(80 * scale)
    span = x1 - x0
    col_xs = [x0, x0 + round(0.30 * span), x0 + round(0.53 * span), x0 + round(0.76 * span), x1]
    top_y = round(155 * scale)
    draw.line((x0, top_y, x1, top_y), fill=(0, 0, 0), width=3)

    if multi_level_header:
        draw.text((120, top_y + 14), "State / District / Town", fill=(0, 0, 0), font=font_md)
        draw.text((640, top_y + 14), "TOTAL POPULATION", fill=(0, 0, 0), font=font_md)
        mid_rule_y = top_y + 110
        draw.line((col_xs[1], mid_rule_y, x1, mid_rule_y), fill=(0, 0, 0), width=3)
        draw.text((col_xs[1] + 40, mid_rule_y + 12), "Persons", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[2] + 40, mid_rule_y + 12), "Males", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[3] + 40, mid_rule_y + 12), "Females", fill=(0, 0, 0), font=font_md)
        num_rule_y = mid_rule_y + 52
        draw.line((x0, num_rule_y, x1, num_rule_y), fill=(0, 0, 0), width=3)
        draw.text((220, num_rule_y + 6), "1", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[1] + 90, num_rule_y + 6), "2", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[2] + 90, num_rule_y + 6), "3", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[3] + 90, num_rule_y + 6), "4", fill=(0, 0, 0), font=font_md)
        hdr_bot_y = num_rule_y + 38
        draw.line((x0, hdr_bot_y, x1, hdr_bot_y), fill=(0, 0, 0), width=3)
    else:
        draw.text((120, top_y + 16), "District and Towns", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[1] + 35, top_y + 16), "Persons", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[2] + 45, top_y + 16), "Males", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[3] + 35, top_y + 16), "Females", fill=(0, 0, 0), font=font_md)
        hdr_bot_y = top_y + 62
        draw.line((x0, hdr_bot_y, x1, hdr_bot_y), fill=(0, 0, 0), width=3)

    avail_h = height - hdr_bot_y - 180
    row_h = max(24, avail_h // max(1, num_rows))
    for i in range(num_rows):
        ry = hdr_bot_y + 6 + i * row_h
        p = 12000 + i * 350
        m = 6200 + i * 180
        f = p - m
        draw.text((100, ry), f"{i + 1}. District Urban Area {i + 1}", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[1] + 40, ry), f"{p:,}", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[2] + 40, ry), f"{m:,}", fill=(0, 0, 0), font=font_md)
        draw.text((col_xs[3] + 40, ry), f"{f:,}", fill=(0, 0, 0), font=font_md)

    bot_y = hdr_bot_y + num_rows * row_h + 16
    draw.line((x0, bot_y, x1, bot_y), fill=(0, 0, 0), width=3)
    for cx in col_xs:
        draw.line((cx, top_y, cx, bot_y), fill=(0, 0, 0), width=2)

    if rotate_ccw_deg == 90:
        im = im.transpose(Image.Transpose.ROTATE_90)
    elif rotate_ccw_deg == 270:
        im = im.transpose(Image.Transpose.ROTATE_270)
    return im


def test_atomic_writes_self_healing_resume_paddle_backfill_and_overwrite_raw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. Corrupt cached JPEG self-healing in LocalPDFClient & IAClient
    pdf_path = tmp_path / "doc.pdf"
    im1 = _draw_printed_table_image(width=1400, height=1800, num_rows=8)
    im2 = _draw_printed_table_image(width=1400, height=1800, num_rows=8)
    im1.save(pdf_path, "PDF", resolution=200.0, save_all=True, append_images=[im2])

    vol_dir = tmp_path / "vol"
    scans_dir = vol_dir / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    (scans_dir / "n0001.jpg").write_bytes(b"not-a-valid-jpeg-truncated-on-crash")

    pdf_client = LocalPDFClient(pdf_path, doc_id="vol")
    healed_scan = pdf_client.render_page_image(scan_page=1, dest_dir=scans_dir, width=2000)
    assert healed_scan.dims_px[0] == 2000

    ia_scans_dir = tmp_path / "ia_scans"
    ia_scans_dir.mkdir(parents=True, exist_ok=True)
    (ia_scans_dir / "n0001.jpg").write_bytes(b"broken-ia-jpeg")
    valid_jpeg_bytes = _make_jpeg_bytes(900, 1200)
    ia_client = IAClient()
    monkeypatch.setattr(
        ia_client._client,
        "get",
        lambda url, **kw: httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=valid_jpeg_bytes,
            request=httpx.Request("GET", url),
        ),
    )
    healed_ia = ia_client.fetch_page_image("fake.ia.item", 1, ia_scans_dir, width=2000, auto_orient=False)
    assert healed_ia.dims_px == (900, 1200)
    ia_client.close()

    # 2. _maybe_run_paddle logs warning instead of silently swallowing errors
    class BrokenPaddle:
        def analyze_page(self, image_path: Path, **kwargs: Any) -> PaddlePageResult:
            raise RuntimeError("Paddle API 502 Bad Gateway")

    with caplog.at_level(logging.WARNING):
        p_res, p_sc = _maybe_run_paddle(
            healed_scan,
            vol_dir / "pages" / "paddle",
            True,
            paddle_client=BrokenPaddle(),  # type: ignore[arg-type]
        )
    assert p_res is None and p_sc is None
    assert any("PaddleOCR" in rec.message and "n0001" in rec.message for rec in caplog.records)

    # 3. Self-healing corrupt pages/n0001.json + backfilling missing n0002.paddle.json WITHOUT re-calling VLM on n0002
    pages_dir = vol_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    (pages_dir / "n0001.json").write_text("{corrupt-truncated-json", encoding="utf-8")

    scan2 = pdf_client.render_page_image(scan_page=2, dest_dir=scans_dir, width=2000)
    valid_p2 = _make_page_record("vol", 2, scan2.local_path, _make_extraction_table("Cached Page 2"))
    (pages_dir / "n0002.json").write_text(json.dumps(valid_p2, indent=2), encoding="utf-8")

    ember_calls: list[str] = []

    class FakeEmber:
        model = "muse-ember-1.1"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def close(self) -> None:
            pass

        def extract_image(self, image_path: Path, **kwargs: Any) -> ExtractionResult:
            ember_calls.append(image_path.name)
            return _make_result(_make_extraction_table(f"Fresh {image_path.stem}"), cost_usd=0.003)

        def extract_pil_image(self, image: Image.Image, **kwargs: Any) -> ExtractionResult:
            return _make_result(_make_extraction_table("Crop"), cost_usd=0.001)

    class FakePaddle:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def close(self) -> None:
            pass

        def analyze_page(
            self,
            image_path: Path,
            sidecar_path: Path | None = None,
            **kwargs: Any,
        ) -> PaddlePageResult:
            res = PaddlePageResult(
                blocks=[],
                table_blocks=[],
                markdown_text="District A 100 60 40",
                latency_s=0.02,
                raw_result={},
                image_path=str(image_path),
            )
            if sidecar_path is not None:
                save_paddle_sidecar(res, sidecar_path)
            return res

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", FakeEmber)
    monkeypatch.setattr(pipeline_mod, "PaddleOCRClient", FakePaddle)

    recs = extract_volume(
        ia_id="vol",
        start_page=1,
        end_page=2,
        out_dir=vol_dir,
        pdf_path=pdf_path,
        enable_paddle=True,
        backup_model="none",
        overwrite=False,
        workers=2,
    )
    assert len(recs) == 2
    assert "n0001.jpg" in ember_calls
    assert "n0002.jpg" not in ember_calls
    assert (pages_dir / "paddle" / "n0001.paddle.json").exists()
    assert (pages_dir / "paddle" / "n0002.paddle.json").exists()
    reloaded_p2 = json.loads((pages_dir / "n0002.json").read_text(encoding="utf-8"))
    assert str(reloaded_p2["paddle_sidecar_path"]).endswith("n0002.paddle.json")

    # 4. overwrite=True must overwrite stage1/raw/*.raw.json
    raw_file = vol_dir / "stage1" / "raw" / "n0001.tier1_ember.raw.json"
    assert raw_file.exists()
    raw_file.write_text(json.dumps({"stale": True, "content": "{}"}), encoding="utf-8")
    extract_volume(
        ia_id="vol",
        start_page=1,
        end_page=1,
        out_dir=vol_dir,
        pdf_path=pdf_path,
        enable_paddle=False,
        backup_model="none",
        overwrite=True,
        workers=1,
    )
    refreshed_raw = json.loads(raw_file.read_text(encoding="utf-8"))
    assert "stale" not in refreshed_raw
    assert "Fresh n0001" in refreshed_raw["content"]


def test_immediate_crop_cost_persistence_and_crash_recovery_without_double_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema = load_schema(SCHEMA_PATH)
    vol_dir = tmp_path / "vol_crop_resume"
    scans_dir = vol_dir / "scans"
    pages_dir = vol_dir / "pages"
    crops_dir = vol_dir / "stage1" / "crops"
    raw_dir = vol_dir / "stage1" / "raw"
    for d in (scans_dir, pages_dir, crops_dir, raw_dir):
        d.mkdir(parents=True, exist_ok=True)

    scan_path = scans_dir / "n0001.jpg"
    _draw_printed_table_image(width=1400, height=1800, num_rows=6).save(scan_path, format="JPEG", quality=90)
    monkeypatch.setattr(pipeline_mod, "_ensure_highres_scan", lambda *a, **kw: scan_path)

    bad_tbl = _make_extraction_table(
        "Table Cost Persistence",
        rows=[
            # Deliberate math failure: 109 != 60 + 40
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. District Urban Area 1", "cells": ["109", "60", "40"]},
        ],
    )
    orig_rec = _make_page_record("vol_crop_resume", 1, scan_path, bad_tbl, cost_usd=0.0030)
    p1_json = pages_dir / "n0001.json"
    p1_json.write_text(json.dumps(orig_rec, indent=2), encoding="utf-8")

    crop_calls = {"ember": 0}

    class HealingStageAEmber:
        model = "muse-ember-1.1"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, image: Image.Image, **kwargs: Any) -> ExtractionResult:
            crop_calls["ember"] += 1
            healed = _make_extraction_table(
                "Table Cost Persistence",
                rows=[
                    {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. District Urban Area 1", "cells": ["100", "60", "40"]},
                ],
            )
            return _make_result(healed, cost_usd=0.0015)

    class DummyFlash:
        model = "gemini-3.8-flash"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", HealingStageAEmber)
    monkeypatch.setattr(pipeline_mod, "GeminiFlashClient", DummyFlash)

    live_recs = [json.loads(p1_json.read_text(encoding="utf-8"))]
    _verify_errata_with_zoomed_crops(
        ia_id="vol_crop_resume",
        ordered_records=live_recs,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        crops_dir=crops_dir,
        raw_dir=raw_dir,
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    assert crop_calls["ember"] == 1
    saved_run1 = json.loads(p1_json.read_text(encoding="utf-8"))
    assert pytest.approx(saved_run1["cost_usd"], abs=1e-6) == 0.0045
    assert len(saved_run1["image_provenance"].get("crops", [])) == 1

    # Simulate crash RIGHT AFTER stage1/raw/*.raw.json was written, BEFORE pages/n0001.json updated:
    # restore pages/n0001.json to orig_rec (cost_usd=0.0030, crops=[], unhealed "109") while keeping raw_dir!
    p1_json.write_text(json.dumps(orig_rec, indent=2), encoding="utf-8")

    class MustNotCallNetworkEmber:
        model = "muse-ember-1.1"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, *args: Any, **kwargs: Any) -> ExtractionResult:
            raise AssertionError("Should have hit stage1/raw crop cache on resume!")

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", MustNotCallNetworkEmber)

    resume_recs = [json.loads(p1_json.read_text(encoding="utf-8"))]
    _verify_errata_with_zoomed_crops(
        ia_id="vol_crop_resume",
        ordered_records=resume_recs,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        crops_dir=crops_dir,
        raw_dir=raw_dir,
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    saved_crash_resume = json.loads(p1_json.read_text(encoding="utf-8"))
    assert pytest.approx(saved_crash_resume["cost_usd"], abs=1e-6) == 0.0045
    assert saved_crash_resume["extraction"]["rows"][0]["cells"][0] == "100"
    assert len(saved_crash_resume["image_provenance"].get("crops", [])) == 1

    # Verify idempotency: if crops ARE already recorded on n0001.json and we re-enter, cost_usd is NOT double-counted!
    already_billed = json.loads(json.dumps(saved_crash_resume))
    already_billed["extraction"]["rows"][0]["cells"][0] = "109"
    p1_json.write_text(json.dumps(already_billed, indent=2), encoding="utf-8")
    resume_recs2 = [json.loads(p1_json.read_text(encoding="utf-8"))]
    _verify_errata_with_zoomed_crops(
        ia_id="vol_crop_resume",
        ordered_records=resume_recs2,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        crops_dir=crops_dir,
        raw_dir=raw_dir,
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    saved_second_resume = json.loads(p1_json.read_text(encoding="utf-8"))
    assert pytest.approx(saved_second_resume["cost_usd"], abs=1e-6) == 0.0045


def test_ia_zero_based_scandata_leaf_zero_and_bounds_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scandata = {
        0: {"page_type": "Cover", "printed_page": ""},
        1: {"page_type": "Title", "printed_page": ""},
        2: {"page_type": "Normal", "printed_page": "1"},
    }
    valid_jpeg = _make_jpeg_bytes(800, 1100)

    class FakeIAClient(IAClient):
        def fetch_volume_custodial_metadata(self, ia_id: str, corpus: str = "census-of-india") -> dict[str, Any]:
            return {"schema_version": "openindica-volume-v1", "doc_id": ia_id, "source": {"identifier": ia_id}}

        def get_scandata(self, ia_id: str) -> dict[int, dict[str, str]]:
            return scandata

    ia = FakeIAClient()
    monkeypatch.setattr(
        ia._client,
        "get",
        lambda url, **kw: httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=valid_jpeg,
            request=httpx.Request("GET", url),
        ),
    )

    # 0-based leaf 0 works cleanly -> n0000.jpg
    scan0 = ia.fetch_page_image("ia.zero.test", 0, tmp_path / "ia_zero_scans", scandata=scandata, auto_orient=False)
    assert scan0.scan_page == 0
    assert scan0.local_path.name == "n0000.jpg"
    assert scan0.local_path.exists()

    # Out-of-bounds leaf 3 (only 0..2 exist for 3-leaf volume!) must raise ValueError before network 404
    with pytest.raises(ValueError, match=r"0\.\.2"):
        ia.fetch_page_image("ia.zero.test", 3, tmp_path / "ia_zero_scans", scandata=scandata, auto_orient=False)
    ia.close()

    def _make_fake_ia(*args: Any, **kwargs: Any) -> FakeIAClient:
        c = FakeIAClient(*args, **kwargs)
        monkeypatch.setattr(
            c._client,
            "get",
            lambda url, **kw: httpx.Response(
                200,
                headers={"content-type": "image/jpeg"},
                content=valid_jpeg,
                request=httpx.Request("GET", url),
            ),
        )
        return c

    class FakeEmber0:
        model = "muse-ember-1.1"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def extract_image(self, image_path: Path, **kwargs: Any) -> ExtractionResult:
            return _make_result(_make_extraction_table("Leaf Zero Table"), cost_usd=0.001)

    monkeypatch.setattr(pipeline_mod, "IAClient", _make_fake_ia)
    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", FakeEmber0)

    vol0 = tmp_path / "vol_leaf0"
    recs0 = extract_volume(
        ia_id="ia.zero.test",
        start_page=0,
        end_page=0,
        out_dir=vol0,
        enable_paddle=False,
        backup_model="none",
    )
    assert len(recs0) == 1
    assert recs0[0]["scan_page"] == 0
    assert (vol0 / "pages" / "n0000.json").exists()
    assembled, _ = _assemble_tables_from_records(recs0, stitch_continuations=True)
    assert len(assembled) == 1
    assert assembled[0]["source_scan_pages"] == [0]
    assert assembled[0]["rows"][0]["source_scan_page"] == 0

    with pytest.raises(ValueError, match=r"0\.\.2"):
        extract_volume(
            ia_id="ia.zero.test",
            start_page=3,
            end_page=3,
            out_dir=tmp_path / "vol_leaf_oob",
            enable_paddle=False,
            backup_model="none",
        )


def test_lowres_pdf_skips_w3000_highres_render(tmp_path: Path) -> None:
    # Low-res scanned PDF: 1800x2400 @ 300 PPI (6.0" x 8.0" = 432 x 576 pts, native raster width 1800 <= 2100)
    low_pdf = tmp_path / "lowres_scan.pdf"
    Image.new("RGB", (1800, 2400), (245, 245, 245)).save(low_pdf, "PDF", resolution=300.0)

    vol_low = tmp_path / "vol_low"
    scans_low = vol_low / "scans"
    lc = LocalPDFClient(low_pdf, doc_id="lowres_vol")
    s1 = lc.render_page_image(scan_page=1, dest_dir=scans_low, width=2000, auto_orient=False)
    (vol_low / "volume_metadata.json").write_text(
        json.dumps(lc.build_volume_custodial_metadata(), indent=2),
        encoding="utf-8",
    )
    resolved_low = _ensure_highres_scan("lowres_vol", 1, scans_low, s1.local_path)
    assert resolved_low == s1.local_path
    assert not (scans_low / "n0001_w3000.jpg").exists()

    # High-res scanned PDF: 3200x4200 @ 300 PPI (native raster width 3200 > 2100) -> MUST render _w3000.jpg
    hi_pdf = tmp_path / "highres_scan.pdf"
    Image.new("RGB", (3200, 4200), (245, 245, 245)).save(hi_pdf, "PDF", resolution=300.0)
    vol_hi = tmp_path / "vol_hi"
    scans_hi = vol_hi / "scans"
    hc = LocalPDFClient(hi_pdf, doc_id="highres_vol")
    sh1 = hc.render_page_image(scan_page=1, dest_dir=scans_hi, width=2000, auto_orient=False)
    (vol_hi / "volume_metadata.json").write_text(
        json.dumps(hc.build_volume_custodial_metadata(), indent=2),
        encoding="utf-8",
    )
    resolved_hi = _ensure_highres_scan("highres_vol", 1, scans_hi, sh1.local_path)
    assert resolved_hi.name == "n0001_w3000.jpg"
    with Image.open(resolved_hi) as im_hi:
        assert im_hi.size[0] == 3000


def test_60s_rate_limit_backoff_gemini_null_content_and_shared_clients(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Verify dead helpers removed while live _detect_confirmed_print_errors kept
    assert not hasattr(llm_mod, "make_header_stitched_bands")
    assert not hasattr(pipeline_mod, "_commit_healed_edits")
    assert not hasattr(pipeline_mod, "_paddle_corroborates_printed_value")
    assert hasattr(pipeline_mod, "_detect_confirmed_print_errors")

    # 2. Verify 429 retry spans >= 60s RPM/TPM window and honors Retry-After
    slept: list[float] = []
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: slept.append(float(s)))

    calls = {"n": 0}

    def fake_post(url: str, **kwargs: Any) -> httpx.Response:
        calls["n"] += 1
        req = httpx.Request("POST", url)
        if calls["n"] <= 5:
            return httpx.Response(429, json={"error": "rate_limit"}, request=req)
        return httpx.Response(200, json={"ok": True}, request=req)

    dummy_client = httpx.Client()
    monkeypatch.setattr(dummy_client, "post", fake_post)
    resp, _lat = _post_with_retry(dummy_client, "https://example.invalid/v1/chat", payload={})
    assert resp.status_code == 200
    assert calls["n"] == 6
    assert len(slept) == 5
    assert sum(slept) >= 60.0

    slept.clear()
    ra_calls = {"n": 0}

    def fake_post_ra(url: str, **kwargs: Any) -> httpx.Response:
        ra_calls["n"] += 1
        req = httpx.Request("POST", url)
        if ra_calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "45"}, json={"error": "rate_limit"}, request=req)
        return httpx.Response(200, json={"ok": True}, request=req)

    monkeypatch.setattr(dummy_client, "post", fake_post_ra)
    resp_ra, _ = _post_with_retry(dummy_client, "https://example.invalid/v1/chat", payload={})
    assert resp_ra.status_code == 200
    assert slept == [45.0]
    dummy_client.close()

    # 3. GeminiHydrogenClient safe on empty candidates and content: None
    gem = GeminiHydrogenClient(api_key="fake-key")
    payloads = [
        {"promptFeedback": {"blockReason": "OTHER"}, "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 0}},
        {"candidates": [{"finishReason": "MAX_TOKENS", "content": None}], "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 0}},
    ]
    idx = {"i": 0}

    def fake_gem_post(client: httpx.Client, url: str, payload: dict[str, Any], **kwargs: Any) -> tuple[httpx.Response, float]:
        body = payloads[idx["i"]]
        idx["i"] += 1
        return httpx.Response(200, json=body, request=httpx.Request("POST", url)), 0.01

    monkeypatch.setattr(llm_mod, "_post_with_retry", fake_gem_post)
    r_empty = gem._call_b64_webp("AAAA", "sys", "usr")
    assert r_empty.parsed_json is None
    assert r_empty.content == ""
    assert r_empty.error is not None

    r_null = gem._call_b64_webp("AAAA", "sys", "usr")
    assert r_null.parsed_json is None
    assert r_null.content == ""
    assert r_null.finish_reason == "MAX_TOKENS"
    gem.close()

    # 4. Shared thread-safe client across pages in extract_volume (1 lifecycle instead of 4)
    pdf_path = tmp_path / "four_pages.pdf"
    imgs = [Image.new("RGB", (900, 1200), (255, 255, 255)) for _ in range(3)]
    Image.new("RGB", (900, 1200), (255, 255, 255)).save(pdf_path, "PDF", resolution=150.0, save_all=True, append_images=imgs)

    client_inits = {"ember": 0, "paddle": 0, "ember_closed": 0, "paddle_closed": 0}

    class CountingEmber:
        model = "muse-ember-1.1"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            client_inits["ember"] += 1

        def close(self) -> None:
            client_inits["ember_closed"] += 1

        def extract_image(self, image_path: Path, **kwargs: Any) -> ExtractionResult:
            return _make_result(_make_extraction_table(image_path.stem), cost_usd=0.001)

    class CountingPaddle:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            client_inits["paddle"] += 1

        def close(self) -> None:
            client_inits["paddle_closed"] += 1

        def analyze_page(self, image_path: Path, sidecar_path: Path | None = None, **kwargs: Any) -> PaddlePageResult:
            res = PaddlePageResult(blocks=[], table_blocks=[], markdown_text="ok", latency_s=0.01, raw_result={})
            if sidecar_path is not None:
                save_paddle_sidecar(res, sidecar_path)
            return res

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", CountingEmber)
    monkeypatch.setattr(pipeline_mod, "PaddleOCRClient", CountingPaddle)

    extract_volume(
        ia_id="shared_client_vol",
        start_page=1,
        end_page=4,
        out_dir=tmp_path / "shared_vol",
        pdf_path=pdf_path,
        enable_paddle=True,
        backup_model="none",
        workers=3,
    )
    assert client_inits["ember"] == 1
    assert client_inits["paddle"] == 1
    assert client_inits["ember_closed"] == 1
    assert client_inits["paddle_closed"] == 1


def test_canonical_zero_drift_broadsheet_prerotation_w2000_and_w3000(tmp_path: Path) -> None:
    # Verify real archival scans in workspace directly
    real_1872_sideways = Path("data/bombay_1872_part3/scans/n0751.jpg")
    if real_1872_sideways.exists():
        assert detect_broadsheet_rotation_cw(real_1872_sideways) == 90
    real_1961_upright = Path("data/census_1961_india_pca_slice/scans/n0087.jpg")
    if real_1961_upright.exists():
        assert detect_broadsheet_rotation_cw(real_1961_upright) == 0

    # Build a 2-page high-res PDF (> 2100px native width): page 1 is sideways 90° CCW (needs 90° CW), page 2 is upright (0°)
    sideways_im = _draw_printed_table_image(width=3200, height=2300, rotate_ccw_deg=90, num_rows=16)
    assert sideways_im.size == (2300, 3200)
    upright_im = _draw_printed_table_image(width=2400, height=3200, rotate_ccw_deg=0, num_rows=16)

    pdf_path = tmp_path / "broadsheet_mix.pdf"
    sideways_im.save(pdf_path, "PDF", resolution=300.0, save_all=True, append_images=[upright_im])

    vol_dir = tmp_path / "broadsheet_vol"
    scans_dir = vol_dir / "scans"
    client = LocalPDFClient(pdf_path, doc_id="broadsheet_vol")

    s1 = client.render_page_image(scan_page=1, dest_dir=scans_dir, width=2000)
    s2 = client.render_page_image(scan_page=2, dest_dir=scans_dir, width=2000)
    (vol_dir / "volume_metadata.json").write_text(
        json.dumps(client.build_volume_custodial_metadata(), indent=2),
        encoding="utf-8",
    )

    # Page 1 was rotated 90° CW into upright landscape (width > height)!
    assert s1.applied_rotation_deg == 90
    assert s1.raw_source_sha256 != ""
    assert s1.raw_source_sha256 != s1.image_sha256
    assert s1.width > s1.height
    assert s1.to_image_provenance()["applied_rotation_deg"] == 90
    assert s1.to_image_provenance()["raw_source_sha256"] == s1.raw_source_sha256

    # Page 2 stayed upright (0° rotation)
    assert s2.applied_rotation_deg == 0
    assert s2.height > s2.width

    # Idempotent cache hit: calling render_page_image again must NOT double-rotate!
    s1_cached = client.render_page_image(scan_page=1, dest_dir=scans_dir, width=2000)
    assert s1_cached.applied_rotation_deg == 90
    assert s1_cached.dims_px == s1.dims_px
    assert s1_cached.image_sha256 == s1.image_sha256

    # _ensure_highres_scan (_w3000) must apply the EXACT same 90° CW rotation -> zero coordinate drift!
    hi_p1 = _ensure_highres_scan("broadsheet_vol", 1, scans_dir, s1.local_path)
    assert hi_p1.name == "n0001_w3000.jpg"
    with Image.open(hi_p1) as hi_im:
        hi_w, hi_h = hi_im.size
    assert hi_w > hi_h
    assert pytest.approx(hi_w / s1.width, abs=0.02) == 1.5
    assert pytest.approx(hi_h / s1.height, abs=0.02) == 1.5


def test_paddle_html_table_to_schema_right_hand_label_columns() -> None:
    # 1971 PCA recto layout: data columns on the LEFT, repeated (T/R/U, State/District) on the RIGHT
    recto_html = """
    <table>
      <tr>
        <th>Non-Workers</th><th>Non-Workers</th><th>Marginal</th><th>Total</th>
        <th>T/R/U</th><th>State / District</th>
      </tr>
      <tr>
        <th>Males</th><th>Females</th><th>Males</th><th>Females</th>
        <th></th><th></th>
      </tr>
      <tr>
        <td>12,450</td><td>18,320</td><td>1,120</td><td>2,340</td><td>Total</td><td>1. Andhra Pradesh</td>
      </tr>
      <tr>
        <td>9,100</td><td>14,000</td><td>980</td><td>2,100</td><td>Rural</td><td>1. Andhra Pradesh</td>
      </tr>
      <tr>
        <td>3,350</td><td>4,320</td><td>140</td><td>240</td><td>Urban</td><td>1. Andhra Pradesh</td>
      </tr>
      <tr>
        <td>5,410</td><td>7,880</td><td>410</td><td>890</td><td>Total</td><td>2. Srikakulam</td>
      </tr>
    </table>
    """
    cols_r, rows_r = html_table_to_schema(recto_html, expected_cols=4)
    assert len(cols_r) == 4
    assert cols_r[0]["header_path"][0] == "Non-Workers"
    assert len(rows_r) == 4
    assert rows_r[0]["cells"] == ["12,450", "18,320", "1,120", "2,340"]
    assert "Andhra Pradesh" in rows_r[0]["row_label"]
    assert "Total" in rows_r[0]["row_label"]

    # Standard left-label table still strips left columns cleanly
    verso_html = """
    <table>
      <tr><th>Sl.</th><th>District</th><th>T/R/U</th><th>Persons</th><th>Males</th><th>Females</th></tr>
      <tr><td>1</td><td>Srikakulam</td><td>Total</td><td>2,589,991</td><td>1,280,000</td><td>1,309,991</td></tr>
      <tr><td>1</td><td>Srikakulam</td><td>Rural</td><td>2,310,000</td><td>1,140,000</td><td>1,170,000</td></tr>
    </table>
    """
    cols_v, rows_v = html_table_to_schema(verso_html, expected_cols=3)
    assert len(cols_v) == 3
    assert rows_v[0]["cells"] == ["2,589,991", "1,280,000", "1,309,991"]
    assert "Srikakulam" in rows_v[0]["row_label"]


def test_leaf_header_crop_tall_table_context_and_paddle_y_anchors(tmp_path: Path) -> None:
    tall_im = _draw_printed_table_image(width=1500, height=2300, multi_level_header=True, num_rows=42)
    img_path = tmp_path / "tall_multilevel.jpg"
    tall_im.save(img_path, format="JPEG", quality=92)

    layout = detect_table_layout(img_path)
    # In _draw_printed_table_image(multi_level_header=True), top_y=155, mid_rule_y=265 (gap 110 >= min_hdr_gap),
    # leaf headers ("Persons/Males/Females") sit at y=277..310, num_rule_y=317, col numbers at y=323..350, hdr_bot_y=355.
    # Previously detect_table_layout stopped at y_main=265 ABOVE Persons/Males/Females! Now header_bottom_y >= 340!
    assert layout.header_bottom_y >= 340

    paddle_blocks = [
        {"block_label": "table", "block_bbox": [80, 155, 1420, 2100]},
    ]
    crop_im, spec = crop_row_band(
        img_path,
        row_indices=[20],
        total_rows=42,
        paddle_blocks=paddle_blocks,
        upscale=1.0,
        context_rows=1,  # Tall table (>=35 rows) widens effective context to >=3 rows!
        layout=layout,
    )
    # box_px is (col_x0, crop_y0, band_w, band_h) in source image pixels; >=7 row slots + generous pad_y >= 240px
    assert spec.box_px[3] >= 240
    assert crop_im.size[1] > spec.box_px[3] + 150


def test_anti_transplant_anti_illegible_precrop_2d_heal_circuit_breaker_and_jbig2_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    schema = load_schema(SCHEMA_PATH)

    # 1. Anti-transplant in _match_crop_row_to_table_row:
    target_row = {"row_type": "data", "row_label": "Tenali (M)", "cells": ["U", "102,937", "52,100", "50,837"]}
    crop_rows_bad = [
        {"row_type": "data", "row_label": "", "cells": ["U", "136,710", "70,000", "66,710"]},
        {"row_type": "total", "row_label": "Total", "cells": ["T", "500,000", "255,000", "245,000"]},
    ]
    assert _match_crop_row_to_table_row(target_row, crop_rows_bad, col_map=[0, 1, 2, 3]) is None

    crop_rows_other_city = [
        {"row_type": "data", "row_label": "Kurnool (M)", "cells": ["U", "136,710", "70,000", "66,710"]},
    ]
    assert _match_crop_row_to_table_row(target_row, crop_rows_other_city, col_map=[0, 1, 2, 3]) is None

    crop_rows_good = [
        {"row_type": "data", "row_label": "Tenali (M)", "cells": ["U", "102,937", "52,100", "50,837"]},
    ]
    matched = _match_crop_row_to_table_row(target_row, crop_rows_good, col_map=[0, 1, 2, 3])
    assert matched is not None
    assert matched["cells"][1] == "102,937"

    # 2. Anti-illegible regression guard in _surgical_row_crop_retry & Stage-1 zoomed errata commits
    scan_path = tmp_path / "anti_ill.jpg"
    _draw_printed_table_image(width=1200, height=1600, num_rows=5).save(scan_path, format="JPEG", quality=85)
    monkeypatch.setattr(pipeline_mod, "_ensure_highres_scan", lambda *a, **kw: scan_path)
    sha = hashlib.sha256(scan_path.read_bytes()).hexdigest()
    scan_obj = PageScan(
        ia_id="v_ill",
        scan_page=1,
        local_path=scan_path,
        source_page_url="https://archive.org/details/v_ill/page/n1",
        dims_px=(1200, 1600),
        image_mode="RGB",
        image_sha256=sha,
    )
    base_tbl = _make_extraction_table(
        "Anti Illegible Table",
        rows=[
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "District A", "cells": ["109", "60", "40"]},
        ],
    )
    base_rep = reconcile_table(base_tbl)
    assert base_rep.failed == 1

    class IllegibleProducingClient:
        model = "muse-ember-1.1"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, image: Image.Image, **kwargs: Any) -> ExtractionResult:
            ill_tbl = _make_extraction_table(
                "Anti Illegible Table",
                rows=[
                    {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "District A", "cells": ["[illegible]00", "60", "40"]},
                ],
            )
            return _make_result(ill_tbl, cost_usd=0.001)

    crops_prov: list[dict[str, Any]] = []
    tiers_used: list[str] = ["tier1_ember"]
    out_tbl, _out_rep, cost = _surgical_row_crop_retry(
        table=base_tbl,
        report=base_rep,
        scan=scan_obj,
        scans_dir=tmp_path,
        crops_dir=tmp_path / "surg_crops",
        raw_dir=tmp_path / "surg_raw",
        paddle_res=None,
        ember=IllegibleProducingClient(),  # type: ignore[arg-type]
        sys_prompt="sys",
        schema=schema,
        tiers_used=tiers_used,
        crops_provenance=crops_prov,
    )
    assert cost == pytest.approx(0.001)
    # Must REJECT the [illegible] regression and preserve "109"!
    assert out_tbl["rows"][0]["cells"][0] == "109"

    # Also verify _verify_errata_with_zoomed_crops (_try_commit_stitched_edits) rejects [illegible] regressions
    vol_ill = tmp_path / "vol_ill_stage1"
    for d in (vol_ill / "scans", vol_ill / "pages", vol_ill / "stage1" / "crops", vol_ill / "stage1" / "raw"):
        d.mkdir(parents=True, exist_ok=True)
    (vol_ill / "scans" / "n0001.jpg").write_bytes(scan_path.read_bytes())
    rec_ill = _make_page_record("v_ill", 1, vol_ill / "scans" / "n0001.jpg", base_tbl)
    (vol_ill / "pages" / "n0001.json").write_text(json.dumps(rec_ill, indent=2), encoding="utf-8")

    class IllegibleFlash:
        model = "gemini-3.8-flash"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, image: Image.Image, **kwargs: Any) -> ExtractionResult:
            return IllegibleProducingClient().extract_pil_image(image)

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", IllegibleProducingClient)
    monkeypatch.setattr(pipeline_mod, "GeminiFlashClient", IllegibleFlash)
    recs_ill = [rec_ill]
    _verify_errata_with_zoomed_crops(
        ia_id="v_ill",
        ordered_records=recs_ill,
        scans_dir=vol_ill / "scans",
        pages_dir=vol_ill / "pages",
        crops_dir=vol_ill / "stage1" / "crops",
        raw_dir=vol_ill / "stage1" / "raw",
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    assert recs_ill[0]["extraction"]["rows"][0]["cells"][0] == "109"

    # 3. Verify _assemble_tables_from_records calls stitch_horizontal_spread_chain via getattr when available
    chain_called = {"count": 0}

    def fake_chain(tables: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        chain_called["count"] += 1
        return tables, ["chain_hook_ran"]

    monkeypatch.setattr(stitch_mod, "stitch_horizontal_spread_chain", fake_chain, raising=False)
    _, warns = _assemble_tables_from_records(recs_ill, stitch_continuations=True)
    assert chain_called["count"] == 1
    assert "chain_hook_ran" in warns
    monkeypatch.delattr(stitch_mod, "stitch_horizontal_spread_chain", raising=False)

    # 4. Pre-crop $0 2D Paddle heal closes orthogonal single-cell typo BEFORE spending $ on VLM crops
    vol2d = tmp_path / "vol_2d_precrop"
    s2d = vol2d / "scans"
    p2d = vol2d / "pages"
    pad2d = p2d / "paddle"
    for d in (s2d, pad2d, vol2d / "stage1" / "crops", vol2d / "stage1" / "raw"):
        d.mkdir(parents=True, exist_ok=True)
    (s2d / "n0001.jpg").write_bytes(scan_path.read_bytes())

    tbl_2d = _make_extraction_table(
        "2D Heal Before Crop",
        rows=[
            # Row 0 has typo 69 instead of 60 -> fails horizontal P=M+F (100 != 69+40) AND vertical total (100 != 69+40)!
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "District A", "cells": ["100", "69", "40"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "District B", "cells": ["80", "40", "40"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["180", "100", "80"]},
        ],
    )
    pad_html = (
        "<table>"
        "<tr><th>District</th><th>Persons</th><th>Males</th><th>Females</th></tr>"
        "<tr><td>District A</td><td>100</td><td>60</td><td>40</td></tr>"
        "<tr><td>District B</td><td>80</td><td>40</td><td>40</td></tr>"
        "<tr><td>Total</td><td>180</td><td>100</td><td>80</td></tr>"
        "</table>"
    )
    (pad2d / "n0001.paddle.json").write_text(
        json.dumps(
            {
                "blocks": [{"block_label": "table", "block_content": pad_html, "block_bbox": [50, 150, 1150, 900]}],
                "table_blocks": [{"block_label": "table", "block_content": pad_html, "block_bbox": [50, 150, 1150, 900]}],
                "markdown_text": pad_html,
                "latency_s": 0.01,
                "raw_result": {},
            }
        ),
        encoding="utf-8",
    )
    rec_2d = _make_page_record(
        "vol_2d_precrop",
        1,
        s2d / "n0001.jpg",
        tbl_2d,
        paddle_sidecar=str(pad2d / "n0001.paddle.json"),
    )
    (p2d / "n0001.json").write_text(json.dumps(rec_2d, indent=2), encoding="utf-8")

    class FailIfCropCalledEmber:
        model = "muse-ember-1.1"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, *args: Any, **kwargs: Any) -> ExtractionResult:
            raise AssertionError("Pre-crop $0 2D Paddle heal should have eliminated all errata crop calls!")

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", FailIfCropCalledEmber)
    recs_2d = [rec_2d]
    _verify_errata_with_zoomed_crops(
        ia_id="vol_2d_precrop",
        ordered_records=recs_2d,
        scans_dir=s2d,
        pages_dir=p2d,
        crops_dir=vol2d / "stage1" / "crops",
        raw_dir=vol2d / "stage1" / "raw",
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    assert recs_2d[0]["extraction"]["rows"][0]["cells"][1] == "60"
    saved_2d_rec = json.loads((p2d / "n0001.json").read_text(encoding="utf-8"))
    assert saved_2d_rec["extraction"]["rows"][0]["cells"][1] == "60"

    # 5. Systematic multi-col rule circuit-breaker (>=50% rows failing one multi-col rule with one-sided residuals -> $0 warning, 0 VLM calls)
    vol_cb = tmp_path / "vol_cb"
    s_cb = vol_cb / "scans"
    p_cb = vol_cb / "pages"
    for d in (s_cb, p_cb, vol_cb / "stage1" / "crops", vol_cb / "stage1" / "raw"):
        d.mkdir(parents=True, exist_ok=True)
    (s_cb / "n0001.jpg").write_bytes(scan_path.read_bytes())

    cb_rows = [
        {
            "row_index": i,
            "row_type": "data",
            "group_path": [],
            "row_label": f"District {i + 1}",
            "cells": [str(1000 + i * 100), str(400 + i * 40), str(350 + i * 40)],
        }
        for i in range(8)
    ]
    rec_cb = _make_page_record("vol_cb", 1, s_cb / "n0001.jpg", _make_extraction_table("Systematic Partial Spread", rows=cb_rows))
    (p_cb / "n0001.json").write_text(json.dumps(rec_cb, indent=2), encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        _verify_errata_with_zoomed_crops(
            ia_id="vol_cb",
            ordered_records=[rec_cb],
            scans_dir=s_cb,
            pages_dir=p_cb,
            crops_dir=vol_cb / "stage1" / "crops",
            raw_dir=vol_cb / "stage1" / "raw",
            schema=schema,
            backup_model="flash",
            workers=1,
        )
    assert any("circuit-breaker" in rec.message.lower() for rec in caplog.records)

    # 6. JBIG2 Stage-B gate: on jbig2_detected=True, skip Stage-B Flash on >4-cell wide sums
    vol_jb = tmp_path / "vol_jbig2"
    s_jb = vol_jb / "scans"
    p_jb = vol_jb / "pages"
    for d in (s_jb, p_jb, vol_jb / "stage1" / "crops", vol_jb / "stage1" / "raw"):
        d.mkdir(parents=True, exist_ok=True)
    (s_jb / "n0001.jpg").write_bytes(scan_path.read_bytes())
    (vol_jb / "volume_metadata.json").write_text(
        json.dumps({"source": {"jbig2_detected": True}}),
        encoding="utf-8",
    )

    wide_tbl = {
        "page_class": "data_table",
        "printed_page_number": "1",
        "table_title": "Wide Vertical Sum on JBIG2",
        "continues_from_prev_page": False,
        "continues_to_next_page": False,
        "columns": [{"col_index": 0, "printed_col_num": "2", "header_path": ["Population"]}],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "Taluk 1", "cells": ["100"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "Taluk 2", "cells": ["100"]},
            {"row_index": 2, "row_type": "data", "group_path": [], "row_label": "Taluk 3", "cells": ["100"]},
            {"row_index": 3, "row_type": "data", "group_path": [], "row_label": "Taluk 4", "cells": ["100"]},
            {"row_index": 4, "row_type": "data", "group_path": [], "row_label": "Taluk 5", "cells": ["100"]},
            {"row_index": 5, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["508"]},
        ],
        "footnotes": [],
        "prose_text": "",
    }
    rec_jb = _make_page_record("vol_jbig2", 1, s_jb / "n0001.jpg", wide_tbl)
    (p_jb / "n0001.json").write_text(json.dumps(rec_jb, indent=2), encoding="utf-8")

    stage_a_calls = {"count": 0}
    stage_b_calls = {"count": 0}

    class AgreeingStageAEmber:
        model = "muse-ember-1.1"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, *args: Any, **kwargs: Any) -> ExtractionResult:
            stage_a_calls["count"] += 1
            return _make_result(wide_tbl, cost_usd=0.001)

    class ForbiddenOnWideJBIG2Flash:
        model = "gemini-3.8-flash"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, *args: Any, **kwargs: Any) -> ExtractionResult:
            stage_b_calls["count"] += 1
            return _make_result(wide_tbl, model=self.model, cost_usd=0.003)

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", AgreeingStageAEmber)
    monkeypatch.setattr(pipeline_mod, "GeminiFlashClient", ForbiddenOnWideJBIG2Flash)

    _verify_errata_with_zoomed_crops(
        ia_id="vol_jbig2",
        ordered_records=[rec_jb],
        scans_dir=s_jb,
        pages_dir=p_jb,
        crops_dir=vol_jb / "stage1" / "crops",
        raw_dir=vol_jb / "stage1" / "raw",
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    assert stage_a_calls["count"] == 1
    assert stage_b_calls["count"] == 0


def test_multispread_chain_crop_routing_and_2d_paddle_heal_propagation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Spread-2 (`spread_slot=1`) crop plans & 2D Paddle heals route to n0003/n0004 (not Spread-1 n0001/n0002)."""
    schema = load_schema(SCHEMA_PATH)
    vol = tmp_path / "vol_multispread"
    scans_dir = vol / "scans"
    pages_dir = vol / "pages"
    for d in (scans_dir, pages_dir, vol / "stage1" / "crops", vol / "stage1" / "raw"):
        d.mkdir(parents=True, exist_ok=True)

    for sp in (1, 2, 3, 4):
        _draw_printed_table_image(width=1200, height=1600, num_rows=4).save(
            scans_dir / f"n{sp:04d}.jpg",
            format="JPEG",
            quality=85,
        )
    monkeypatch.setattr(pipeline_mod, "_ensure_highres_scan", lambda _ia, sp, sd, fb: sd / f"n{sp:04d}.jpg")

    # Spread 1: n0001 (cols 2..4: Total Pop P/M/F — clean) + n0002 (cols 5..7: Literates P/M/F — clean)
    s1_v = {
        "page_class": "data_table",
        "printed_page_number": "10",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "continues_from_prev_page": False,
        "continues_to_next_page": True,
        "columns": [
            {"col_index": 0, "printed_col_num": "2", "header_path": ["Total Population", "Persons"]},
            {"col_index": 1, "printed_col_num": "3", "header_path": ["Total Population", "Males"]},
            {"col_index": 2, "printed_col_num": "4", "header_path": ["Total Population", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. District Alpha", "cells": ["1,000", "600", "400"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "2. District Beta", "cells": ["800", "450", "350"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["1,800", "1,050", "750"]},
        ],
        "footnotes": [],
        "prose_text": "",
    }
    s1_r = {
        "page_class": "data_table",
        "printed_page_number": "11",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "continues_from_prev_page": True,
        "continues_to_next_page": True,
        "columns": [
            {"col_index": 0, "printed_col_num": "5", "header_path": ["Literates", "Persons"]},
            {"col_index": 1, "printed_col_num": "6", "header_path": ["Literates", "Males"]},
            {"col_index": 2, "printed_col_num": "7", "header_path": ["Literates", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["500", "350", "150"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["400", "250", "150"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "", "cells": ["900", "600", "300"]},
        ],
        "footnotes": [],
        "prose_text": "",
    }
    # Spread 2: n0003 (cols 8..10: Main Workers P/M/F — clean) + n0004 (cols 11..13: Non-Workers P/M/F — typo on row 0 col 1: 259 != 250!)
    s2_v = {
        "page_class": "data_table",
        "printed_page_number": "12",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "continues_from_prev_page": True,
        "continues_to_next_page": True,
        "columns": [
            {"col_index": 0, "printed_col_num": "8", "header_path": ["Main Workers", "Persons"]},
            {"col_index": 1, "printed_col_num": "9", "header_path": ["Main Workers", "Males"]},
            {"col_index": 2, "printed_col_num": "10", "header_path": ["Main Workers", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "1. District Alpha", "cells": ["600", "350", "250"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "2. District Beta", "cells": ["500", "300", "200"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "Total", "cells": ["1,100", "650", "450"]},
        ],
        "footnotes": [],
        "prose_text": "",
    }
    s2_r = {
        "page_class": "data_table",
        "printed_page_number": "13",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT",
        "continues_from_prev_page": True,
        "continues_to_next_page": False,
        "columns": [
            {"col_index": 0, "printed_col_num": "11", "header_path": ["Non-Workers", "Persons"]},
            {"col_index": 1, "printed_col_num": "12", "header_path": ["Non-Workers", "Males"]},
            {"col_index": 2, "printed_col_num": "13", "header_path": ["Non-Workers", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": [], "row_label": "", "cells": ["400", "259", "150"]},
            {"row_index": 1, "row_type": "data", "group_path": [], "row_label": "", "cells": ["300", "150", "150"]},
            {"row_index": 2, "row_type": "total", "group_path": [], "row_label": "", "cells": ["700", "400", "300"]},
        ],
        "footnotes": [],
        "prose_text": "",
    }

    recs = [
        _make_page_record("ms_vol", 1, scans_dir / "n0001.jpg", s1_v),
        _make_page_record("ms_vol", 2, scans_dir / "n0002.jpg", s1_r),
        _make_page_record("ms_vol", 3, scans_dir / "n0003.jpg", s2_v),
        _make_page_record("ms_vol", 4, scans_dir / "n0004.jpg", s2_r),
    ]
    for rec in recs:
        (pages_dir / f"n{rec['scan_page']:04d}.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")

    # Verify chained assembly produces 1 unified 12-col table with spread_slot in {0, 1}
    assembled, _ = _assemble_tables_from_records(recs, stitch_continuations=True)
    assert len(assembled) == 1
    assert len(assembled[0]["columns"]) == 12
    assert assembled[0]["columns"][9]["spread_slot"] == 1
    assert assembled[0]["columns"][9]["spread_half"] == "recto"

    # Stage-A zoomed crop MUST crop n0004 (Spread 2 recto), NEVER n0002 (Spread 1 recto)!
    cropped_raw_names: list[str] = []

    class Spread2HealingEmber:
        model = "muse-ember-1.1"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_pil_image(self, image: Image.Image, **kwargs: Any) -> ExtractionResult:
            healed_s2_r = json.loads(json.dumps(s2_r))
            healed_s2_r["rows"][0]["cells"] = ["400", "250", "150"]
            return _make_result(healed_s2_r, cost_usd=0.001)

    class UnusedFlash:
        model = "gemini-3.8-flash"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(pipeline_mod, "MuseEmberClient", Spread2HealingEmber)
    monkeypatch.setattr(pipeline_mod, "GeminiFlashClient", UnusedFlash)

    _verify_errata_with_zoomed_crops(
        ia_id="ms_vol",
        ordered_records=recs,
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        crops_dir=vol / "stage1" / "crops",
        raw_dir=vol / "stage1" / "raw",
        schema=schema,
        backup_model="flash",
        workers=1,
    )
    cropped_raw_names.extend(sorted(p.name for p in (vol / "stage1" / "raw").glob("*.raw.json")))
    assert any(n.startswith("n0004.") for n in cropped_raw_names)
    assert not any(n.startswith(("n0001.", "n0002.")) for n in cropped_raw_names)
    saved_n0004 = json.loads((pages_dir / "n0004.json").read_text(encoding="utf-8"))
    assert saved_n0004["extraction"]["rows"][0]["cells"][1] == "250"


def test_broadsheet_vertical_continuation_never_triggers_guided_recto_truncation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify headerless rotated broadsheet continuations with disjoint entities stitch vertically and skip guided_recto."""
    schema = load_schema(SCHEMA_PATH)
    vol = tmp_path / "vol_broadsheet_cont"
    scans_dir = vol / "scans"
    pages_dir = vol / "pages"
    for d in (scans_dir, pages_dir, vol / "stage1" / "crops", vol / "stage1" / "raw"):
        d.mkdir(parents=True, exist_ok=True)

    for sp in (34, 35):
        _draw_printed_table_image(width=2000, height=1400, num_rows=6).save(
            scans_dir / f"n{sp:04d}.jpg",
            format="JPEG",
            quality=85,
        )

    p34_ext = {
        "page_class": "data_table",
        "printed_page_number": "XXX",
        "table_title": "UNION PRIMARY CENSUS ABSTRACT — 1971",
        "spread_half": "verso_left",
        "continues_from_prev_page": False,
        "continues_to_next_page": True,
        "columns": [
            {"col_index": 0, "printed_col_num": "12", "header_path": ["Scheduled Tribes", "Persons"]},
            {"col_index": 1, "printed_col_num": "13", "header_path": ["Scheduled Tribes", "Males"]},
            {"col_index": 2, "printed_col_num": "14", "header_path": ["Scheduled Tribes", "Females"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["1. Andhra Pradesh"], "row_label": "T", "cells": ["1,657,657", "840,022", "817,635"]},
            {"row_index": 1, "row_type": "data", "group_path": ["2. Assam"], "row_label": "T", "cells": ["1,919,947", "974,668", "945,279"]},
            {"row_index": 2, "row_type": "data", "group_path": ["3. Bihar"], "row_label": "T", "cells": ["4,932,767", "2,462,265", "2,470,502"]},
        ],
        "footnotes": [],
        "prose_text": "",
    }
    # Headerless continuation mis-tagged recto_right by VLM, with 5 disjoint states
    p35_ext = {
        "page_class": "data_table",
        "printed_page_number": "XXXI",
        "table_title": "",
        "spread_half": "recto_right",
        "continues_from_prev_page": True,
        "continues_to_next_page": False,
        "columns": [
            {"col_index": 0, "printed_col_num": "", "header_path": ["col_1"]},
            {"col_index": 1, "printed_col_num": "", "header_path": ["col_2"]},
            {"col_index": 2, "printed_col_num": "", "header_path": ["col_3"]},
        ],
        "rows": [
            {"row_index": 0, "row_type": "data", "group_path": ["13. Mysore"], "row_label": "T", "cells": ["231,268", "118,203", "113,065"]},
            {"row_index": 1, "row_type": "data", "group_path": ["14. Nagaland"], "row_label": "T", "cells": ["457,602", "231,921", "225,681"]},
            {"row_index": 2, "row_type": "data", "group_path": ["15. Orissa"], "row_label": "T", "cells": ["5,071,937", "2,526,663", "2,545,274"]},
            {"row_index": 3, "row_type": "data", "group_path": ["5. Delhi"], "row_label": "T", "cells": ["..", "..", ".."]},
            {"row_index": 4, "row_type": "data", "group_path": ["8. Pondicherry"], "row_label": "T", "cells": ["..", "..", ".."]},
        ],
        "footnotes": [],
        "prose_text": "",
    }
    r34 = _make_page_record("rot_vol", 34, scans_dir / "n0034.jpg", p34_ext)
    r35 = _make_page_record("rot_vol", 35, scans_dir / "n0035.jpg", p35_ext)
    r34["image_provenance"]["applied_rotation_deg"] = 90
    r35["image_provenance"]["applied_rotation_deg"] = 90

    class MustNotRunGuidedRectoEmber:
        model = "muse-ember-1.1"

        def extract_image(self, *args: Any, **kwargs: Any) -> ExtractionResult:
            raise AssertionError("_retry_mismatched_spreads must NOT fire guided_recto on vertical broadsheet continuation!")

        def extract_pil_image(self, *args: Any, **kwargs: Any) -> ExtractionResult:
            raise AssertionError("_retry_mismatched_spreads must NOT fire guided_recto on vertical broadsheet continuation!")

    pipeline_mod._retry_mismatched_spreads(
        [r34, r35],
        scans_dir=scans_dir,
        pages_dir=pages_dir,
        raw_dir=vol / "stage1" / "raw",
        crops_dir=vol / "stage1" / "crops",
        schema=schema,
        ember_client=MustNotRunGuidedRectoEmber(),  # type: ignore[arg-type]
    )
    assert len(r35["extraction"]["rows"]) == 5
    assembled, _ = _assemble_tables_from_records([r34, r35], stitch_continuations=True)
    assert len(assembled) == 1
    assert len(assembled[0]["columns"]) == 3
    assert len(assembled[0]["rows"]) == 8


