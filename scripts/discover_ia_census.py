#!/usr/bin/env python3
"""Chronological discovery of high-DPI Historical Census of India scans on Internet Archive.

Queries IA Advanced Search for each decennial census from 1871-72 onward,
inspects metadata (PPI, page count, contributor, JP2/PDF availability),
cross-references already-digitized OpenIndica catalogs, and writes structured
chronological catalogs to catalogs/census_master_<year>.json.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
CATALOGS_DIR = ROOT / "catalogs"
OPENINDICA_CATALOGS = Path("/home/bebhuvan/Documents/OpenIndica/catalogs")

DECADES = [
    ("1871-72", 'title:(census) AND title:(1871 OR 1872) AND (india OR bengal OR madras OR bombay OR panjab OR punjab OR oudh OR "north-western" OR "central provinces" OR berar OR mysore OR burma)'),
    ("1881", 'title:(census) AND title:(1881) AND (india OR bengal OR madras OR bombay OR panjab OR punjab OR "north-western" OR "central provinces" OR assam OR burma OR mysore OR hyderabad OR baroda OR rajputana OR berar)'),
    ("1891", 'title:(census) AND title:(1891) AND (india OR bengal OR madras OR bombay OR punjab OR "north-western" OR "central provinces" OR assam OR burma OR mysore OR hyderabad OR baroda OR rajputana OR travancore OR kashmir)'),
    ("1901", 'title:(census) AND title:(1901) AND (india OR bengal OR madras OR bombay OR punjab OR "united provinces" OR "central provinces" OR assam OR burma OR mysore OR hyderabad OR baroda)'),
    ("1911", 'title:(census) AND title:(1911) AND (india OR bengal OR madras OR bombay OR punjab OR "united provinces" OR "central provinces" OR assam OR burma OR mysore OR hyderabad OR baroda)'),
    ("1921", 'title:(census) AND title:(1921) AND (india OR bengal OR madras OR bombay OR punjab OR "united provinces" OR "central provinces" OR assam OR burma OR mysore OR hyderabad OR baroda)'),
    ("1931", 'title:(census) AND title:(1931) AND (india OR bengal OR madras OR bombay OR punjab OR "united provinces" OR "central provinces" OR assam OR burma OR mysore OR hyderabad OR baroda)'),
    ("1941", 'title:(census) AND title:(1941) AND (india OR bengal OR madras OR bombay OR punjab OR "united provinces" OR "central provinces" OR assam OR mysore OR hyderabad OR baroda)'),
    ("1951", 'title:(census) AND title:(1951) AND (india OR madras OR bombay OR bengal OR punjab OR "uttar pradesh" OR "madhya pradesh" OR bihar OR orissa OR assam OR mysore OR hyderabad OR rajasthan)'),
]

FIELDS = [
    "identifier",
    "title",
    "creator",
    "date",
    "year",
    "contributor",
    "collection",
    "imagecount",
    "ppi",
    "downloads",
    "language",
]


def load_existing_openindica_ids() -> dict[str, str]:
    """Return {ia_id: catalog_name} for census volumes already in OpenIndica."""
    existing: dict[str, str] = {}
    for fname in ("gold_census_1911.json", "census-of-india-1901-1931.json"):
        p = OPENINDICA_CATALOGS / fname
        if p.exists():
            for row in json.loads(p.read_text()):
                ia_id = row.get("ia_id")
                if ia_id:
                    existing[ia_id] = fname
    return existing


def score_quality(doc: dict[str, Any]) -> tuple[int, int, int]:
    """Rank higher-DPI official library / IGNCA / Cornell / UC scans first."""
    ppi = 0
    raw_ppi = doc.get("ppi")
    if isinstance(raw_ppi, list) and raw_ppi:
        raw_ppi = raw_ppi[0]
    try:
        ppi = int(str(raw_ppi))
    except (TypeError, ValueError):
        ppi = 0

    contrib = str(doc.get("contributor") or "").lower()
    trusted = 0
    for kw in (
        "cornell",
        "california",
        "harvard",
        "chicago",
        "toronto",
        "michigan",
        "ignca",
        "national library",
        "census",
        "gokhale",
        "pari",
        "british library",
        "robarts",
        "oxford",
    ):
        if kw in contrib:
            trusted = 1
            break

    pages = 0
    try:
        pages = int(doc.get("imagecount") or 0)
    except (TypeError, ValueError):
        pages = 0

    # Prefer trusted + high PPI + substantial volume (>30 pages)
    return (trusted, ppi, 1 if pages >= 30 else 0, pages)


def search_decade(client: httpx.Client, decade: str, query: str, rows: int = 200) -> list[dict[str, Any]]:
    params: list[tuple[str, str]] = [
        ("q", f"({query}) AND mediatype:texts"),
        ("rows", str(rows)),
        ("page", "1"),
        ("output", "json"),
        ("sort[]", "downloads desc"),
    ]
    for f in FIELDS:
        params.append(("fl[]", f))
    resp = client.get("https://archive.org/advancedsearch.php", params=params, timeout=30.0)
    resp.raise_for_status()
    data = resp.json()
    return data.get("response", {}).get("docs", [])


def main() -> None:
    CATALOGS_DIR.mkdir(parents=True, exist_ok=True)
    existing = load_existing_openindica_ids()
    summary: dict[str, Any] = {}

    with httpx.Client(headers={"User-Agent": "OpenIndica-Census/0.1 (archival research)"}) as client:
        for decade, query in DECADES:
            docs = search_decade(client, decade, query, rows=250)
            cleaned: list[dict[str, Any]] = []
            seen: set[str] = set()
            for d in docs:
                ia_id = d.get("identifier")
                if not ia_id or ia_id in seen:
                    continue
                seen.add(ia_id)
                pages = int(d.get("imagecount") or 0)
                # Keep items with unknown imagecount (0) since DLI/PARI/censusindia often omit it in Solr;
                # only drop tiny pamphlets explicitly marked 1..14 pages.
                if 0 < pages < 15:
                    continue
                raw_ppi = d.get("ppi")
                if isinstance(raw_ppi, list) and raw_ppi:
                    raw_ppi = raw_ppi[0]
                try:
                    ppi = int(str(raw_ppi))
                except (TypeError, ValueError):
                    ppi = 0

                cleaned.append(
                    {
                        "decade": decade,
                        "ia_id": ia_id,
                        "title": d.get("title") or "",
                        "date": d.get("date") or d.get("year") or "",
                        "contributor": d.get("contributor") or "",
                        "ppi": ppi,
                        "pages": pages,
                        "downloads": int(d.get("downloads") or 0),
                        "url": f"https://archive.org/details/{ia_id}",
                        "already_in_openindica": existing.get(ia_id),
                    }
                )

            cleaned.sort(key=score_quality, reverse=True)
            out_path = CATALOGS_DIR / f"ia_discovery_{decade}.json"
            out_path.write_text(json.dumps(cleaned, indent=2, ensure_ascii=False))

            high_dpi = [c for c in cleaned if c["ppi"] >= 300]
            already = [c for c in cleaned if c["already_in_openindica"]]
            total_pages = sum(c["pages"] for c in cleaned)
            summary[decade] = {
                "volumes_found": len(cleaned),
                "high_dpi_300plus": len(high_dpi),
                "already_in_openindica": len(already),
                "total_pages_discovered": total_pages,
                "top_3": [
                    {
                        "ia_id": c["ia_id"],
                        "ppi": c["ppi"],
                        "pages": c["pages"],
                        "title": str(c["title"])[:90],
                        "contributor": str(c["contributor"])[:45],
                    }
                    for c in cleaned[:3]
                ],
            }
            print(
                f"[{decade}] found={len(cleaned):3d} | 300+ppi={len(high_dpi):3d} | "
                f"in_openindica={len(already):2d} | pages={total_pages:,}",
                flush=True,
            )

    (CATALOGS_DIR / "discovery_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False)
    )
    print("\nWrote catalogs/discovery_summary.json")


if __name__ == "__main__":
    main()
