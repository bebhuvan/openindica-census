"""5-layer archival provenance and scholarly metadata emitters for OpenIndica-Census.

Produces standards-compliant volume metadata aligned with OpenIndica's PROVENANCE.md:
- Layer 1: ``volume_metadata.json`` (Dublin Core + source Internet Archive + rights)
- Layer 2/3/4: ``pages.jsonl`` (per-page image/crop, model/prompt, and QA audit trail)
- Standards packages:
  - Frictionless Tabular Data Package (``datapackage.json``)
  - Citation File Format 1.2.0 (``CITATION.cff``)
  - MLCommons Croissant 1.0 JSON-LD (``croissant.json``)
  - DDI-Codebook 2.5 XML (``ddi_codebook.xml``)
  - Immutable SHA-256 release manifest (``MANIFEST.sha256``)
"""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DDI_NS = "ddi:codebook:2_5"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

VERIFICATION_STATUS_VALUES = [
    "verified_exact",
    "unchecked",
    "extraction_error_healed",
    "confirmed_source_print_error",
    "flagged_discrepancy",
    "illegible",
]

ROW_TYPE_VALUES = [
    "data",
    "subtotal",
    "total",
    "grand_total",
    "section_header",
]

TIDY_SCHEMA_FIELDS: list[dict[str, Any]] = [
    {
        "name": "table_id",
        "type": "string",
        "title": "Assembled Table Identifier",
        "description": "Canonical assembled table identifier (<ia_id>_t<NNN>_n<PPPP>).",
        "constraints": {"required": True},
        "x-unit": "identifier",
        "x-universe": "All assembled statistical tables in volume",
    },
    {
        "name": "scan_page",
        "type": "integer",
        "title": "Scan Page Number",
        "description": "1-based Internet Archive BookReader scan sequence index (n<N>).",
        "constraints": {"minimum": 1},
        "x-unit": "page_index",
        "x-universe": "All digitized archival page images",
    },
    {
        "name": "printed_page",
        "type": "string",
        "title": "Printed Page Number",
        "description": "Original printed folio string (may span spreads, e.g. '288-289').",
        "x-unit": "folio_string",
        "x-universe": "All numbered pages in the historical volume",
    },
    {
        "name": "row_index",
        "type": "integer",
        "title": "Row Index",
        "description": "0-based sequential row position within the assembled table.",
        "constraints": {"required": True, "minimum": 0},
        "x-unit": "index",
        "x-universe": "All non-section rows in assembled tables",
    },
    {
        "name": "row_type",
        "type": "string",
        "title": "Row Structural Role",
        "description": "Structural classification of the row within the historical table.",
        "constraints": {"required": True, "enum": ROW_TYPE_VALUES},
        "x-unit": "category",
        "x-universe": "All rows in assembled tables",
    },
    {
        "name": "group_path",
        "type": "string",
        "title": "Hierarchical Row Group Path",
        "description": "Vertical margin, brace, or section hierarchy joined by ' > ' (e.g. 'SIND > KURRACHEE').",
        "x-unit": "hierarchy_path",
        "x-universe": "All grouped geographical or demographic stub rows",
    },
    {
        "name": "row_label_diplomatic",
        "type": "string",
        "title": "Diplomatic Row Label",
        "description": "Verbatim printed row stub label preserving 19th/20th-century orthography, diacritics, ditto marks, and dot leaders.",
        "x-unit": "text",
        "x-universe": "All rows in assembled tables",
    },
    {
        "name": "row_label_tidy",
        "type": "string",
        "title": "Tidy Row Label",
        "description": "Normalized row stub label with leading ditto marks (',,', 'do.', '\"') expanded from the preceding prefix.",
        "x-unit": "text",
        "x-universe": "All rows in assembled tables",
    },
    {
        "name": "col_index",
        "type": "integer",
        "title": "Column Index",
        "description": "0-based data column position within the assembled table.",
        "constraints": {"required": True, "minimum": 0},
        "x-unit": "index",
        "x-universe": "All data columns in assembled tables",
    },
    {
        "name": "printed_col_num",
        "type": "string",
        "title": "Printed Column Number",
        "description": "Column number printed in the original table subheader, or empty string if unnumbered.",
        "x-unit": "identifier",
        "x-universe": "Columns carrying explicit printed column numerals",
    },
    {
        "name": "header_path",
        "type": "string",
        "title": "Column Header Hierarchy",
        "description": "Multi-level column header path from outermost super-header to innermost leaf joined by ' > '.",
        "x-unit": "hierarchy_path",
        "x-universe": "All data columns in assembled tables",
    },
    {
        "name": "raw_text",
        "type": "string",
        "title": "Diplomatic Cell Text",
        "description": "Exact cell transcription preserving raised mid-dots ('4·88'), Rs. a. p. currency triples, nil leaders, footnote marks, and '[illegible]'.",
        "x-unit": "diplomatic_string",
        "x-universe": "All table cells",
    },
    {
        "name": "value_numeric",
        "type": "number",
        "title": "Parsed Numeric Value",
        "description": "Deterministic numeric value parsed from raw_text (0.0 for nil leaders, decimal rupees for Rs. a. p., null for [illegible] or [spanned]).",
        "x-unit": "count_or_percent_or_rupees",
        "x-universe": "All quantifiable table cells",
    },
    {
        "name": "currency_unit",
        "type": "string",
        "title": "Historical Currency Unit",
        "description": "Detected historical monetary unit (e.g. 'Rs.a.p.') when cell expresses Rupees-Annas-Pies, else empty string.",
        "x-unit": "currency_code",
        "x-universe": "Cells in financial, revenue, taxation, or expenditure tables",
    },
    {
        "name": "is_nil",
        "type": "boolean",
        "title": "Nil / Dotted Leader Flag",
        "description": "True if the printed cell represents an archival nil/zero leader ('..', '......', '—', 'nil', or structural blank).",
        "constraints": {"required": True},
        "x-unit": "boolean",
        "x-universe": "All table cells",
    },
    {
        "name": "is_illegible",
        "type": "boolean",
        "title": "Illegible Cell Flag",
        "description": "True if the cell contains '[illegible]' due to ink blots, damage, or binding gutter loss.",
        "constraints": {"required": True},
        "x-unit": "boolean",
        "x-universe": "All table cells",
    },
    {
        "name": "is_straddled",
        "type": "boolean",
        "title": "Straddled / Unsexed Cell Flag",
        "description": "True if the printed value straddles a (Males, Females) pair ('[unsexed]' or '[spanned]').",
        "constraints": {"required": True},
        "x-unit": "boolean",
        "x-universe": "Cells in unsexed or straddled sub-blocks",
    },
    {
        "name": "footnote_marker",
        "type": "string",
        "title": "Footnote Marker",
        "description": "Archival footnote symbol stripped from cell suffix ('*', '†', '‡', '§', '‖', '¶'), if present.",
        "x-unit": "symbol",
        "x-universe": "Cells carrying inline footnote indicators",
    },
    {
        "name": "verification_status",
        "type": "string",
        "title": "Verification Status",
        "description": "Deterministic mathematical and multi-model reconciliation status for the cell.",
        "constraints": {"required": True, "enum": VERIFICATION_STATUS_VALUES},
        "x-unit": "category",
        "x-universe": "All table cells",
    },
    {
        "name": "crop_provenance_ref",
        "type": "string",
        "title": "Crop Provenance Reference",
        "description": "Relative path or identifier to zoomed verification crop image when escalated or logged in errata.",
        "x-unit": "relative_path",
        "x-universe": "Escalated, discrepant, errata, or illegible cells",
    },
    {
        "name": "source_page_url",
        "type": "string",
        "title": "Source Scan URL",
        "description": "Direct 1-click Internet Archive BookReader verification link (https://archive.org/details/<ia_id>/page/n<N>).",
        "x-unit": "uri",
        "x-universe": "All digitized archival cells",
    },
]


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file in 64 KiB chunks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    """Compute hex SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def normalize_volume_meta(
    volume_meta: dict[str, Any] | None,
    ia_id: str | None = None,
) -> dict[str, Any]:
    """Normalize arbitrary or partial volume metadata into the PROVENANCE.md Layer-1 schema."""
    raw = dict(volume_meta or {})
    bib_in = dict(raw.get("bibliographic") or {})
    src_in = dict(raw.get("source") or {})
    rights_in = dict(raw.get("rights") or {})

    doc_id = str(
        raw.get("doc_id")
        or raw.get("ia_id")
        or src_in.get("identifier")
        or ia_id
        or "unknown_volume"
    )
    title = str(
        bib_in.get("title")
        or raw.get("title")
        or f"Historical Census of India ({doc_id})"
    )
    pub_year = bib_in.get("publication_year") or raw.get("publication_year") or raw.get("year")
    if isinstance(pub_year, str) and len(pub_year) >= 4 and pub_year[:4].isdigit():
        pub_year = int(pub_year[:4])

    publisher = str(
        bib_in.get("publisher")
        or raw.get("publisher")
        or "Government Central Press / Office of the Census Commissioner, India"
    )
    edition = str(bib_in.get("edition") or raw.get("edition") or "Official Archival Edition")
    language = bib_in.get("language") or raw.get("language") or ["en"]
    if isinstance(language, str):
        language = [language]
    subjects = bib_in.get("subjects") or raw.get("subjects") or [
        "Census of India",
        "Historical Demography",
        "Population Statistics",
        "India",
    ]
    creators = (
        bib_in.get("creators")
        or bib_in.get("creator")
        or raw.get("creators")
        or raw.get("creator")
        or ["Office of the Census Commissioner, India"]
    )
    if isinstance(creators, str):
        creators = [creators]

    item_url = str(
        src_in.get("item_url")
        or raw.get("url")
        or f"https://archive.org/details/{doc_id}"
    )
    holding = str(
        src_in.get("holding_institution")
        or raw.get("contributor")
        or "Internet Archive Partner Library"
    )
    total_scan_pages = src_in.get("total_scan_pages") or raw.get("total_scan_pages") or raw.get("pages")

    year_phrase = f"Published {pub_year}; " if pub_year else ""
    legal_basis = str(
        rights_in.get("legal_basis")
        or (
            f"{year_phrase}official British/Indian government statistical publication in the public domain "
            "(Indian Copyright Act 1957 s. 28 government work term expired and pre-1931 US public domain where applicable)."
        )
    )

    bib_out = dict(bib_in)
    bib_out.update(
        {
            "title": title,
            "edition": edition,
            "publisher": publisher,
            "publication_year": pub_year,
            "language": list(language),
            "subjects": list(subjects),
            "creators": list(creators),
        }
    )
    src_out = dict(src_in)
    src_out.update(
        {
            "repository": str(src_in.get("repository") or "Internet Archive"),
            "identifier": doc_id,
            "item_url": item_url,
            "source_file": src_in.get("source_file") or f"{doc_id}_jp2.zip",
            "source_sha256": src_in.get("source_sha256"),
            "holding_institution": holding,
            "total_scan_pages": total_scan_pages,
            "ppi": src_in.get("ppi") or raw.get("ppi"),
        }
    )
    rights_out = dict(rights_in)
    rights_out.update(
        {
            "status": str(rights_in.get("status") or "Public Domain"),
            "license_url": str(
                rights_in.get("license_url")
                or "https://creativecommons.org/publicdomain/mark/1.0/"
            ),
            "data_license": str(rights_in.get("data_license") or "CC0-1.0"),
            "data_license_url": str(
                rights_in.get("data_license_url")
                or "https://creativecommons.org/publicdomain/zero/1.0/"
            ),
            "legal_basis": legal_basis,
            "attribution_note": str(
                rights_in.get("attribution_note")
                or "Original scan courtesy of Internet Archive / holding library; OpenIndica-Census transcription and structured tables released under CC0 1.0."
            ),
        }
    )
    dc_in = dict(raw.get("dublin_core") or {})
    dc_desc = str(
        bib_in.get("description")
        or dc_in.get("dc:description")
        or (
            f"Scholarly digitized archival dataset and mathematically reconciled tables from '{title}' "
            f"(Internet Archive identifier: {doc_id})."
        )
    )
    dc_out = dict(dc_in)
    dc_out.update(
        {
            "title": title,
            "creator": list(creators),
            "subject": list(subjects),
            "description": dc_desc,
            "publisher": publisher,
            "date": str(pub_year) if pub_year else str(bib_in.get("date") or ""),
            "type": "Dataset",
            "format": ["application/parquet", "text/csv", "application/x-duckdb", "application/x-sqlite3"],
            "identifier": item_url,
            "source": item_url,
            "language": list(language),
            "rights": legal_basis,
        }
    )

    normalized: dict[str, Any] = {
        "schema_version": str(raw.get("schema_version") or "openindica-volume-v1"),
        "corpus": str(raw.get("corpus") or "census-of-india"),
        "doc_id": doc_id,
        "bibliographic": bib_out,
        "source": src_out,
        "rights": rights_out,
        "dublin_core": dc_out,
    }
    if raw.get("scandata_summary"):
        normalized["scandata_summary"] = raw["scandata_summary"]
    return normalized


def write_volume_metadata(out_dir: Path, volume_meta: dict[str, Any]) -> Path:
    """Layer 1: Write Dublin Core + Internet Archive + Rights custodial metadata to ``volume_metadata.json``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    normalized = normalize_volume_meta(volume_meta)
    path = out_dir / "volume_metadata.json"
    path.write_text(json.dumps(normalized, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _summarize_page_tables(ext: dict[str, Any]) -> list[dict[str, Any]]:
    cols = ext.get("columns") or []
    rows = ext.get("rows") or []
    title = str(ext.get("table_title") or "").strip()
    if not cols and not rows and not title:
        return []
    pclass = str(ext.get("page_class") or "")
    if pclass in ("blank_or_library_slip", "prose_only", "front_matter_toc_or_map") and not cols and not rows:
        return []
    return [
        {
            "table_title": title,
            "is_facing_spread_half": ext.get("is_facing_spread_half", "none"),
            "n_columns": len(cols),
            "n_rows": len(rows),
            "printed_col_nums": [str(c.get("printed_col_num", "")) for c in cols],
            "headers": [" > ".join(c.get("header_path") or []) for c in cols],
            "footnotes": list(ext.get("footnotes") or []),
        }
    ]


def write_pages_jsonl(
    out_dir: Path,
    page_records: list[dict[str, Any]],
    ia_id: str,
) -> Path:
    """Layers 2-4: Write canonical page-level ``pages.jsonl`` across ALL page classes."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(page_records, key=lambda r: int(r.get("scan_page", 0)))
    lines: list[str] = []

    for rec in ordered:
        scan_page = int(rec.get("scan_page", 0))
        ext_raw = rec.get("extraction")
        # Support both legacy records (extraction == table dict) and layered records
        if isinstance(ext_raw, dict) and (
            "page_class" in ext_raw or "columns" in ext_raw or "rows" in ext_raw
        ):
            table_payload = ext_raw
            model_meta = rec.get("extraction_provenance") or rec.get("model_provenance") or {}
        else:
            table_payload = rec.get("table") or rec
            model_meta = ext_raw if isinstance(ext_raw, dict) else {}

        source_page_url = str(
            rec.get("source_page_url")
            or (rec.get("image_provenance") or {}).get("source_page_url")
            or f"https://archive.org/details/{ia_id}/page/n{scan_page}"
        )
        printed_page = str(
            table_payload.get("printed_page_number")
            or rec.get("printed_page")
            or (rec.get("image_provenance") or {}).get("printed_page")
            or ""
        )
        page_class = str(table_payload.get("page_class") or rec.get("page_class") or "unknown")
        prose_text = str(table_payload.get("prose_text") or rec.get("prose_text") or "")

        img_prov_in = dict(rec.get("image_provenance") or {})
        image_provenance = {
            "scan_page": scan_page,
            "printed_page": printed_page,
            "source_page_url": source_page_url,
            "render_method": img_prov_in.get("render_method") or "ia_page_jpeg",
            "dims_px": img_prov_in.get("dims_px") or rec.get("dims_px") or [],
            "image_sha256": img_prov_in.get("image_sha256") or rec.get("image_sha256") or "",
            "crop": img_prov_in.get("crop") or rec.get("crop"),
            "crops": img_prov_in.get("crops") or rec.get("crops") or [],
        }

        tiers_used = list(rec.get("tiers_used") or model_meta.get("tiers_used") or [])
        extraction_layer = {
            "pipeline_version": model_meta.get("pipeline_version") or rec.get("pipeline_version") or "0.1.0",
            "git_commit": model_meta.get("git_commit") or rec.get("git_commit"),
            "model": model_meta.get("model") or (tiers_used[-1] if tiers_used else None),
            "endpoint": model_meta.get("endpoint"),
            "prompt_id": model_meta.get("prompt_id"),
            "prompt_sha256": model_meta.get("prompt_sha256"),
            "schema_sha256": model_meta.get("schema_sha256"),
            "params": model_meta.get("params") or {},
            "usage": model_meta.get("usage") or {},
            "tiers_used": tiers_used,
            "cost_usd": rec.get("cost_usd", model_meta.get("cost_usd", 0.0)),
            "extracted_at": model_meta.get("extracted_at") or rec.get("extracted_at"),
            "raw_output_sha256": model_meta.get("raw_output_sha256") or rec.get("raw_output_sha256"),
        }

        recon = dict(rec.get("reconciliation") or {})
        qa_in = dict(rec.get("qa") or {})
        passed = int(recon.get("checks_passed", qa_in.get("checks_passed", 0)) or 0)
        failed = int(recon.get("checks_failed", qa_in.get("checks_failed", 0)) or 0)
        if passed + failed == 0:
            qa_status = recon.get("status") or qa_in.get("status") or "unchecked"
            pass_rate: float | None = None
        else:
            qa_status = recon.get("status") or qa_in.get("status") or ("fail" if failed > 0 else "pass")
            pass_rate = recon.get("pass_rate")
            if pass_rate is None:
                pass_rate = round(passed / (passed + failed), 4)

        escalated = any(t != "tier1_ember" for t in tiers_used) or bool(qa_in.get("escalated_from_tier1"))
        ver_tier = qa_in.get("verification_tier")
        if not ver_tier:
            if qa_status == "unchecked":
                ver_tier = "unchecked"
            elif escalated:
                ver_tier = "tier2_validated" if failed == 0 else "tier2_flagged"
            else:
                ver_tier = "tier1_validated" if failed == 0 else "tier1_flagged"

        qa_layer = {
            "verification_tier": ver_tier,
            "status": qa_status,
            "checks_passed": passed,
            "checks_failed": failed,
            "pass_rate": pass_rate,
            "width_mismatches": recon.get("width_mismatches", qa_in.get("width_mismatches", [])),
            "illegible_count": recon.get("illegible_count", qa_in.get("illegible_count", 0)),
            "illegible_cells": recon.get("illegible_cells", qa_in.get("illegible_cells", [])),
            "escalated_from_tier1": escalated,
            "escalation_reason": qa_in.get("escalation_reason"),
            "post_processing": qa_in.get("post_processing") or rec.get("post_processing") or [],
            "confirmed_errata_count": len(rec.get("confirmed_errata") or []),
            "clean_output_sha256": qa_in.get("clean_output_sha256")
            or sha256_text(json.dumps(table_payload, sort_keys=True, ensure_ascii=False)),
            "failures": recon.get("failures", []),
        }

        tables_summary = rec.get("tables")
        if tables_summary is None:
            tables_summary = _summarize_page_tables(table_payload)

        canonical = {
            "schema_version": "openindica-census-page-v1",
            "ia_id": ia_id,
            "doc_id": ia_id,
            "scan_page": scan_page,
            "printed_page": printed_page,
            "page_class": page_class,
            "is_facing_spread_half": table_payload.get("is_facing_spread_half", "none"),
            "table_title": str(table_payload.get("table_title") or ""),
            "source_page_url": source_page_url,
            "image_provenance": image_provenance,
            "extraction": extraction_layer,
            "qa": qa_layer,
            "prose_text": prose_text,
            "footnotes": list(table_payload.get("footnotes") or []),
            "tables": tables_summary,
        }
        if rec.get("paddle_ocr") is not None:
            canonical["paddle_ocr"] = rec["paddle_ocr"]

        lines.append(json.dumps(canonical, ensure_ascii=False))

    out_path = out_dir / "pages.jsonl"
    out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out_path


def write_paddle_ocr_jsonl(
    out_dir: Path,
    page_records: list[dict[str, Any]],
    ia_id: str,
    paddle_dir: Path | None = None,
) -> Path | None:
    """Emit independent per-page ``paddle_ocr.jsonl`` witness from Stage 1 Paddle sidecars."""
    ordered = sorted(page_records, key=lambda r: int(r.get("scan_page", 0)))
    lines: list[str] = []

    for rec in ordered:
        scan_page = int(rec.get("scan_page", 0))
        sidecar: Path | None = None
        if paddle_dir is not None:
            cand = paddle_dir / f"n{scan_page:04d}.paddle.json"
            if cand.is_file():
                sidecar = cand
        if sidecar is None and rec.get("paddle_sidecar_path"):
            cand2 = Path(str(rec["paddle_sidecar_path"]))
            if cand2.is_file():
                sidecar = cand2
        if sidecar is None:
            continue

        try:
            pdata = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(pdata, dict):
            continue

        ext = rec.get("extraction") if isinstance(rec.get("extraction"), dict) else {}
        printed_page = str(
            ext.get("printed_page_number")
            or rec.get("printed_page")
            or (rec.get("image_provenance") or {}).get("printed_page")
            or ""
        )
        source_url = str(
            rec.get("source_page_url")
            or (rec.get("image_provenance") or {}).get("source_page_url")
            or f"https://archive.org/details/{ia_id}/page/n{scan_page}"
        )
        img_sha = str(
            (rec.get("image_provenance") or {}).get("image_sha256")
            or rec.get("image_sha256")
            or ""
        )
        blocks = list(pdata.get("blocks") or [])
        table_blocks = list(
            pdata.get("table_blocks")
            or [b for b in blocks if isinstance(b, dict) and b.get("block_label") == "table"]
        )
        entry = {
            "schema_version": "openindica-census-paddle-v1",
            "ia_id": ia_id,
            "scan_page": scan_page,
            "printed_page": printed_page,
            "source_page_url": source_url,
            "image_sha256": img_sha,
            "model": str(pdata.get("model") or "PaddleOCR-VL-1.8"),
            "image_size": pdata.get("image_size"),
            "latency_s": float(pdata.get("latency_s") or 0.0),
            "table_blocks_count": len(table_blocks),
            "markdown_text": str(pdata.get("markdown_text") or ""),
            "blocks": blocks,
        }
        lines.append(json.dumps(entry, ensure_ascii=False))

    if not lines:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "paddle_ocr.jsonl"
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def _enrich_frictionless_resource(out_dir: Path, res: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(res)
    rel_path = enriched.get("path")
    if rel_path:
        fpath = out_dir / str(rel_path)
        if fpath.is_file():
            enriched.setdefault("bytes", fpath.stat().st_size)
            enriched.setdefault("hash", f"sha256:{sha256_file(fpath)}")
    if enriched.get("profile") == "tabular-data-resource" or (
        enriched.get("format") in ("csv", "parquet")
        and ("tidy" in str(enriched.get("name", "")) or "tidy" in str(rel_path or ""))
    ):
        enriched.setdefault("schema", {"fields": TIDY_SCHEMA_FIELDS})
    return enriched


def write_frictionless_datapackage(
    out_dir: Path,
    ia_id: str,
    volume_meta: dict[str, Any],
    table_resources: list[dict[str, Any]],
    extra_resources: list[dict[str, Any]] | None = None,
    qa_report: dict[str, Any] | None = None,
) -> Path:
    """Write ONE unified volume-level Frictionless Tabular Data Package (``datapackage.json``)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = normalize_volume_meta(volume_meta, ia_id=ia_id)
    bib = meta["bibliographic"]
    src = meta["source"]
    rights = meta["rights"]

    resources = [_enrich_frictionless_resource(out_dir, r) for r in table_resources]
    for r in extra_resources or []:
        resources.append(_enrich_frictionless_resource(out_dir, r))

    package_name = f"openindica-census-{ia_id.lower().replace('.', '-')}"
    datapackage: dict[str, Any] = {
        "$schema": "https://specs.frictionlessdata.io/schemas/tabular-data-package.json",
        "profile": "tabular-data-package",
        "name": package_name,
        "title": bib["title"],
        "description": meta["dublin_core"]["description"],
        "version": "0.1.0",
        "created": _utc_now_iso(),
        "homepage": src["item_url"],
        "keywords": bib["subjects"],
        "licenses": [
            {
                "name": "CC0-1.0",
                "title": "CC0 1.0 Universal (Public Domain Dedication)",
                "path": "https://creativecommons.org/publicdomain/zero/1.0/",
            }
        ],
        "sources": [
            {
                "title": f"{bib['title']} ({src['holding_institution']})",
                "path": src["item_url"],
            }
        ],
        "contributors": [
            {"title": "Project OpenIndica", "role": "publisher"},
            {"title": src["holding_institution"], "role": "contributor"},
        ],
        "rights": rights,
        "bibliographic": bib,
        "resources": resources,
        "x-tidy-schema": {"fields": TIDY_SCHEMA_FIELDS},
    }
    if qa_report is not None:
        datapackage["reconciliation"] = qa_report

    dp_path = out_dir / "datapackage.json"
    dp_path.write_text(json.dumps(datapackage, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return dp_path


def write_citation_cff(
    out_dir: Path,
    volume_meta: dict[str, Any],
    pipeline_version: str = "0.1.0",
    git_commit: str | None = None,
) -> Path:
    """Write a valid CFF 1.2.0 ``CITATION.cff`` file for scholarly attribution."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = normalize_volume_meta(volume_meta)
    bib = meta["bibliographic"]
    src = meta["source"]
    doc_id = meta["doc_id"]
    pub_year = bib.get("publication_year")
    bib_title = str(bib["title"])
    cff_title = f"OpenIndica-Census Digitized Edition: {bib_title}"
    cff_abstract = (
        f"{meta['dublin_core']['description']} "
        "Every cell is mathematically audited and linked to original archival scan URLs."
    )

    lines = [
        "cff-version: 1.2.0",
        f"message: {_yaml_scalar('If you use this digitized archival dataset, please cite it using the metadata below.')}",
        "type: dataset",
        f"title: {_yaml_scalar(cff_title)}",
        f"abstract: {_yaml_scalar(cff_abstract)}",
        "authors:",
        f"  - name: {_yaml_scalar('Project OpenIndica')}",
        '    website: "https://github.com/bebhuvan/openindica-census"',
        f"version: {_yaml_scalar(pipeline_version)}",
        f"date-released: {_yaml_scalar(_today_iso())}",
        "license: CC0-1.0",
        f"url: {_yaml_scalar(src['item_url'])}",
        'repository-code: "https://github.com/bebhuvan/openindica-census"',
    ]
    if git_commit:
        lines.append(f"commit: {_yaml_scalar(git_commit)}")

    lines.extend(
        [
            "identifiers:",
            "  - type: url",
            f"    value: {_yaml_scalar(src['item_url'])}",
            f"    description: {_yaml_scalar(f'Internet Archive item {doc_id}')}",
            "keywords:",
            "  - \"census-of-india\"",
            "  - \"historical-demography\"",
            "  - \"archival-tables\"",
            "  - \"digital-humanities\"",
            "  - \"openindica\"",
            "references:",
            "  - type: book",
            f"    title: {_yaml_scalar(bib['title'])}",
            "    authors:",
        ]
    )
    for creator in bib.get("creators") or ["Office of the Census Commissioner, India"]:
        lines.append(f"      - name: {_yaml_scalar(creator)}")
    if pub_year:
        lines.append(f"    year: {int(pub_year)}")
    lines.extend(
        [
            "    publisher:",
            f"      name: {_yaml_scalar(bib['publisher'])}",
            f"    url: {_yaml_scalar(src['item_url'])}",
        ]
    )

    cff_path = out_dir / "CITATION.cff"
    cff_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cff_path


def _bibtex_escape(text: Any) -> str:
    s = " ".join(str(text or "").split())
    return s.replace("\\", "\\textbackslash{}").replace("{", "\\{").replace("}", "\\}").replace("&", "\\&").replace("%", "\\%")


def write_citation_bib(
    out_dir: Path,
    volume_meta: dict[str, Any],
    pipeline_version: str = "0.1.0",
    git_commit: str | None = None,
) -> Path:
    """Write a BibTeX citation file (``citation.bib``) for LaTeX/academic workflows."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = normalize_volume_meta(volume_meta)
    bib = meta["bibliographic"]
    src = meta["source"]
    doc_id = meta["doc_id"]
    pub_year = bib.get("publication_year")
    year_now = _today_iso()[:4]
    safe_key = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in doc_id)
    creators = " and ".join(_bibtex_escape(c) for c in (bib.get("creators") or ["Office of the Census Commissioner, India"]))
    note_commit = f", git commit {git_commit[:12]}" if git_commit else ""

    ds_title = _bibtex_escape(f"OpenIndica-Census Digitized Edition: {bib['title']}")
    entries = [
        f"@dataset{{openindica_census_{safe_key},",
        "  author       = {{Project OpenIndica}},",
        f"  title        = {{{ds_title}}},",
        f"  year         = {{{year_now}}},",
        "  publisher    = {{Project OpenIndica}},",
        f"  version      = {{{_bibtex_escape(pipeline_version)}}},",
        f"  url          = {{{_bibtex_escape(src['item_url'])}}},",
        f"  note         = {{CC0 1.0 Public Domain Dedication; mathematically reconciled transcription of Internet Archive item {safe_key}{note_commit}.}},",
        "}",
        "",
        f"@book{{{safe_key}_source,",
        f"  author       = {{{creators}}},",
        f"  title        = {{{_bibtex_escape(bib['title'])}}},",
        f"  publisher    = {{{_bibtex_escape(bib['publisher'])}}},",
    ]
    if pub_year:
        entries.append(f"  year         = {{{int(pub_year)}}},")
    entries.extend(
        [
            f"  url          = {{{_bibtex_escape(src['item_url'])}}},",
            f"  note         = {{Original archival scan courtesy of {_bibtex_escape(src['holding_institution'])} via Internet Archive.}},",
            "}",
        ]
    )
    bib_path = out_dir / "citation.bib"
    bib_path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return bib_path


def write_release_readme(
    out_dir: Path,
    volume_meta: dict[str, Any],
    qa_report: dict[str, Any],
    tables_manifest: list[dict[str, Any]],
) -> Path:
    """Write a self-contained ``README.md`` inside the release directory for all audiences."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = normalize_volume_meta(volume_meta)
    bib = meta["bibliographic"]
    src = meta["source"]
    rights = meta["rights"]
    ia_id = str(qa_report.get("ia_id") or meta["doc_id"])
    pr = qa_report.get("overall_math_pass_rate")
    pr_txt = "Unchecked" if pr is None else f"{float(pr) * 100:.2f}%"
    pr_range = qa_report.get("page_range") or []
    range_txt = f"n{pr_range[0]:04d}–n{pr_range[1]:04d}" if len(pr_range) == 2 else "all"

    lines = [
        f"# {bib['title']}",
        "",
        f"- **Internet Archive ID:** [`{ia_id}`]({src['item_url']}) (scans `{range_txt}`, {qa_report.get('pages_processed', 0)} pages)",
        f"- **Holding Institution:** {src['holding_institution']} · **Published:** {bib.get('publication_year') or 'Unspecified'}",
        f"- **Tables Assembled:** {len(tables_manifest)} · **Math Reconciliation:** {qa_report.get('total_math_checks_passed', 0):,} passed / {qa_report.get('total_math_checks_failed', 0):,} failed ({pr_txt})",
        f"- **Confirmed Source Print Errors:** {qa_report.get('confirmed_print_errors', 0)} (logged in `errata_ledger.csv` with zoomed crop proofs)",
        f"- **Rights & License:** {rights['status']} · Transcription & structured datasets released under [{rights['data_license']}]({rights['data_license_url']})",
        "",
        "## Which File Should I Open?",
        "",
        "### For General Readers & Historians",
        "- **`volume_reader.html`** — Complete self-contained reading edition (prose + scrollable multi-level tables + footnotes + 1-click scan links).",
        "- **`volume_full.md`** — Complete single-file UTF-8 Markdown edition (prose + every assembled table inline).",
        "- **`volume_narrative.md`** — Slim prose, front-matter, and table-index companion.",
        "- **`volume_tables.xlsx`** — Styled multi-sheet Excel workbook with color-coded QA legend, Overview, Errata Ledger, and Geography Crosswalk.",
        "- **`csv_diplomatic/*.csv`** — One 1:1 human-readable CSV per table matching the original printed layout.",
        "- **`verification_report.html`** — Visual QA & errata audit dashboard with zoomed scan crops.",
        "",
        "### For Quantitative Scholars (Stata, R, Python, SQL)",
        "- **`volume_tidy.parquet`** & **`csv_tidy/*.tidy.csv`** — Long-format cell table with ditto expansion, parsed numeric values (`Rs.a.p.` converted to decimal rupees), 6-way `verification_status`, and 1-click scan URLs.",
        "- **`volume_tidy.dta`** — Stata 15 dataset with variable/value labels and extended missing codes (`.a` = nil/structural, `.b` = illegible, `.c` = straddled/spanned placeholder, `.d` = unavailable `N.A.`, `.e` = not applicable).",
        "- **`volume.duckdb`** & **`volume.sqlite`** — Ready-to-query databases (`census_cells`, `tables_manifest`, `errata_ledger`, `geography_entities`, `pages`, plus SQLite FTS5 `pages_fts`).",
        "- **`errata_ledger.csv`** — Corroborated 19th/20th-century printer's errors (preserved verbatim in diplomatic outputs; never silently altered).",
        "- **`geography_entities.csv`** — Deduplicated administrative geography crosswalk (`entity_id`, division, collectorate/district, taluka/town).",
        "",
        "### For Archivists, Librarians & Reproducibility",
        "- **`volume_metadata.json`** (Dublin Core + IA custodial metadata) · **`pages.jsonl`** (per-page SHA-256 image/prompt/schema/output audit trail)",
        "- **`paddle_ocr/`** — Segregated independent `PaddleOCR-VL-1.8` secondary corpus (`pages.jsonl`, `full_document.md`, `tables_html/`, `tables_csv/`, `paddle_tables.parquet`, and cell-level `witness_comparison.parquet`/`.csv`; also loaded into `paddle_ocr`, `paddle_tables`, and `paddle_witness_comparison` in DuckDB/SQLite).",
        "- **`datapackage.json`** (Frictionless) · **`croissant.json`** (MLCommons Croissant 1.0) · **`ddi_codebook.xml`** (DDI-Codebook 2.5)",
        "- **`CITATION.cff`** & **`citation.bib`** · **`QA_REPORT.json`** · **`MANIFEST.sha256`** (verify with `sha256sum -c MANIFEST.sha256`)",
        "",
        "## Quickstart Snippets",
        "",
        "```python",
        "# Python + DuckDB",
        "import duckdb",
        "con = duckdb.connect('volume.duckdb', read_only=True)",
        "con.sql('SELECT verification_status, COUNT(*) FROM census_cells GROUP BY 1').show()",
        "```",
        "",
        "```r",
        "# R (arrow or haven)",
        "library(arrow); cells <- read_parquet('volume_tidy.parquet')",
        "# or: library(haven); cells <- read_dta('volume_tidy.dta')",
        "```",
        "",
        "```stata",
        "* Stata 15+ (preserves .a nil, .b illegible, .c straddled, .d N.A., .e not applicable)",
        "use volume_tidy.dta, clear",
        "tab verification_status",
        "```",
        "",
        "## Cell `verification_status` Legend",
        "- `verified_exact` — Satisfies deterministic horizontal/vertical arithmetic identities.",
        "- `extraction_error_healed` — Initial OCR slip healed via zoomed crop/tiling.",
        "- `confirmed_source_print_error` — Original printer's error corroborated by independent zoomed witnesses (`errata_ledger.csv`).",
        "- `flagged_discrepancy` — Unresolved arithmetic discrepancy (`verification_report.html`).",
        "- `illegible` — Physically obscured by ink blot, tear, or binding gutter (`[illegible]`).",
        "- `unchecked` — Cell belongs to a non-additive or non-summable column/table.",
        "",
    ]
    readme_path = out_dir / "README.md"
    readme_path.write_text("\n".join(lines), encoding="utf-8")
    return readme_path


def _default_croissant_record_sets(out_dir: Path) -> list[dict[str, Any]]:
    record_sets: list[dict[str, Any]] = []
    if (out_dir / "volume_tidy.parquet").exists():
        fields = []
        for fld in TIDY_SCHEMA_FIELDS:
            dt = "sc:Text"
            if fld["type"] == "integer":
                dt = "sc:Integer"
            elif fld["type"] == "number":
                dt = "sc:Float"
            elif fld["type"] == "boolean":
                dt = "sc:Boolean"
            fields.append(
                {
                    "@type": "cr:Field",
                    "@id": f"census_cells/{fld['name']}",
                    "name": fld["name"],
                    "description": fld["description"],
                    "dataType": dt,
                    "source": {
                        "fileObject": {"@id": "volume_tidy.parquet"},
                        "extract": {"column": fld["name"]},
                    },
                }
            )
        record_sets.append(
            {
                "@type": "cr:RecordSet",
                "@id": "census_cells",
                "name": "census_cells",
                "description": "Long-format reconciled census table cells with provenance links.",
                "field": fields,
            }
        )

    if (out_dir / "pages.jsonl").exists():
        page_cols = [
            ("scan_page", "sc:Integer", "1-based Internet Archive scan page number."),
            ("printed_page", "sc:Text", "Original printed page folio string."),
            ("page_class", "sc:Text", "Page layout classification."),
            ("table_title", "sc:Text", "Title or section header on page."),
            ("prose_text", "sc:Text", "Extracted prose, section dividers, or marginalia."),
            ("source_page_url", "sc:URL", "Direct Internet Archive page scan URL."),
        ]
        record_sets.append(
            {
                "@type": "cr:RecordSet",
                "@id": "pages",
                "name": "pages",
                "description": "Canonical per-page provenance, prose, and QA audit trail.",
                "field": [
                    {
                        "@type": "cr:Field",
                        "@id": f"pages/{cname}",
                        "name": cname,
                        "description": cdesc,
                        "dataType": cdt,
                        "source": {
                            "fileObject": {"@id": "pages.jsonl"},
                            "extract": {"column": cname},
                        },
                    }
                    for cname, cdt, cdesc in page_cols
                ],
            }
        )
    return record_sets


def write_croissant_jsonld(
    out_dir: Path,
    volume_meta: dict[str, Any],
    file_objects: list[dict[str, Any]] | None = None,
    record_sets: list[dict[str, Any]] | None = None,
) -> Path:
    """Write a valid MLCommons Croissant 1.0 ``croissant.json`` metadata manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = normalize_volume_meta(volume_meta)
    bib = meta["bibliographic"]
    src = meta["source"]
    doc_id = meta["doc_id"]

    distribution: list[dict[str, Any]] = []
    for fo in file_objects or []:
        entry = dict(fo)
        entry.setdefault("@type", "cr:FileObject")
        rel = entry.get("contentUrl") or entry.get("name") or ""
        entry.setdefault("@id", rel)
        entry.setdefault("name", rel)
        if rel and (out_dir / str(rel)).is_file():
            fpath = out_dir / str(rel)
            entry.setdefault("sha256", sha256_file(fpath))
            entry.setdefault("contentSize", f"{fpath.stat().st_size} B")
        distribution.append(entry)

    # Auto-populate standard release files if caller passed None
    if file_objects is None:
        media_map = {
            ".parquet": "application/vnd.apache.parquet",
            ".csv": "text/csv",
            ".jsonl": "application/jsonl",
            ".json": "application/json",
            ".duckdb": "application/octet-stream",
            ".sqlite": "application/vnd.sqlite3",
            ".dta": "application/x-stata-dta",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".md": "text/markdown",
            ".html": "text/html",
            ".xml": "application/xml",
            ".cff": "text/yaml",
        }
        for p in sorted(out_dir.iterdir()):
            if not p.is_file() or p.name in ("croissant.json", "MANIFEST.sha256"):
                continue
            distribution.append(
                {
                    "@type": "cr:FileObject",
                    "@id": p.name,
                    "name": p.name,
                    "contentUrl": p.name,
                    "encodingFormat": media_map.get(p.suffix.lower(), "application/octet-stream"),
                    "sha256": sha256_file(p),
                    "contentSize": f"{p.stat().st_size} B",
                }
            )

    resolved_record_sets = record_sets if record_sets is not None else _default_croissant_record_sets(out_dir)

    croissant: dict[str, Any] = {
        "@context": {
            "@language": "en",
            "@vocab": "https://schema.org/",
            "citeAs": "cr:citeAs",
            "column": "cr:column",
            "conformsTo": "dct:conformsTo",
            "cr": "http://mlcommons.org/croissant/",
            "data": {"@id": "cr:data", "@type": "@json"},
            "dataType": {"@id": "cr:dataType", "@type": "@vocab"},
            "dct": "http://purl.org/dc/terms/",
            "examples": {"@id": "cr:examples", "@type": "@json"},
            "extract": "cr:extract",
            "field": "cr:field",
            "fileObject": "cr:fileObject",
            "fileSet": "cr:fileSet",
            "format": "cr:format",
            "includes": "cr:includes",
            "isLiveDataset": "cr:isLiveDataset",
            "jsonPath": "cr:jsonPath",
            "key": "cr:key",
            "md5": "cr:md5",
            "parentField": "cr:parentField",
            "path": "cr:path",
            "recordSet": "cr:recordSet",
            "references": "cr:references",
            "regex": "cr:regex",
            "repeated": "cr:repeated",
            "replace": "cr:replace",
            "sc": "https://schema.org/",
            "separator": "cr:separator",
            "source": "cr:source",
            "subField": "cr:subField",
            "transform": "cr:transform",
        },
        "@type": "sc:Dataset",
        "conformsTo": "http://mlcommons.org/croissant/1.0",
        "name": f"openindica-census-{doc_id}",
        "description": meta["dublin_core"]["description"],
        "url": src["item_url"],
        "license": "https://creativecommons.org/publicdomain/zero/1.0/",
        "version": "0.1.0",
        "datePublished": _today_iso(),
        "citeAs": (
            f"Project OpenIndica ({_today_iso()[:4]}). Digitized Edition of '{bib['title']}' "
            f"(IA: {doc_id}). CC0 1.0."
        ),
        "creator": {"@type": "sc:Organization", "name": "Project OpenIndica"},
        "publisher": {"@type": "sc:Organization", "name": "Project OpenIndica"},
        "keywords": bib["subjects"],
        "isLiveDataset": False,
        "distribution": distribution,
        "recordSet": resolved_record_sets,
    }

    croissant_path = out_dir / "croissant.json"
    croissant_path.write_text(
        json.dumps(croissant, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return croissant_path


def _ddi_el(parent: ET.Element, tag: str, text: str | None = None, **attrib: str) -> ET.Element:
    el = ET.SubElement(parent, f"{{{DDI_NS}}}{tag}", attrib)
    if text is not None:
        el.text = text
    return el


def write_ddi_codebook_xml(
    out_dir: Path,
    volume_meta: dict[str, Any],
    tables_manifest: list[dict[str, Any]],
    tidy_schema_info: dict[str, Any] | list[dict[str, Any]] | None = None,
) -> Path:
    """Write a valid DDI-Codebook 2.5 XML file (``ddi_codebook.xml``)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = normalize_volume_meta(volume_meta)
    bib = meta["bibliographic"]
    src = meta["source"]
    rights = meta["rights"]
    doc_id = meta["doc_id"]

    ET.register_namespace("", DDI_NS)
    ET.register_namespace("xsi", XSI_NS)

    root = ET.Element(
        f"{{{DDI_NS}}}codeBook",
        {
            f"{{{XSI_NS}}}schemaLocation": f"{DDI_NS} https://ddialliance.org/Specification/DDI-Codebook/2.5/XMLSchema/codebook.xsd",
            "version": "2.5",
            "ID": f"openindica-census-{doc_id}",
        },
    )

    # 1. docDscr
    doc_dscr = _ddi_el(root, "docDscr")
    doc_cit = _ddi_el(doc_dscr, "citation")
    doc_titl = _ddi_el(doc_cit, "titlStmt")
    _ddi_el(doc_titl, "titl", f"DDI Codebook: {bib['title']}")
    _ddi_el(doc_titl, "IDNo", f"openindica-census-{doc_id}", agency="Project OpenIndica")
    doc_rsp = _ddi_el(doc_cit, "rspStmt")
    _ddi_el(doc_rsp, "AuthEnty", "Project OpenIndica")
    doc_prod = _ddi_el(doc_cit, "prodStmt")
    _ddi_el(doc_prod, "producer", "OpenIndica-Census Pipeline")
    _ddi_el(doc_prod, "prodDate", _today_iso(), date=_today_iso())
    _ddi_el(doc_cit, "verStmt")
    ver_el = doc_cit.find(f"{{{DDI_NS}}}verStmt")
    if ver_el is not None:
        _ddi_el(ver_el, "version", "0.1.0", date=_today_iso())

    # 2. stdyDscr
    stdy_dscr = _ddi_el(root, "stdyDscr")
    stdy_cit = _ddi_el(stdy_dscr, "citation")
    stdy_titl = _ddi_el(stdy_cit, "titlStmt")
    _ddi_el(stdy_titl, "titl", bib["title"])
    _ddi_el(stdy_titl, "IDNo", doc_id, agency="Internet Archive")
    stdy_rsp = _ddi_el(stdy_cit, "rspStmt")
    for cr in bib.get("creators") or ["Office of the Census Commissioner, India"]:
        _ddi_el(stdy_rsp, "AuthEnty", str(cr))
    stdy_prod = _ddi_el(stdy_cit, "prodStmt")
    _ddi_el(stdy_prod, "producer", bib["publisher"])
    if bib.get("publication_year"):
        _ddi_el(stdy_prod, "prodDate", str(bib["publication_year"]), date=str(bib["publication_year"]))
    _ddi_el(stdy_prod, "copyright", rights["legal_basis"])
    stdy_dist = _ddi_el(stdy_cit, "distStmt")
    _ddi_el(stdy_dist, "distrbtr", "Project OpenIndica / Internet Archive", URI=src["item_url"])

    stdy_info = _ddi_el(stdy_dscr, "stdyInfo")
    subj_el = _ddi_el(stdy_info, "subject")
    for kw in bib.get("subjects") or []:
        _ddi_el(subj_el, "keyword", str(kw))
    _ddi_el(stdy_info, "abstract", meta["dublin_core"]["description"])
    sum_dscr = _ddi_el(stdy_info, "sumDscr")
    if bib.get("publication_year"):
        _ddi_el(sum_dscr, "timePrd", str(bib["publication_year"]), event="single", date=str(bib["publication_year"]))
    _ddi_el(sum_dscr, "nation", "India")
    _ddi_el(sum_dscr, "geogCover", bib["title"])
    _ddi_el(sum_dscr, "universe", "Historical Census of India enumerated populations, institutions, and administrative divisions.")

    method_el = _ddi_el(stdy_dscr, "method")
    data_coll = _ddi_el(method_el, "dataColl")
    _ddi_el(
        data_coll,
        "collMode",
        "Tiered VLM diplomatic transcription of archival scans with deterministic mathematical reconciliation and two-model source-print-error cross-verification.",
    )
    _ddi_el(
        data_coll,
        "sources",
    )
    sources_el = data_coll.find(f"{{{DDI_NS}}}sources")
    if sources_el is not None:
        _ddi_el(sources_el, "dataSrc", f"{src['repository']}: {doc_id} ({src['item_url']})")
    anly_el = _ddi_el(method_el, "anlyInfo")
    _ddi_el(
        anly_el,
        "EstSmpErr",
        "Original 19th/20th-century typographical and arithmetic errors are preserved verbatim in diplomatic outputs and logged separately in errata_ledger.csv.",
    )

    data_accs = _ddi_el(stdy_dscr, "dataAccs")
    set_avail = _ddi_el(data_accs, "setAvail")
    _ddi_el(set_avail, "accsPlac", src["item_url"])
    use_stmt = _ddi_el(data_accs, "useStmt")
    _ddi_el(use_stmt, "conditions", rights["attribution_note"])

    # 3. fileDscr
    total_tidy_rows = sum(int(t.get("tidy_row_count", 0) or 0) for t in tables_manifest)
    fields: list[dict[str, Any]]
    if isinstance(tidy_schema_info, dict) and isinstance(tidy_schema_info.get("fields"), list):
        fields = list(tidy_schema_info["fields"])
    elif isinstance(tidy_schema_info, list):
        fields = list(tidy_schema_info)
    else:
        fields = list(TIDY_SCHEMA_FIELDS)

    file_specs = [
        ("volume_tidy.parquet", "Apache Parquet (Zstd)", total_tidy_rows, len(fields), "Combined long-format reconciled census cell table."),
        ("volume.duckdb", "DuckDB Database", total_tidy_rows, len(fields), "Relational analytics database containing census_cells, tables_manifest, errata_ledger, geography_entities, and pages."),
        ("volume.sqlite", "SQLite 3 + FTS5", total_tidy_rows, len(fields), "Queryable archive with relational tables and SQLite FTS5 pages_fts full-text index."),
        ("volume_tidy.dta", "Stata 15 (.dta)", total_tidy_rows, len(fields), "Stata dataset with variable/value labels and extended missing codes (.a nil, .b illegible, .c straddled, .d unavailable N.A., .e not applicable)."),
    ]
    for idx, (fname, ftype, n_cases, n_vars, fcont) in enumerate(file_specs, start=1):
        fd = _ddi_el(root, "fileDscr", ID=f"F{idx}")
        ftxt = _ddi_el(fd, "fileTxt")
        _ddi_el(ftxt, "fileName", fname)
        _ddi_el(ftxt, "fileCont", fcont)
        dim = _ddi_el(ftxt, "dimensns")
        _ddi_el(dim, "caseQnty", str(n_cases))
        _ddi_el(dim, "varQnty", str(n_vars))
        _ddi_el(ftxt, "fileType", ftype)
    _ddi_el(
        root,
        "otherMat",
        type="tables_manifest",
        level="volume",
    )
    other_el = root.findall(f"{{{DDI_NS}}}otherMat")[-1]
    _ddi_el(
        other_el,
        "labl",
        f"{len(tables_manifest)} assembled statistical tables across volume {doc_id}",
    )

    # 4. dataDscr
    data_dscr = _ddi_el(root, "dataDscr")
    for idx, fld in enumerate(fields, start=1):
        fname = str(fld.get("name", f"var_{idx}"))
        ftype = str(fld.get("type", "string"))
        is_num = ftype in ("integer", "number")
        var_el = _ddi_el(
            data_dscr,
            "var",
            ID=f"V{idx}",
            name=fname,
            intrvl="contin" if ftype == "number" else "discrete",
            files="F1",
        )
        _ddi_el(var_el, "location", StartPos=str(idx))
        _ddi_el(var_el, "labl", str(fld.get("title") or fname))
        _ddi_el(var_el, "txt", str(fld.get("description") or ""))
        if fld.get("x-universe"):
            _ddi_el(var_el, "universe", str(fld["x-universe"]))

        enum_vals = ((fld.get("constraints") or {}).get("enum")) or []
        for ev in enum_vals:
            cat = _ddi_el(var_el, "catgry")
            _ddi_el(cat, "catValu", str(ev))
            _ddi_el(cat, "labl", str(ev))
        if fname == "value_numeric":
            for mcode, mlabel in (
                (".a", "nil / dotted leader / structural"),
                (".b", "illegible"),
                (".c", "straddled / spanned placeholder"),
                (".d", "unavailable (N.A.)"),
                (".e", "not applicable"),
            ):
                cat = _ddi_el(var_el, "catgry", missing="Y")
                _ddi_el(cat, "catValu", mcode)
                _ddi_el(cat, "labl", mlabel)

        _ddi_el(var_el, "varFormat", type="numeric" if is_num else "character")

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    ddi_path = out_dir / "ddi_codebook.xml"
    tree.write(ddi_path, encoding="utf-8", xml_declaration=True)
    return ddi_path


def write_manifest_sha256(out_dir: Path) -> Path:
    """Layer 5: Write sorted ``MANIFEST.sha256`` covering ALL exported files in ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = sorted(
        (p for p in out_dir.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256"),
        key=lambda p: p.relative_to(out_dir).as_posix(),
    )
    lines = [f"{sha256_file(p)}  {p.relative_to(out_dir).as_posix()}" for p in targets]
    manifest_path = out_dir / "MANIFEST.sha256"
    manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return manifest_path
