#!/usr/bin/env python3
"""Fetch representative multi-era census scan pages from Internet Archive for layout auditing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "canary_scans"

# Stratified chronological canary volumes (Oxford/Cornell grayscale + WBSL/DLI bi-tonal)
TARGETS = [
    {
        "slug": "1872_bombay_oxford",
        "decade": "1871-72",
        "ia_id": "variouscensusin05unkngoog",
        "sample_offsets": [0.18, 0.42, 0.43, 0.65],
    },
    {
        "slug": "1872_bengal_dli",
        "decade": "1871-72",
        "ia_id": "in.ernet.dli.2015.94529",
        "sample_offsets": [0.30, 0.55, 0.56],
    },
    {
        "slug": "1881_british_india_wbsl",
        "decade": "1881",
        "ia_id": "wbsl.8885",
        "sample_offsets": [0.25, 0.50, 0.51],
    },
    {
        "slug": "1891_general_report_cornell",
        "decade": "1891",
        "ia_id": "cu31924023177268",
        "sample_offsets": [0.20, 0.45, 0.46],
    },
    {
        "slug": "1941_vol1_dli",
        "decade": "1941",
        "ia_id": "in.ernet.dli.2015.85472",
        "sample_offsets": [0.35, 0.55, 0.56],
    },
    {
        "slug": "1951_vol1_pt2b_dli",
        "decade": "1951",
        "ia_id": "in.ernet.dli.2015.98370",
        "sample_offsets": [0.20, 0.40, 0.41],
    },
]


def fetch_meta(client: httpx.Client, ia_id: str) -> dict:
    r = client.get(f"https://archive.org/metadata/{ia_id}", timeout=30.0)
    r.raise_for_status()
    return r.json()


def fetch_page(client: httpx.Client, ia_id: str, page_idx: int, dest: Path) -> bool:
    # IA dynamic BookReader image endpoint (full-quality JPEG scaled to width 2000px)
    url = f"https://archive.org/download/{ia_id}/page/n{page_idx}_w2000.jpg"
    r = client.get(url, follow_redirects=True, timeout=45.0)
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image"):
        return False
    dest.write_bytes(r.content)
    return True


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest = []

    with httpx.Client(headers={"User-Agent": "OpenIndica-Census/0.1 (archival research)"}) as client:
        for t in TARGETS:
            ia_id = t["ia_id"]
            meta = fetch_meta(client, ia_id)
            md = meta.get("metadata", {})
            files = meta.get("files", [])
            img_count = int(md.get("imagecount") or 0)
            if img_count == 0:
                # Fallback: check scandata or pdf page count if available
                img_count = 300
            slug_dir = OUT_DIR / t["slug"]
            slug_dir.mkdir(parents=True, exist_ok=True)

            print(
                f"[{t['slug']}] ia_id={ia_id} | ppi={md.get('ppi')} | pages={img_count} | "
                f"title={str(md.get('title', ''))[:60]}",
                flush=True,
            )

            saved_pages = []
            for frac in t["sample_offsets"]:
                p = max(1, min(img_count - 1, int(img_count * frac)))
                dest = slug_dir / f"n{p:04d}.jpg"
                ok = fetch_page(client, ia_id, p, dest)
                if ok:
                    with Image.open(dest) as im:
                        w, h = im.size
                        mode = im.mode
                    sha = hashlib.sha256(dest.read_bytes()).hexdigest()[:16]
                    saved_pages.append(
                        {
                            "scan_page": p,
                            "path": str(dest.relative_to(ROOT)),
                            "dims_px": [w, h],
                            "mode": mode,
                            "sha256_prefix": sha,
                            "source_url": f"https://archive.org/details/{ia_id}/page/n{p}",
                        }
                    )
                    print(f"   -> saved n{p:04d}.jpg ({w}x{h}, {mode})", flush=True)
                else:
                    print(f"   -> FAILED n{p:04d}", flush=True)

            manifest.append(
                {
                    "slug": t["slug"],
                    "decade": t["decade"],
                    "ia_id": ia_id,
                    "title": md.get("title", ""),
                    "contributor": md.get("contributor", ""),
                    "ppi": md.get("ppi", ""),
                    "imagecount": img_count,
                    "pages": saved_pages,
                }
            )

    (OUT_DIR / "canary_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    print(f"\nSaved canary manifest to {OUT_DIR / 'canary_manifest.json'}")


if __name__ == "__main__":
    main()
