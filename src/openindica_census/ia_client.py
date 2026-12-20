"""Internet Archive client with polite backoff, provenance, scandata, and custodial metadata."""

from __future__ import annotations

import contextlib
import hashlib
import random
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import httpx
from PIL import Image

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
YEAR_RE = re.compile(r"\b(1[789]\d{2}|20\d{2})\b")


@dataclass(frozen=True)
class PageScan:
    """Provenance-linked local page scan."""

    ia_id: str
    scan_page: int
    local_path: Path
    source_page_url: str
    dims_px: tuple[int, int]
    image_mode: str
    image_sha256: str
    requested_width: int | None = None
    render_method: str = "ia_page_jpeg"

    def to_image_provenance(
        self,
        printed_page: str = "",
        crop: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Serialize Layer 2 image_provenance dictionary aligned with PROVENANCE.md."""
        return {
            "scan_page": self.scan_page,
            "printed_page": printed_page,
            "source_page_url": self.source_page_url,
            "render_method": self.render_method,
            "dims_px": list(self.dims_px),
            "image_sha256": self.image_sha256,
            "crop": crop,
        }


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file in streaming 64 KiB chunks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _as_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val).strip()
    return [s] if s else []


def _as_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return "; ".join(str(x).strip() for x in val if str(x).strip())
    return str(val).strip()


def _extract_year(meta: dict[str, Any]) -> int | None:
    for key in ("date", "year", "title"):
        raw = _as_str(meta.get(key))
        m = YEAR_RE.search(raw)
        if m:
            return int(m.group(1))
    return None


class IAClient:
    """Thin, polite Internet Archive metadata, scandata, and page-image fetcher."""

    def __init__(
        self,
        timeout: float = 45.0,
        max_retries: int = 4,
        base_delay: float = 1.5,
    ) -> None:
        self.max_retries = max_retries
        self.base_delay = base_delay
        self._client = httpx.Client(
            headers={"User-Agent": "OpenIndica-Census/0.1 (scholarly archival digitization)"},
            follow_redirects=True,
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self._client.close()

    def _sleep_backoff(self, attempt: int, retry_after: str | None = None) -> None:
        delay = min(30.0, self.base_delay * (2**attempt))
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, min(60.0, float(retry_after.strip())))
        jitter = random.uniform(0.0, 0.4 * (2**attempt))
        time.sleep(delay + jitter)

    def _get_with_retry(self, url: str) -> httpx.Response:
        for attempt in range(self.max_retries):
            try:
                resp = self._client.get(url)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt >= self.max_retries - 1:
                    raise
                self._sleep_backoff(attempt)
                continue

            if resp.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries - 1:
                self._sleep_backoff(attempt, resp.headers.get("Retry-After"))
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError(f"Exhausted {self.max_retries} retries fetching {url}")

    def get_metadata(self, ia_id: str) -> dict[str, Any]:
        """Fetch Internet Archive item metadata JSON."""
        resp = self._get_with_retry(f"https://archive.org/metadata/{ia_id}")
        return resp.json()

    def fetch_page_image(
        self,
        ia_id: str,
        scan_page: int,
        dest_dir: Path,
        width: int = 2000,
        overwrite: bool = False,
        filename: str | None = None,
    ) -> PageScan:
        """Download a single BookReader page image at the requested pixel width.

        Defaults to `nXXXX.jpg` when `width == 2000` (for canonical scans) and
        `nXXXX_w<width>.jpg` for other widths unless `filename` is explicitly given,
        preventing width collisions in the same directory.
        """
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_name = filename or (
            f"n{scan_page:04d}.jpg" if width == 2000 else f"n{scan_page:04d}_w{width}.jpg"
        )
        dest = dest_dir / out_name
        source_url = f"https://archive.org/details/{ia_id}/page/n{scan_page}"

        if overwrite or not dest.exists():
            url = f"https://archive.org/download/{ia_id}/page/n{scan_page}_w{width}.jpg"
            resp = self._get_with_retry(url)
            ctype = resp.headers.get("content-type", "")
            if not ctype.startswith("image"):
                raise ValueError(f"Expected image for {ia_id} n{scan_page}, got {ctype}")
            dest.write_bytes(resp.content)

        with Image.open(dest) as im:
            dims = im.size
            mode = im.mode

        return PageScan(
            ia_id=ia_id,
            scan_page=scan_page,
            local_path=dest,
            source_page_url=source_url,
            dims_px=dims,
            image_mode=mode,
            image_sha256=sha256_file(dest),
            requested_width=width,
            render_method="ia_page_jpeg",
        )

    def fetch_highres_page_image(
        self,
        ia_id: str,
        scan_page: int,
        dest_dir: Path,
        width: int = 3000,
        overwrite: bool = False,
        filename: str | None = None,
    ) -> PageScan:
        """Download a high-resolution scan (default width=3000 -> `nXXXX_w3000.jpg`)."""
        out_name = filename or f"n{scan_page:04d}_w{width}.jpg"
        return self.fetch_page_image(
            ia_id=ia_id,
            scan_page=scan_page,
            dest_dir=dest_dir,
            width=width,
            overwrite=overwrite,
            filename=out_name,
        )

    def get_scandata(self, ia_id: str) -> dict[int, dict[str, str]]:
        """Parse `<ia_id>_scandata.xml` -> `{scan_page: {'page_type', 'printed_page'}}`."""
        candidate_urls = [f"https://archive.org/download/{ia_id}/{ia_id}_scandata.xml"]
        xml_text: str | None = None

        for url in candidate_urls:
            try:
                resp = self._get_with_retry(url)
                xml_text = resp.text
                break
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise

        if xml_text is None:
            # Fallback: look up any scandata XML listed in IA metadata files
            meta = self.get_metadata(ia_id)
            for f in meta.get("files") or []:
                fname = str(f.get("name") or "")
                if fname.endswith("scandata.xml"):
                    try:
                        resp = self._get_with_retry(f"https://archive.org/download/{ia_id}/{fname}")
                        xml_text = resp.text
                        break
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code != 404:
                            raise

        if not xml_text:
            return {}

        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return {}

        out: dict[int, dict[str, str]] = {}
        for page_el in root.findall(".//page"):
            leaf_raw = page_el.attrib.get("leafNum") or page_el.findtext("leafNum")
            if leaf_raw is None:
                continue
            try:
                scan_page = int(str(leaf_raw).strip())
            except ValueError:
                continue
            page_type = (page_el.findtext("pageType") or "Normal").strip()
            printed_page = (page_el.findtext("pageNumber") or "").strip()
            out[scan_page] = {
                "page_type": page_type,
                "printed_page": printed_page,
            }
        return out

    def fetch_volume_custodial_metadata(
        self,
        ia_id: str,
        corpus: str = "census-of-india",
    ) -> dict[str, Any]:
        """Fetch IA metadata and build Layer 1 `volume_metadata.json` (PROVENANCE.md)."""
        raw_meta = self.get_metadata(ia_id)
        meta = raw_meta.get("metadata") or {}
        files = raw_meta.get("files") or []

        title = _as_str(meta.get("title")) or ia_id
        creator = _as_str(meta.get("creator"))
        publisher = _as_str(meta.get("publisher"))
        date_str = _as_str(meta.get("date") or meta.get("year"))
        pub_year = _extract_year(meta)
        languages = _as_list(meta.get("language")) or ["eng"]
        subjects = _as_list(meta.get("subject"))
        description = _as_str(meta.get("description"))
        holding_institution = _as_str(meta.get("contributor"))
        scanner = _as_str(meta.get("scanner"))
        ark_id = _as_str(meta.get("identifier-ark"))
        possible_copyright = _as_str(meta.get("possible-copyright-status"))

        ppi_raw = _as_list(meta.get("ppi"))
        ppi: int | None = None
        if ppi_raw:
            try:
                ppi = int(ppi_raw[0])
            except ValueError:
                ppi = None

        total_pages_raw = _as_str(meta.get("imagecount"))
        total_pages: int | None = None
        if total_pages_raw:
            try:
                total_pages = int(total_pages_raw)
            except ValueError:
                total_pages = None

        # Choose primary archival source file (prefer *_jp2.zip, then *_tif.zip, then *.pdf)
        source_entry: dict[str, Any] | None = None
        for suffix in ("_jp2.zip", "_raw_jp2.zip", "_tif.zip", ".pdf"):
            match = next(
                (f for f in files if str(f.get("name") or "").lower().endswith(suffix)),
                None,
            )
            if match is not None:
                source_entry = match
                break

        source_file = str((source_entry or {}).get("name") or f"{ia_id}.pdf")
        source_format = str((source_entry or {}).get("format") or "")
        source_md5 = (source_entry or {}).get("md5")
        source_sha1 = (source_entry or {}).get("sha1")

        # Determine public domain basis accurately
        if pub_year is not None and pub_year <= 1930:
            rights_status = "Public Domain"
            license_url = "https://creativecommons.org/publicdomain/mark/1.0/"
            legal_basis = (
                f"Published {pub_year}; Indian Copyright Act 1957 s. 28 "
                "(60-year government work term expired) and pre-1931 US public domain."
            )
        elif pub_year is not None and pub_year <= 1965:
            rights_status = "Public Domain"
            license_url = "https://creativecommons.org/publicdomain/mark/1.0/"
            legal_basis = (
                f"Published {pub_year}; Indian Copyright Act 1957 s. 28 "
                "(60-year government work term expired)."
            )
        elif possible_copyright.upper() == "NOT_IN_COPYRIGHT":
            rights_status = "Public Domain"
            license_url = "https://creativecommons.org/publicdomain/mark/1.0/"
            legal_basis = "Marked NOT_IN_COPYRIGHT by holding archive."
        else:
            rights_status = possible_copyright or "Rights Undetermined"
            license_url = "https://creativecommons.org/publicdomain/zero/1.0/"
            legal_basis = f"Upstream IA copyright marker: {possible_copyright or 'unspecified'}."

        item_url = f"https://archive.org/details/{ia_id}"
        attribution_note = (
            "Original scan courtesy of Internet Archive / holding library; "
            "OpenIndica transcription released under CC0 1.0."
        )

        return {
            "schema_version": "openindica-volume-v1",
            "corpus": corpus,
            "doc_id": ia_id,
            "bibliographic": {
                "title": title,
                "creator": creator,
                "edition": _as_str(meta.get("edition")),
                "publisher": publisher,
                "publication_year": pub_year,
                "date": date_str,
                "language": languages,
                "subjects": subjects,
                "description": description,
            },
            "dublin_core": {
                "dc:title": title,
                "dc:creator": creator,
                "dc:publisher": publisher,
                "dc:date": date_str or (str(pub_year) if pub_year is not None else ""),
                "dc:language": languages,
                "dc:subject": subjects,
                "dc:description": description,
                "dc:identifier": item_url,
                "dc:source": _as_str(meta.get("source")) or item_url,
                "dc:rights": rights_status,
            },
            "source": {
                "repository": "Internet Archive",
                "identifier": ia_id,
                "item_url": item_url,
                "ark_identifier": ark_id,
                "source_file": source_file,
                "source_file_format": source_format,
                "source_md5": source_md5,
                "source_sha1": source_sha1,
                "source_sha256": None,
                "holding_institution": holding_institution,
                "scanner": scanner,
                "ppi": ppi,
                "total_scan_pages": total_pages,
            },
            "rights": {
                "status": rights_status,
                "license_url": license_url,
                "possible_copyright_status": possible_copyright,
                "legal_basis": legal_basis,
                "attribution_note": attribution_note,
            },
        }
