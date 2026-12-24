"""PaddleOCR-VL-1.8 hosted API client, HTML table parser, sidecar cache, and $0 witness helpers."""

from __future__ import annotations

import contextlib
import json
import mimetypes
import os
import random
import re
import time
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Self

import httpx
from dotenv import load_dotenv

load_dotenv()

JOB_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_TRAIL_PUNCT_RE = re.compile(r"[.\-\u2014\u2013_:\s]+$")
_NIL_RE = re.compile(r"^(?:[.\-\u2014\u2013_]+|nil|blank)$", re.IGNORECASE)
_FOOTNOTE_RE = re.compile(r"([*†‡§‖¶]+)$")


class SimpleHTMLTableParser(HTMLParser):
    """Parse HTML <table> into a 2D grid expanding colspan and rowspan."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[tuple[int, int, str]]] = []
        self._cur_row: list[tuple[int, int, str]] = []
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._rowspan = 1
        self._colspan = 1

    @staticmethod
    def _parse_span(raw: str | None) -> int:
        if not raw:
            return 1
        try:
            return max(1, int(str(raw).strip()))
        except ValueError:
            return 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._cur_row = []
        elif t in ("td", "th"):
            self._in_cell = True
            self._cell_buf = []
            amap = dict(attrs)
            self._rowspan = self._parse_span(amap.get("rowspan"))
            self._colspan = self._parse_span(amap.get("colspan"))
        elif t == "br" and self._in_cell:
            self._cell_buf.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = " ".join("".join(self._cell_buf).split())
            self._cur_row.append((self._rowspan, self._colspan, txt))
        elif t == "tr" and self._cur_row:
            self.rows.append(self._cur_row)
            self._cur_row = []

    def to_grid(self) -> list[list[str]]:
        """Expand colspan and rowspan cells into a dense 2D list of strings."""
        grid: list[list[str]] = []
        pending: dict[tuple[int, int], str] = {}
        for r_idx, raw_row in enumerate(self.rows):
            out_row: list[str] = []
            c_idx = 0
            for rs, cs, txt in raw_row:
                while (r_idx, c_idx) in pending:
                    out_row.append(pending.pop((r_idx, c_idx)))
                    c_idx += 1
                for dc in range(cs):
                    out_row.append(txt if dc == 0 else "")
                    for dr in range(1, rs):
                        pending[(r_idx + dr, c_idx + dc)] = txt if dc == 0 else ""
                c_idx += cs
            while (r_idx, c_idx) in pending:
                out_row.append(pending.pop((r_idx, c_idx)))
                c_idx += 1
            grid.append(out_row)
        return grid


def _classify_html_cell(raw: str) -> str:
    """Classify an HTML table data cell as `'num'`, `'lbl'`, or `'empty'`."""
    s = raw.strip()
    if not s:
        return "empty"
    low = s.lower().strip(".")
    if low in {"-", "--", "—", "..", "...", "nil", "n.a", "na"}:
        return "num"
    if low in {"t", "r", "u", "total", "rural", "urban"}:
        return "lbl"
    # Pure small serial integers ("1", "2.") in a narrow column are stub serials, whereas multi-digit
    # numbers or numbers without alphabetic words are data cells.
    has_word = bool(re.search(r"[A-Za-z]{2,}", s))
    digits = sum(ch.isdigit() for ch in s)
    if has_word:
        return "lbl"
    if digits > 0:
        return "num"
    return "lbl"


def _choose_label_split(
    header_rows: list[list[str]],
    data_rows: list[list[str]],
    max_w: int,
    expected_cols: int,
) -> tuple[int, int]:
    """Return `(left_label_cols, right_label_cols)` detecting right-hand stubs (e.g. 1971 recto)."""
    if max_w <= 1:
        return 0, 0

    col_num_scores: list[float] = []
    col_lbl_scores: list[float] = []
    stub_hdr_re = re.compile(
        r"\b(state|district|tehsil|taluk|town|village|unit|name|t/r/u|rural|urban|sl\.?|serial)\b",
        re.IGNORECASE,
    )
    for ci in range(max_w):
        n_num = 0
        n_lbl = 0
        for r in data_rows:
            kind = _classify_html_cell(r[ci])
            if kind == "num":
                n_num += 1
            elif kind == "lbl":
                n_lbl += 1
        tot = max(1, n_num + n_lbl)
        num_ratio = n_num / tot
        lbl_ratio = n_lbl / tot
        hdr_txt = " ".join(hr[ci] for hr in header_rows if hr[ci].strip())
        if stub_hdr_re.search(hdr_txt) and num_ratio < 0.5:
            lbl_ratio += 0.35
        col_num_scores.append(num_ratio)
        col_lbl_scores.append(lbl_ratio)

    if expected_cols > 0:
        k = max(0, max_w - expected_cols)
        if k > 3:
            k = 1
        if max_w <= k:
            return 0, 0
        if k == 0:
            return 0, 0
        best_split = (k, 0)
        best_val = -1e9
        for lk in range(k + 1):
            rk = k - lk
            stripped_idxs = list(range(lk)) + list(range(max_w - rk, max_w))
            kept_idxs = list(range(lk, max_w - rk))
            # Small tie-breaker (+0.05 * lk) keeps traditional left stubs when ambiguous
            val = (
                sum(col_lbl_scores[i] for i in stripped_idxs)
                + sum(col_num_scores[i] for i in kept_idxs)
                + 0.05 * lk
            )
            if val > best_val:
                best_val = val
                best_split = (lk, rk)
        return best_split

    # expected_cols == 0: default is 1 label column; check if right side is clearly the stub (1 or 2 cols)
    candidates = [(1, 0), (0, 1)]
    if max_w >= 4 and col_lbl_scores[-1] >= 0.75 and col_lbl_scores[-2] >= 0.75 and col_num_scores[0] >= 0.75:
        candidates.append((0, 2))
    best_split = (1, 0)
    best_val = -1e9
    for lk, rk in candidates:
        stripped_idxs = list(range(lk)) + list(range(max_w - rk, max_w))
        kept_idxs = list(range(lk, max_w - rk))
        val = (
            sum(col_lbl_scores[i] / max(1, len(stripped_idxs)) for i in stripped_idxs)
            + sum(col_num_scores[i] / max(1, len(kept_idxs)) for i in kept_idxs)
            + (0.05 if lk > 0 else 0.0)
        )
        if val > best_val:
            best_val = val
            best_split = (lk, rk)
    return best_split


def html_table_to_schema(
    html: str,
    expected_cols: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert an HTML <table> fragment into canonical `(columns, rows)` structures."""
    parser = SimpleHTMLTableParser()
    parser.feed(html)
    grid = parser.to_grid()
    if not grid:
        return [], []

    max_w = max(len(r) for r in grid)
    norm_grid = [r + [""] * (max_w - len(r)) for r in grid]

    def _is_col_number_header_row(row_cells: list[str]) -> bool:
        nums: list[int] = []
        for raw_c in row_cells:
            s = raw_c.strip().strip(":;.,()[]")
            if not s:
                continue
            if s in ("I", "l", "|"):
                s = "1"
            if re.fullmatch(r"\d{1,2}", s):
                nums.append(int(s))
            else:
                return False
        if len(nums) < 2:
            return False
        # Printed column-number strips run sequentially (e.g. 1..10 or 9..17 followed by right-stub 2, 1)
        unit_step_pairs = sum(
            1 for k_i in range(len(nums) - 1) if 1 <= abs(nums[k_i + 1] - nums[k_i]) <= 2
        )
        return max(nums) <= max(64, max_w + 16) and unit_step_pairs >= max(1, int(0.65 * (len(nums) - 1)))

    # Heuristic: first row with >= 2 data-number cells (excluding sequential col-number strips) starts data
    data_start = 0
    for i, r in enumerate(norm_grid):
        if _is_col_number_header_row(r):
            continue
        num_like = sum(
            1
            for c in r
            if re.search(r"\d", c)
            and not re.fullmatch(r"\(\d{1,2}\)\.?", c.strip())
            and not re.search(r"[A-Za-z]{2,}", c)
        )
        if num_like >= (1 if expected_cols <= 2 else 2):
            data_start = i
            break

    header_rows = norm_grid[:data_start]
    data_rows = norm_grid[data_start:]

    left_k, right_k = _choose_label_split(header_rows, data_rows, max_w, expected_cols)
    data_end_col = max_w - right_k

    columns: list[dict[str, Any]] = []
    for out_ci, ci in enumerate(range(left_k, data_end_col)):
        hp = [hr[ci] for hr in header_rows if hr[ci].strip()]
        columns.append(
            {
                "col_index": out_ci,
                "printed_col_num": "",
                "header_path": hp or [f"col_{ci}"],
            }
        )

    rows: list[dict[str, Any]] = []
    for ri, r in enumerate(data_rows):
        lbl_parts = [x for x in r[:left_k] if x.strip()]
        if right_k > 0:
            lbl_parts.extend(x for x in r[data_end_col:] if x.strip())
        lbl = " ".join(lbl_parts).strip()
        cells = r[left_k:data_end_col]
        low = lbl.lower()
        if "grand total" in low:
            rtype = "grand_total"
        elif "total" in low:
            rtype = "total"
        else:
            rtype = "data"
        rows.append(
            {
                "row_index": ri,
                "row_type": rtype,
                "group_path": [],
                "row_label": lbl,
                "cells": cells,
            }
        )
    return columns, rows


