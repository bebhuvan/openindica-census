"""Internet Archive client with polite backoff, provenance, scandata, and custodial metadata."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import httpx
from PIL import Image

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
YEAR_RE = re.compile(r"\b(1[789]\d{2}|20\d{2})\b")

_ORIENT_KEYWORDS: frozenset[str] = frozenset(
    {
        "total",
        "males",
        "females",
        "persons",
        "rural",
        "urban",
        "population",
        "workers",
        "state",
        "district",
        "towns",
        "villages",
        "india",
        "statement",
        "table",
        "hindoos",
        "mahomedans",
        "christians",
        "literate",
        "cultivators",
        "census",
    }
)


def atomic_write_bytes(dest: Path, data: bytes) -> None:
    """Write bytes atomically via a same-directory temp file and `os.replace`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=dest.parent,
        prefix=f".{dest.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.replace(tmp_path, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(dest: Path, text: str, encoding: str = "utf-8") -> None:
    """Write UTF-8 text atomically via a same-directory temp file and `os.replace`."""
    atomic_write_bytes(dest, text.encode(encoding))


def is_valid_image_file(path: Path) -> bool:
    """Return True if `path` exists and decodes cleanly via Pillow."""
    if not path.is_file():
        return False
    try:
        with Image.open(path) as im:
            im.load()
        return True
    except (OSError, ValueError, SyntaxError):
        return False


def _score_tesseract_tsv(im: Image.Image) -> float:
    w, h = im.size
    if max(w, h) > 1250:
        scale = 1250.0 / max(w, h)
        im = im.resize(
            (max(1, int(w * scale)), max(1, int(h * scale))),
            Image.Resampling.BILINEAR,
        )
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    with tempfile.NamedTemporaryFile(suffix=".jpg") as tf:
        im.save(tf.name, format="JPEG", quality=85)
        try:
            res = subprocess.run(
                ["tesseract", tf.name, "stdout", "--psm", "6", "tsv"],
                check=False,
                capture_output=True,
                text=True,
                timeout=18,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired):
            return 0.0
    if res.returncode != 0:
        return 0.0
    score = 0.0
    for line in res.stdout.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        try:
            conf = float(parts[10])
        except ValueError:
            continue
        txt = parts[11].strip()
        alnum = sum(ch.isalnum() for ch in txt)
        if conf >= 55.0 and alnum >= 2:
            w_score = conf * min(alnum, 6)
            if re.sub(r"[^a-z]", "", txt.lower()) in _ORIENT_KEYWORDS:
                w_score *= 2.0
            score += w_score
    return score


