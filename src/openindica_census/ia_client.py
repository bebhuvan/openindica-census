"""Internet Archive client with provenance tracking and deterministic caching."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import httpx
from PIL import Image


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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class IAClient:
    """Thin, polite Internet Archive metadata and page-image fetcher."""

    def __init__(self, timeout: float = 45.0) -> None:
        self._client = httpx.Client(
            headers={"User-Agent": "OpenIndica-Census/0.1 (scholarly archival digitization)"},
            follow_redirects=True,
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self._client.close()

    def get_metadata(self, ia_id: str) -> dict[str, Any]:
        resp = self._client.get(f"https://archive.org/metadata/{ia_id}")
        resp.raise_for_status()
        return resp.json()

    def fetch_page_image(
        self,
        ia_id: str,
        scan_page: int,
        dest_dir: Path,
        width: int = 2000,
        overwrite: bool = False,
    ) -> PageScan:
        """Download a single BookReader page image at the requested pixel width."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"n{scan_page:04d}.jpg"
        source_url = f"https://archive.org/details/{ia_id}/page/n{scan_page}"

        if overwrite or not dest.exists():
            url = f"https://archive.org/download/{ia_id}/page/n{scan_page}_w{width}.jpg"
            resp = self._client.get(url)
            resp.raise_for_status()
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
        )