@dataclass
class PaddlePageResult:
    """Structured layout + OCR output from PaddleOCR-VL-1.8."""

    blocks: list[dict[str, Any]]
    table_blocks: list[dict[str, Any]]
    markdown_text: str
    latency_s: float
    raw_result: dict[str, Any]
    model: str = "PaddleOCR-VL-1.8"
    image_path: str = ""
    image_size: list[int] | None = None
    from_cache: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize result for sidecar JSON storage."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, from_cache: bool = True) -> Self:
        """Reconstruct a PaddlePageResult from a sidecar JSON dictionary."""
        blocks = list(data.get("blocks") or [])
        table_blocks = list(
            data.get("table_blocks")
            or [b for b in blocks if b.get("block_label") == "table"]
        )
        img_sz = data.get("image_size")
        parsed_sz = (
            [int(img_sz[0]), int(img_sz[1])]
            if isinstance(img_sz, (list, tuple)) and len(img_sz) == 2
            else None
        )
        return cls(
            blocks=blocks,
            table_blocks=table_blocks,
            markdown_text=str(data.get("markdown_text") or ""),
            latency_s=float(data.get("latency_s") or 0.0),
            raw_result=dict(data.get("raw_result") or {}),
            model=str(data.get("model") or "PaddleOCR-VL-1.8"),
            image_path=str(data.get("image_path") or ""),
            image_size=parsed_sz,
            from_cache=from_cache,
        )