def detect_broadsheet_rotation_cw(image_path: Path) -> int:
    """Detect whether a pixel-baked sideways broadsheet scan requires `90` or `270` degrees CW rotation.

    Returns `0` for upright scans (including upright tables with vertical column headers) and
    `90` or `270` (clockwise degrees) for sideways landscape broadsheets (`1872 n0741-0754`,
    `1971 pp. 32-49`, etc.).
    """
    if not shutil.which("tesseract") or not image_path.is_file():
        return 0
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        res = subprocess.run(
            ["tesseract", str(image_path), "stdout", "--psm", "0"],
            check=False,
            capture_output=True,
            text=True,
            timeout=18,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0

    m = re.search(r"Rotate:\s*(\d+)", f"{res.stdout}\n{res.stderr}")
    if not m:
        return 0
    osd_deg = int(m.group(1))
    if osd_deg not in (90, 270):
        return 0

    try:
        with Image.open(image_path) as raw:
            im = raw.convert("L")
    except (OSError, ValueError):
        return 0

    # Strip top/bottom 5-12% folios & archival watermarks ("Digitized by Google") that remain upright
    w, h = im.size
    inner = im.crop((int(w * 0.04), int(h * 0.05), int(w * 0.96), int(h * 0.88)))
    s90 = _score_tesseract_tsv(inner.transpose(Image.Transpose.ROTATE_270))   # 90° CW
    s270 = _score_tesseract_tsv(inner.transpose(Image.Transpose.ROTATE_90))   # 270° CW
    s0 = _score_tesseract_tsv(inner)
    best_deg, best_score = (90, s90) if s90 >= s270 else (270, s270)
    if best_score > max(s0 * 1.25, 250.0):
        return best_deg
    return 0


def orient_sidecar_path(image_path: Path) -> Path:
    """Return `<dir>/<stem>.orient.json` tracking canonical pre-rotation provenance."""
    return image_path.with_suffix(".orient.json")


def read_canonical_scan_rotation(scans_dir: Path, scan_page: int) -> int | None:
    """Read `applied_rotation_deg` from `scans/nXXXX.orient.json` if present."""
    sc = scans_dir / f"n{scan_page:04d}.orient.json"
    if not sc.is_file():
        return None
    try:
        data = json.loads(sc.read_text(encoding="utf-8"))
        val = int(data.get("applied_rotation_deg", 0))
        return val if val in (0, 90, 270) else 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def apply_and_record_scan_orientation(
    dest: Path,
    *,
    existed_before: bool,
    auto_orient: bool = True,
    fixed_rotation_deg: int | None = None,
) -> tuple[int, str]:
    """Ensure `dest` is oriented cleanly and record `(applied_rotation_deg, raw_source_sha256)`."""
    sidecar = orient_sidecar_path(dest)
    cur_sha = sha256_file(dest)
    if existed_before:
        if sidecar.is_file():
            try:
                sdata = json.loads(sidecar.read_text(encoding="utf-8"))
                if sdata.get("oriented_image_sha256") == cur_sha:
                    rot = int(sdata.get("applied_rotation_deg", 0))
                    raw_sha = str(sdata.get("raw_source_sha256") or cur_sha)
                    return rot, raw_sha
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        # Preserve pre-existing un-sidecarred scans untouched so old checkpoints never drift
        return 0, cur_sha

    raw_sha = cur_sha
    if fixed_rotation_deg is not None:
        rot_cw = fixed_rotation_deg if fixed_rotation_deg in (90, 270) else 0
    elif auto_orient:
        rot_cw = detect_broadsheet_rotation_cw(dest)
    else:
        rot_cw = 0

    if rot_cw in (90, 270):
        transpose_op = Image.Transpose.ROTATE_270 if rot_cw == 90 else Image.Transpose.ROTATE_90
        with Image.open(dest) as im:
            rotated = im.transpose(transpose_op)
            fd, tmp_name = tempfile.mkstemp(
                dir=dest.parent,
                prefix=f".{dest.name}.rot.",
                suffix=".jpg",
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as fh:
                    rotated.save(fh, format="JPEG", quality=94)
                    fh.flush()
                os.replace(tmp_path, dest)
            except BaseException:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
                raise
        cur_sha = sha256_file(dest)

    atomic_write_text(
        sidecar,
        json.dumps(
            {
                "applied_rotation_deg": rot_cw,
                "raw_source_sha256": raw_sha,
                "oriented_image_sha256": cur_sha,
            },
            indent=2,
        ),
    )
    return rot_cw, raw_sha


def max_scandata_leaf(scandata: Mapping[Any, Any] | None) -> int | None:
    """Extract maximum 0-based IA `scandata` leaf index (`N - 1`) across XML-parsed or raw JSON shapes."""
    if not scandata or not isinstance(scandata, Mapping):
        return None
    page_data = scandata.get("pageData")
    if isinstance(page_data, Mapping) and page_data:
        int_keys = [int(str(k)) for k in page_data if str(k).isdigit()]
        if int_keys:
            return max(int_keys)
    elif isinstance(page_data, list) and page_data:
        return len(page_data) - 1

    book_data = scandata.get("bookData")
    if isinstance(book_data, Mapping):
        lc = book_data.get("leafCount")
        if lc is not None and str(lc).isdigit() and int(str(lc)) > 0:
            return int(str(lc)) - 1

    int_keys = [int(str(k)) for k in scandata if str(k).isdigit()]
    return max(int_keys) if int_keys else None


def validate_ia_scan_page_bounds(
    ia_id: str,
    scan_page: int,
    scandata: Mapping[Any, Any] | None = None,
) -> None:
    """Validate 0-based IA leaf number (`0..N-1`) against `scandata` when available."""
    if scan_page < 0:
        raise ValueError(f"IA scan_page must be >= 0 (0-based leaf index), got {scan_page} for {ia_id!r}")
    max_leaf = max_scandata_leaf(scandata)
    if max_leaf is not None and scan_page > max_leaf:
        raise ValueError(
            f"IA scan_page={scan_page} out of 0-based scandata bounds (0..{max_leaf}) for {ia_id!r}"
        )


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
    applied_rotation_deg: int = 0
    raw_source_sha256: str = ""

    @property
    def width(self) -> int:
        return self.dims_px[0]

    @property
    def height(self) -> int:
        return self.dims_px[1]

    @property
    def sha256(self) -> str:
        return self.image_sha256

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
            "applied_rotation_deg": self.applied_rotation_deg,
            "raw_source_sha256": self.raw_source_sha256 or self.image_sha256,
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
        max_retries: int = 6,
        base_delay: float = 2.0,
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
        self.close()

    def close(self) -> None:
        self._client.close()

    def _sleep_backoff(self, attempt: int, retry_after: str | None = None) -> None:
        if retry_after:
            with contextlib.suppress(ValueError):
                ra_val = float(retry_after.strip())
                if ra_val > 0:
                    time.sleep(min(90.0, ra_val))
                    return
        delay = min(32.0, self.base_delay * (2**attempt))
        jitter = random.uniform(0.2, min(3.0, 0.25 * delay))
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
        *,
        scandata: Mapping[Any, Any] | None = None,
        auto_orient: bool = True,
        fixed_rotation_deg: int | None = None,
    ) -> PageScan:
        """Download a single BookReader page image at the requested pixel width.

        Defaults to `nXXXX.jpg` when `width == 2000` (for canonical scans) and
        `nXXXX_w<width>.jpg` for other widths unless `filename` is explicitly given,
        preventing width collisions in the same directory.
        """
        validate_ia_scan_page_bounds(ia_id, scan_page, scandata)
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_name = filename or (
            f"n{scan_page:04d}.jpg" if width == 2000 else f"n{scan_page:04d}_w{width}.jpg"
        )
        dest = dest_dir / out_name
        source_url = f"https://archive.org/details/{ia_id}/page/n{scan_page}"

        existed_before = (not overwrite) and is_valid_image_file(dest)
        if not existed_before:
            if dest.exists():
                with contextlib.suppress(OSError):
                    dest.unlink(missing_ok=True)
                    orient_sidecar_path(dest).unlink(missing_ok=True)
            url = f"https://archive.org/download/{ia_id}/page/n{scan_page}_w{width}.jpg"
            resp = self._get_with_retry(url)
            ctype = resp.headers.get("content-type", "")
            if ctype and not ctype.startswith("image"):
                raise ValueError(f"Expected image for {ia_id} n{scan_page}, got {ctype}")
            atomic_write_bytes(dest, resp.content)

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
            ia_id=ia_id,
            scan_page=scan_page,
            local_path=dest,
            source_page_url=source_url,
            dims_px=dims,
            image_mode=mode,
            image_sha256=sha256_file(dest),
            requested_width=width,
            render_method="ia_page_jpeg",
            applied_rotation_deg=applied_rot,
            raw_source_sha256=raw_sha,
        )

    def fetch_highres_page_image(
        self,
        ia_id: str,
        scan_page: int,
        dest_dir: Path,
        width: int = 3000,
        overwrite: bool = False,
        filename: str | None = None,
        *,
        scandata: Mapping[Any, Any] | None = None,
        auto_orient: bool = True,
        fixed_rotation_deg: int | None = None,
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
            scandata=scandata,
            auto_orient=auto_orient,
            fixed_rotation_deg=fixed_rotation_deg,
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
            leaf_raw = page_el.attrib.get("leafNum")
            if leaf_raw is None:
                leaf_raw = page_el.findtext("leafNum")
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
