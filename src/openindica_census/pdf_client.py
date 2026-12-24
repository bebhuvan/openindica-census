"""JBIG2-aware local PDF source adapter for Census of India Digital Library & archival PDFs.

Uses `poppler-utils` (`pdfinfo`, `pdfimages -list`, `pdftoppm`) to:
1. Extract embedded Census Library bibliographic metadata (`Title`, `Author`, `Keywords`, page count).
2. Detect 1-bit `/JBIG2Decode` stencil masks (notorious for `3 <-> 8` / `6 <-> 8` lossy symbol swaps).
3. Render provenance-hashed canonical (`_w2000`) and high-res (`_w3000`) page scans matching `PageScan`.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from PIL import Image

from openindica_census.ia_client import (
    PageScan,
    apply_and_record_scan_orientation,
    is_valid_image_file,
    orient_sidecar_path,
    sha256_file,
)

YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")
PAGE_SIZE_PTS_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*x\s*([0-9]+(?:\.[0-9]+)?)")
_RASTER_INFO_LOCK = threading.Lock()
_RASTER_INFO_CACHE: dict[tuple[str, int], tuple[float | None, dict[int, tuple[int, bool]]]] = {}


def parse_census_library_keywords(keywords: str) -> dict[str, Any]:
    """Parse semicolon-delimited `Key = Value;` metadata embedded in Census Digital Library PDFs."""
    kv: dict[str, str] = {}
    for part in str(keywords or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        key = " ".join(k.strip().lower().split())
        val = " ".join(v.strip().split())
        if val:
            kv[key] = val

    def _to_year(raw: str | None) -> int | None:
        if not raw:
            return None
        m = YEAR_RE.search(raw)
        return int(m.group(1)) if m else None

    return {
        "description": kv.get("description", ""),
        "publisher": kv.get("publisher", ""),
        "publication_year": _to_year(kv.get("year of publication")),
        "census_year": _to_year(kv.get("census year")),
        "state_or_region": kv.get("india/state", ""),
        "source_library": kv.get("source", ""),
        # Census Digital Library PDFs terminate Keywords with a bare `= 52737;` catalog ID
        "catalog_number": kv.get("", ""),
    }


class LocalPDFClient:
    """Provenance-linked local PDF metadata inspector and page renderer."""

    def __init__(
        self,
        pdf_path: Path,
        doc_id: str | None = None,
        source_url: str | None = None,
    ) -> None:
        self.pdf_path = Path(pdf_path).expanduser().resolve()
        if not self.pdf_path.is_file():
            raise FileNotFoundError(f"Local PDF not found: {self.pdf_path}")
        raw_stem = doc_id or re.sub(r"[^A-Za-z0-9._-]+", "_", self.pdf_path.stem).strip("_")
        self.doc_id = raw_stem or "local_census_pdf"
        self.source_url = source_url or self.pdf_path.as_uri()

    def inspect_pdf(self) -> dict[str, Any]:
        """Inspect page count, bibliographic headers, native PPI, and 1-bit JBIG2 risk."""
        info_map: dict[str, str] = {}
        if shutil.which("pdfinfo"):
            proc = subprocess.run(
                ["pdfinfo", str(self.pdf_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        info_map[k.strip().lower()] = v.strip()

        total_pages = int(info_map.get("pages") or 0)
        jbig2_pages: set[int] = set()
        ppis: list[int] = []

        if shutil.which("pdfimages"):
            img_proc = subprocess.run(
                ["pdfimages", "-list", str(self.pdf_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if img_proc.returncode == 0:
                for line in img_proc.stdout.splitlines()[2:]:
                    toks = line.split()
                    if len(toks) >= 14 and toks[0].isdigit():
                        pg = int(toks[0])
                        enc = toks[8].lower()
                        if "jbig2" in enc:
                            jbig2_pages.add(pg)
                        if toks[12].isdigit():
                            ppis.append(int(toks[12]))

        # Also scan raw PDF stream dictionary tokens for `/JBIG2Decode`
        raw_jbig2 = False
        with self.pdf_path.open("rb") as fh:
            while chunk := fh.read(1024 * 1024):
                if b"JBIG2Decode" in chunk:
                    raw_jbig2 = True
                    break

        jbig2_detected = bool(jbig2_pages) or raw_jbig2
        median_ppi = int(statistics.median(ppis)) if ppis else None
        jbig2_warning = (
            "1-bit JBIG2 stencil compression detected in source PDF; lossy JBIG2 symbol dictionaries "
            "can substitute visually similar digits (e.g. 3 <-> 8, 6 <-> 8) in the PDF image stream. "
            "Treat corroborated arithmetic discrepancies as potential JBIG2 scan-encoding artifacts "
            "unless verified against uncompressed camera/library masters."
            if jbig2_detected
            else ""
        )

        kw_parsed = parse_census_library_keywords(info_map.get("keywords", ""))
        title = info_map.get("title") or self.pdf_path.stem
        pub_year = kw_parsed["publication_year"]
        if pub_year is None:
            m_yr = YEAR_RE.search(f"{title} {self.pdf_path.name}")
            pub_year = int(m_yr.group(1)) if m_yr else None

        return {
            "title": title,
            "author": info_map.get("author", ""),
            "creator": info_map.get("creator", ""),
            "producer": info_map.get("producer", ""),
            "total_pages": total_pages,
            "median_ppi": median_ppi,
            "jbig2_detected": jbig2_detected,
            "jbig2_page_count": len(jbig2_pages),
            "jbig2_warning": jbig2_warning,
            "census_library": kw_parsed,
        }

    def build_volume_custodial_metadata(self, corpus: str = "census-of-india") -> dict[str, Any]:
        """Build Layer 1 `volume_metadata.json` compatible with `normalize_volume_meta`."""
        insp = self.inspect_pdf()
        clib = insp["census_library"]
        title = insp["title"]
        creator = insp["author"] or "Office of the Registrar General & Census Commissioner, India"
        publisher = clib["publisher"] or "Government of India"
        pub_year = insp["census_library"]["publication_year"] or clib["census_year"]
        pdf_sha256 = sha256_file(self.pdf_path)

        subjects = ["Census of India"]
        if clib["census_year"]:
            subjects.append(f"Census {clib['census_year']}")
        if clib["state_or_region"]:
            subjects.append(clib["state_or_region"])

        if pub_year is not None and pub_year <= 1965:
            rights_status = "Public Domain"
            license_url = "https://creativecommons.org/publicdomain/mark/1.0/"
            legal_basis = (
                f"Published {pub_year}; Indian Copyright Act 1957 s. 28 "
                "(60-year government work term expired)."
            )
        else:
            rights_status = "Government of India Open Archival Publication"
            license_url = "https://creativecommons.org/publicdomain/zero/1.0/"
            legal_basis = "Official Census of India public statistical publication; extracted data CC0-1.0."

        return {
            "schema_version": "openindica-volume-v1",
            "corpus": corpus,
            "doc_id": self.doc_id,
            "bibliographic": {
                "title": title,
                "creator": creator,
                "edition": str(clib["census_year"] or ""),
                "publisher": publisher,
                "publication_year": pub_year,
                "date": str(pub_year or ""),
                "language": ["eng"],
                "subjects": subjects,
                "description": clib["description"],
            },
            "dublin_core": {
                "dc:title": title,
                "dc:creator": creator,
                "dc:publisher": publisher,
                "dc:date": str(pub_year or ""),
                "dc:language": ["eng"],
                "dc:subject": subjects,
                "dc:description": clib["description"],
                "dc:identifier": self.source_url,
                "dc:source": clib["source_library"] or self.source_url,
                "dc:rights": rights_status,
            },
            "source": {
                "repository": clib["source_library"] or "Census of India Digital Library / Local PDF",
                "identifier": self.doc_id,
                "item_url": self.source_url,
                "local_pdf_path": str(self.pdf_path),
                "source_file": self.pdf_path.name,
                "source_file_format": "PDF",
                "source_sha256": pdf_sha256,
                "holding_institution": clib["source_library"] or "Office of the Registrar General, India",
                "scanner": insp["creator"] or insp["producer"],
                "ppi": insp["median_ppi"],
                "total_scan_pages": insp["total_pages"],
                "jbig2_detected": insp["jbig2_detected"],
                "jbig2_page_count": insp["jbig2_page_count"],
                "jbig2_warning": insp["jbig2_warning"],
            },
            "rights": {
                "status": rights_status,
                "license_url": license_url,
                "legal_basis": legal_basis,
                "attribution_note": "Source courtesy of Census of India Digital Library; OpenIndica transcription CC0-1.0.",
            },
        }

    def _get_raster_page_profile(self) -> tuple[float | None, dict[int, tuple[int, bool]]]:
        """Return cached `(page_width_pts, {page_num: (max_raster_width_px, is_1bit_or_jbig2)})`."""
        try:
            mtime_ns = self.pdf_path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        ckey = (str(self.pdf_path), mtime_ns)
        with _RASTER_INFO_LOCK:
            cached = _RASTER_INFO_CACHE.get(ckey)
        if cached is not None:
            return cached

        page_w_pts: float | None = None
        if shutil.which("pdfinfo"):
            proc = subprocess.run(
                ["pdfinfo", str(self.pdf_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if line.lower().startswith("page size:"):
                        m = PAGE_SIZE_PTS_RE.search(line)
                        if m:
                            page_w_pts = min(float(m.group(1)), float(m.group(2)))
                        break

        by_page: dict[int, tuple[int, bool]] = {}
        if shutil.which("pdfimages"):
            img_proc = subprocess.run(
                ["pdfimages", "-list", str(self.pdf_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if img_proc.returncode == 0:
                for line in img_proc.stdout.splitlines()[2:]:
                    toks = line.split()
                    if len(toks) >= 10 and toks[0].isdigit() and toks[3].isdigit():
                        pg = int(toks[0])
                        w_px = int(toks[3])
                        h_px = int(toks[4]) if toks[4].isdigit() else w_px
                        # Use minor/page-width dimension if sideways or raw width
                        eff_w = min(w_px, h_px) if (w_px > h_px >= 1000) else w_px
                        enc = toks[8].lower()
                        bpc_1 = toks[9] == "1" or "jbig2" in enc or "ccitt" in enc
                        prev_w, prev_1b = by_page.get(pg, (0, False))
                        by_page[pg] = (max(prev_w, eff_w), prev_1b or bpc_1)

        out = (page_w_pts, by_page)
        with _RASTER_INFO_LOCK:
            _RASTER_INFO_CACHE[ckey] = out
        return out

    def should_skip_highres_render(self, scan_page: int, max_native_width: int = 2100) -> bool:
        """Return True when native PDF raster width is already `<= max_native_width` (`_w2000` saturates it)."""
        page_w_pts, by_page = self._get_raster_page_profile()
        info = by_page.get(scan_page)
        if info is None:
            return False
        native_w, is_1bit = info
        if native_w <= 0 or native_w > max_native_width:
            return False
        return bool(
            is_1bit
            or native_w >= 1400
            or (page_w_pts is not None and page_w_pts >= 360.0)
        )

    def render_page_image(
        self,
        scan_page: int,
        dest_dir: Path,
        width: int = 2000,
        overwrite: bool = False,
        filename: str | None = None,
        *,
        auto_orient: bool = True,
        fixed_rotation_deg: int | None = None,
    ) -> PageScan:
        """Render 1-based PDF `scan_page` to `nXXXX.jpg` (`width=2000`) or `nXXXX_w<width>.jpg` via `pdftoppm`."""
        if not shutil.which("pdftoppm"):
            raise RuntimeError("pdftoppm (poppler-utils) is required for local PDF rendering.")
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_name = filename or (
            f"n{scan_page:04d}.jpg" if width == 2000 else f"n{scan_page:04d}_w{width}.jpg"
        )
        dest = dest_dir / out_name
        page_url = f"{self.source_url}#page={scan_page}"

        existed_before = (not overwrite) and is_valid_image_file(dest)
        if not existed_before:
            if dest.exists():
                with contextlib.suppress(OSError):
                    dest.unlink(missing_ok=True)
                    orient_sidecar_path(dest).unlink(missing_ok=True)
            with tempfile.TemporaryDirectory(
                dir=dest_dir,
                prefix=f".pdftoppm_n{scan_page:04d}_",
            ) as tmpd:
                prefix = Path(tmpd) / "page"
                proc = subprocess.run(
                    [
                        "pdftoppm",
                        "-jpeg",
                        "-jpegopt",
                        "quality=93",
                        "-f",
                        str(scan_page),
                        "-l",
                        str(scan_page),
                        "-scale-to-x",
                        str(width),
                        "-scale-to-y",
                        "-1",
                        str(self.pdf_path),
                        str(prefix),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                rendered = sorted(Path(tmpd).glob("page*.jpg"))
                if proc.returncode != 0 or not rendered:
                    raise RuntimeError(
                        f"pdftoppm failed on {self.pdf_path} page {scan_page}: {proc.stderr.strip()}"
                    )
                os.replace(rendered[0], dest)

        applied_rot, raw_sha = apply_and_record_scan_orientation(
            dest,
            existed_before=existed_before,
            auto_orient=auto_orient,
            fixed_rotation_deg=fixed_rotation_deg,
        )

        with Image.open(dest) as im:
            dims = im.size
            mode = im.mode

        return PageScan(
            ia_id=self.doc_id,
            scan_page=scan_page,
            local_path=dest,
            source_page_url=page_url,
            dims_px=dims,
            image_mode=mode,
            image_sha256=sha256_file(dest),
            requested_width=width,
            render_method="local_pdf_pdftoppm",
            applied_rotation_deg=applied_rot,
            raw_source_sha256=raw_sha,
        )