def paddle_sidecar_path(sidecar_dir: Path, scan_page: int) -> Path:
    """Return canonical `<sidecar_dir>/nXXXX.paddle.json` path."""
    return sidecar_dir / f"n{scan_page:04d}.paddle.json"


def save_paddle_sidecar(result: PaddlePageResult, sidecar_path: Path) -> Path:
    """Save a PaddlePageResult atomically as a formatted JSON sidecar file."""
    from openindica_census.ia_client import atomic_write_text

    payload = result.to_dict()
    payload["from_cache"] = False
    atomic_write_text(sidecar_path, json.dumps(payload, indent=2, ensure_ascii=False))
    return sidecar_path


def load_paddle_sidecar(sidecar_path: Path) -> PaddlePageResult | None:
    """Load a cached `<sidecar_dir>/nXXXX.paddle.json` sidecar if present and valid."""
    if not sidecar_path.is_file():
        return None
    try:
        data = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return PaddlePageResult.from_dict(data, from_cache=True)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    return None


def _normalize_blocks(raw_blocks: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for blk in raw_blocks:
        if not isinstance(blk, dict):
            continue
        bbox_raw = blk.get("block_bbox")
        bbox: list[float] | None = None
        if isinstance(bbox_raw, (list, tuple)) and len(bbox_raw) == 4:
            try:
                bbox = [float(v) for v in bbox_raw]
            except (TypeError, ValueError):
                bbox = None
        entry = dict(blk)
        entry["block_label"] = str(blk.get("block_label") or "")
        entry["block_bbox"] = bbox or []
        entry["block_content"] = str(blk.get("block_content") or "")
        normalized.append(entry)
    return normalized


def find_table_bbox(
    blocks: list[dict[str, Any]] | PaddlePageResult,
    img_size: tuple[int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    """Locate the primary `(x1, y1, x2, y2)` pixel bounding box for table block(s).

    Merges vertically adjacent/overlapping table blocks if Paddle splits a single table;
    otherwise returns the largest substantial table block clipped to `img_size`.
    """
    blk_list = blocks.blocks if isinstance(blocks, PaddlePageResult) else blocks
    candidates: list[tuple[float, float, float, float]] = []

    for blk in blk_list:
        if blk.get("block_label") != "table":
            continue
        bbox = blk.get("block_bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        try:
            x1, y1, x2, y2 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        except (TypeError, ValueError):
            continue

        if img_size is not None and max(x1, y1, x2, y2) <= 1.0:
            w, h = img_size
            x1, y1, x2, y2 = x1 * w, y1 * h, x2 * w, y2 * h
        if img_size is not None:
            w, h = img_size
            x1 = max(0.0, min(float(w), x1))
            y1 = max(0.0, min(float(h), y1))
            x2 = max(0.0, min(float(w), x2))
            y2 = max(0.0, min(float(h), y2))

        if x2 > x1 + 2.0 and y2 > y1 + 2.0:
            candidates.append((x1, y1, x2, y2))

    if not candidates:
        return None

    # Sort descending by area; drop tiny degenerate fragments if substantial tables exist
    candidates.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    largest_area = (candidates[0][2] - candidates[0][0]) * (candidates[0][3] - candidates[0][1])
    substantial = [
        b for b in candidates if ((b[2] - b[0]) * (b[3] - b[1])) >= 0.08 * largest_area
    ] or [candidates[0]]

    # Merge vertically nearby blocks that share strong horizontal overlap (e.g. split table halves)
    y_gap_limit = (img_size[1] * 0.12) if img_size is not None else 250.0
    ux1, uy1, ux2, uy2 = substantial[0]
    for bx1, by1, bx2, by2 in substantial[1:]:
        inter_w = max(0.0, min(ux2, bx2) - max(ux1, bx1))
        min_w = min(ux2 - ux1, bx2 - bx1)
        x_overlap = inter_w / max(1.0, min_w)
        y_gap = max(0.0, by1 - uy2, uy1 - by2)
        if x_overlap >= 0.5 and y_gap <= y_gap_limit:
            ux1 = min(ux1, bx1)
            uy1 = min(uy1, by1)
            ux2 = max(ux2, bx2)
            uy2 = max(uy2, by2)

    return (round(ux1), round(uy1), round(ux2), round(uy2))


def paddle_extract_table(
    paddle_res: PaddlePageResult,
    expected_cols: int = 0,
) -> dict[str, Any]:
    """Convert a `PaddlePageResult` into a `census_table_v1`-shaped dictionary."""
    columns: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    if paddle_res.table_blocks:
        best_tbl = max(
            paddle_res.table_blocks,
            key=lambda b: len(str(b.get("block_content") or "")),
        )
        columns, rows = html_table_to_schema(
            str(best_tbl.get("block_content") or ""),
            expected_cols=expected_cols,
        )

    non_empty_text = " ".join(str(b.get("block_content") or "") for b in paddle_res.blocks).strip()
    has_text_blocks = any(b.get("block_label") == "text" for b in paddle_res.blocks)
    if "universal library" in non_empty_text.lower() and not paddle_res.table_blocks:
        page_class = "blank_or_library_slip"
    elif paddle_res.table_blocks and has_text_blocks:
        page_class = "prose_with_inset_table"
    elif paddle_res.table_blocks:
        page_class = "statistical_table_single"
    elif non_empty_text or paddle_res.markdown_text.strip():
        page_class = "prose_only"
    else:
        page_class = "blank_or_library_slip"

    prose_text = (
        paddle_res.markdown_text.strip()
        if page_class in ("prose_only", "prose_with_inset_table")
        else ""
    )
    return {
        "page_class": page_class,
        "printed_page_number": "",
        "table_title": "",
        "is_facing_spread_half": "none",
        "prose_text": prose_text,
        "columns": columns,
        "rows": rows,
        "footnotes": [],
    }


def _norm_label(label: str) -> str:
    s = _TRAIL_PUNCT_RE.sub("", label.strip().lower())
    return " ".join(s.split())


def _norm_cell_val(raw: str | None) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if _NIL_RE.match(s):
        return "0"
    s = _FOOTNOTE_RE.sub("", s).strip()
    s = s.replace("\u00b7", ".").replace("\u2212", "-").replace(",", "").replace(" ", "")
    return s.lower()


def paddle_cross_check_cell(
    paddle_res: PaddlePageResult,
    row_label: str,
    col_index: int,
    candidate_value: str | None = None,
    expected_cols: int = 0,
    row_index: int | None = None,
) -> dict[str, Any]:
    """Cross-check a specific table cell against PaddleOCR-VL-1.8 ($0 witness).

    Matches by normalized `row_label` (fuzzy fallback >= 0.72) or `row_index` when label is empty.
    """
    extracted = paddle_extract_table(paddle_res, expected_cols=expected_cols)
    rows = extracted.get("rows") or []
    if not rows:
        return {
            "found": False,
            "matched_row_label": None,
            "row_match_score": 0.0,
            "col_index": col_index,
            "paddle_value": None,
            "candidate_value": candidate_value,
            "agrees": None,
            "source": paddle_res.model,
        }

    target_norm = _norm_label(row_label)
    best_row: dict[str, Any] | None = None
    best_score = 0.0

    if target_norm:
        for r in rows:
            cand_norm = _norm_label(str(r.get("row_label") or ""))
            if not cand_norm:
                continue
            if cand_norm == target_norm:
                best_row = r
                best_score = 1.0
                break
            score = SequenceMatcher(None, target_norm, cand_norm).ratio()
            if score > best_score:
                best_score = score
                best_row = r
        if best_score < 0.72:
            best_row = None

    if best_row is None and row_index is not None and 0 <= row_index < len(rows):
        best_row = rows[row_index]
        best_score = 0.5 if target_norm else 1.0

    if best_row is None:
        return {
            "found": False,
            "matched_row_label": None,
            "row_match_score": round(best_score, 3),
            "col_index": col_index,
            "paddle_value": None,
            "candidate_value": candidate_value,
            "agrees": None,
            "source": paddle_res.model,
        }

    cells = best_row.get("cells") or []
    if not (0 <= col_index < len(cells)):
        return {
            "found": False,
            "matched_row_label": str(best_row.get("row_label") or ""),
            "row_match_score": round(best_score, 3),
            "col_index": col_index,
            "paddle_value": None,
            "candidate_value": candidate_value,
            "agrees": None,
            "source": paddle_res.model,
        }

    paddle_val = str(cells[col_index])
    agrees: bool | None = None
    if candidate_value is not None:
        agrees = _norm_cell_val(paddle_val) == _norm_cell_val(candidate_value)

    return {
        "found": True,
        "matched_row_label": str(best_row.get("row_label") or ""),
        "row_match_score": round(best_score, 3),
        "col_index": col_index,
        "paddle_value": paddle_val,
        "candidate_value": candidate_value,
        "agrees": agrees,
        "source": paddle_res.model,
    }


class PaddleOCRClient:
    """Official PaddleOCR-VL-1.8 async job client with polite retry/backoff and sidecar caching."""

    JOB_URL = JOB_URL

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "PaddleOCR-VL-1.8",
        timeout: float = 60.0,
        max_retries: int = 6,
        base_delay: float = 2.5,
        poll_interval_s: float = 1.5,
        poll_timeout_s: float = 135.0,
    ) -> None:
        self.api_key = api_key or os.environ["PADDLEOCR_API_KEY"]
        self.model = model
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.poll_interval_s = poll_interval_s
        self.poll_timeout_s = poll_timeout_s
        self._client = httpx.Client(
            headers={"Authorization": f"bearer {self.api_key}"},
            timeout=timeout,
            follow_redirects=True,
        )
        self._dl_client = httpx.Client(timeout=timeout, follow_redirects=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()
        self._dl_client.close()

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

    def _request_with_retry(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        for attempt in range(self.max_retries):
            try:
                resp = self._client.request(method, url, **kwargs)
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
        raise RuntimeError(f"Exhausted {self.max_retries} retries calling {url}")

    def analyze_page(
        self,
        image_path: Path,
        sidecar_path: Path | None = None,
        optional_payload: dict[str, Any] | None = None,
        overwrite: bool = False,
    ) -> PaddlePageResult:
        """Run PaddleOCR-VL-1.8 on `image_path`, optionally caching to `sidecar_path`."""
        if sidecar_path is not None and not overwrite:
            cached = load_paddle_sidecar(sidecar_path)
            if cached is not None:
                return cached

        t0 = time.perf_counter()
        mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
        img_bytes = image_path.read_bytes()
        opt = optional_payload or {
            "useDocOrientationClassify": False,
            "useDocUnwarping": False,
            "useChartRecognition": False,
        }

        data = {
            "model": self.model,
            "optionalPayload": json.dumps(opt),
        }
        files = {"file": (image_path.name, img_bytes, mime_type)}
        submit_resp = self._request_with_retry("POST", self.JOB_URL, data=data, files=files)
        job_id = submit_resp.json()["data"]["jobId"]

        deadline = time.monotonic() + self.poll_timeout_s
        jsonl_url: str | None = None
        while time.monotonic() < deadline:
            poll_resp = self._request_with_retry("GET", f"{self.JOB_URL}/{job_id}")
            jdata = poll_resp.json()["data"]
            state = jdata.get("state")
            if state == "done":
                jsonl_url = jdata["resultUrl"]["jsonUrl"]
                break
            if state in ("failed", "error"):
                raise RuntimeError(
                    f"PaddleOCR job {job_id} {state}: {jdata.get('errorMsg') or 'unknown error'}"
                )
            time.sleep(self.poll_interval_s)

        if not jsonl_url:
            raise TimeoutError(
                f"PaddleOCR job {job_id} timed out after {self.poll_timeout_s}s"
            )

        # Fetch result JSONL (without sending Paddle bearer header to signed object storage URL)
        jsonl_resp = None
        for attempt in range(self.max_retries):
            try:
                jsonl_resp = self._dl_client.get(jsonl_url)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt >= self.max_retries - 1:
                    raise
                self._sleep_backoff(attempt)
                continue
            if jsonl_resp.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries - 1:
                self._sleep_backoff(attempt, jsonl_resp.headers.get("Retry-After"))
                continue
            jsonl_resp.raise_for_status()
            break
        assert jsonl_resp is not None

        latency = round(time.perf_counter() - t0, 3)
        first_line = json.loads(jsonl_resp.text.strip().splitlines()[0])
        res0 = first_line["result"]["layoutParsingResults"][0]
        md_text = str((res0.get("markdown") or {}).get("text") or "")
        raw_blocks = (res0.get("prunedResult") or {}).get("parsing_res_list") or []
        blocks = _normalize_blocks(raw_blocks)
        table_blocks = [b for b in blocks if b.get("block_label") == "table"]
        img_size: list[int] | None = None
        try:
            from PIL import Image

            with Image.open(image_path) as im:
                img_size = [int(im.size[0]), int(im.size[1])]
        except (OSError, ValueError):
            img_size = None

        result = PaddlePageResult(
            blocks=blocks,
            table_blocks=table_blocks,
            markdown_text=md_text,
            latency_s=latency,
            raw_result=first_line,
            model=self.model,
            image_path=str(image_path),
            image_size=img_size,
            from_cache=False,
        )
        if sidecar_path is not None:
            save_paddle_sidecar(result, sidecar_path)
        return result
