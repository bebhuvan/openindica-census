"""Layout-aware cropping, multi-band stitching, 2D column-row tiling, and gutter recovery crops."""

from __future__ import annotations

import hashlib
import io
import itertools
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
from PIL import Image, ImageFilter

from openindica_census.stitch import (
    _align_anchors_dp,
    _align_segment_rows,
    merge_band_tables,
    normalize_row_label,
)

_ANCHOR_ROW_TYPES = frozenset({"subtotal", "total", "grand_total"})


@dataclass
class CropSpec:
    """Provenance specification for a derived image crop or stitched tile."""

    crop_id: str
    kind: str
    parent_image_path: str
    parent_image_sha256: str
    crop_image_path: str
    crop_image_sha256: str
    box_px: tuple[int, int, int, int]  # (x, y, w, h)
    box_norm: tuple[float, float, float, float]  # (x, y, w, h)
    scale_factor: float = 1.0
    preprocessing: list[str] = field(default_factory=list)
    header_stitched: bool = False
    label_strip_stitched: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize crop provenance matching Layer 2 PROVENANCE schema."""
        return {
            "crop_id": self.crop_id,
            "kind": self.kind,
            "parent_image_sha256": self.parent_image_sha256,
            "crop_image_path": self.crop_image_path,
            "crop_image_sha256": self.crop_image_sha256,
            "box_px": list(self.box_px),
            "box_norm": [round(float(v), 6) for v in self.box_norm],
            "scale_factor": self.scale_factor,
            "preprocessing": list(self.preprocessing),
            "header_stitched": self.header_stitched,
            "label_strip_stitched": self.label_strip_stitched,
        }


class TableLayout(NamedTuple):
    """Detected table geometry: `(table_box_px, header_bottom_y, label_right_x, vertical_rule_xs)`."""

    table_box_px: tuple[int, int, int, int]  # (x, y, w, h)
    header_bottom_y: int
    label_right_x: int
    vertical_rule_xs: list[int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_box_px": list(self.table_box_px),
            "header_bottom_y": self.header_bottom_y,
            "label_right_x": self.label_right_x,
            "vertical_rule_xs": list(self.vertical_rule_xs),
        }


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _pil_sha256(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return hashlib.sha256(buf.getvalue()).hexdigest()


def _apply_upscale_and_sharpen(
    img: Image.Image,
    upscale: float,
    sharpen: bool,
) -> tuple[Image.Image, list[str]]:
    work = img.convert("RGB")
    prep: list[str] = []
    if upscale != 1.0:
        new_size = (max(1, round(work.width * upscale)), max(1, round(work.height * upscale)))
        work = work.resize(new_size, Image.Resampling.LANCZOS)
        prep.append(f"upscale_{upscale:g}x")
    if sharpen:
        work = work.filter(ImageFilter.UnsharpMask(radius=1.0, percent=120, threshold=2))
        prep.append("unsharp_mask")
    return work, prep


def _save_or_hash_crop(
    img: Image.Image,
    out_dir: Path | None,
    crop_id: str,
) -> tuple[str, str]:
    if out_dir is None:
        return "", _pil_sha256(img)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", crop_id)
    out_path = out_dir / f"{safe_id}.png"
    img.save(out_path, format="PNG")
    return str(out_path), _file_sha256(out_path)


def _group_indices(indices: np.ndarray, merge_dist: int) -> list[int]:
    if indices.size == 0:
        return []
    groups: list[list[int]] = []
    for idx in indices:
        val = int(idx)
        if not groups or val > groups[-1][-1] + merge_dist:
            groups.append([val])
        else:
            groups[-1].append(val)
    return [round(sum(g) / len(g)) for g in groups]


def _detect_horizontal_rules(
    dark: np.ndarray,
    x0: int,
    x1: int,
    y0: int = 0,
    y1: int | None = None,
) -> list[int]:
    """Detect skew-tolerant horizontal rules inside `[x0:x1, y0:y1]`."""
    h, w = dark.shape
    y1 = h if y1 is None else min(h, y1)
    x0 = max(0, x0)
    x1 = min(w, x1)
    if x1 - x0 < 24 or y1 - y0 < 10:
        return []

    sub = dark[y0:y1, x0:x1]
    sub_h, sub_w = sub.shape
    n_strips = 8
    sw = max(4, sub_w // n_strips)
    spread_w = max(5, round(0.0067 * h) | 1)
    spread_kernel = np.ones(spread_w, dtype=np.int32)
    strip_hits = np.zeros(sub_h, dtype=np.int32)

    for k in range(n_strips):
        sx0 = k * sw
        sx1 = sub_w if k == n_strips - 1 else min(sub_w, sx0 + sw)
        if sx1 <= sx0:
            continue
        rm = sub[:, sx0:sx1].mean(axis=1)
        pooled = np.maximum.reduce(
            [np.roll(rm, d) for d in (-2, -1, 0, 1, 2)]
        )
        hit = (pooled > 0.55).astype(np.int32)
        spread = np.convolve(hit, spread_kernel, mode="same") > 0
        strip_hits += spread.astype(np.int32)

    min_agree = 5
    ys = np.where(strip_hits >= min_agree)[0]
    merge_dist = max(4, round(0.004 * h))
    return [y0 + cy for cy in _group_indices(ys, merge_dist)]


def _detect_vertical_rules_and_gutters(
    dark: np.ndarray,
    tx: int,
    ty: int,
    tw: int,
    th: int,
    hdr_y: int,
) -> tuple[list[int], list[int]]:
    """Detect printed vertical rules and whitespace column gutters inside table body."""
    h, w = dark.shape
    y0 = min(h - 4, max(ty, hdr_y + max(4, round(0.005 * h))))
    y1 = min(h, ty + th)
    if y1 - y0 < 16 or tw < 24:
        return [], []

    x0 = max(0, tx)
    x1 = min(w, tx + tw)
    body = dark[y0:y1, x0:x1]
    body_h, body_w = body.shape

    # Printed vertical rules (solid or dashed lines spanning >= 4 of 6 vertical strips)
    n_v = 6
    sh = max(4, body_h // n_v)
    spread_w = max(5, round(0.0045 * w) | 1)
    spread_kernel = np.ones(spread_w, dtype=np.int32)
    bg_w = max(9, round(0.011 * w) | 1)
    bg_kernel = np.ones(bg_w, dtype=np.float32) / float(bg_w)
    v_hits = np.zeros(body_w, dtype=np.int32)

    for k in range(n_v):
        sy0 = k * sh
        sy1 = body_h if k == n_v - 1 else min(body_h, sy0 + sh)
        if sy1 <= sy0:
            continue
        cm = body[sy0:sy1, :].mean(axis=0)
        pooled = np.maximum.reduce([np.roll(cm, d) for d in (-2, -1, 0, 1, 2)])
        bg = np.convolve(cm, bg_kernel, mode="same")
        is_rule = ((pooled > 0.45) & (pooled - bg > 0.12)) | (
            (pooled > 0.22) & (bg < 0.14) & (pooled > 2.2 * bg + 0.12)
        )
        spread = np.convolve(is_rule.astype(np.int32), spread_kernel, mode="same") > 0
        v_hits += spread.astype(np.int32)

    merge_dist = max(4, round(0.005 * w))
    v_xs = _group_indices(np.where(v_hits >= 4)[0], merge_dist)
    v_rules = [x0 + vx for vx in v_xs if round(0.015 * tw) < vx < tw - round(0.015 * tw)]

    # Whitespace column gutters (for rule-less tables such as 1941/1951)
    col_ink = body.mean(axis=0)
    smooth_w = max(3, round(0.003 * w) | 1)
    col_smooth = np.convolve(col_ink, np.ones(smooth_w) / float(smooth_w), mode="same")
    white_xs = np.where(col_smooth < 0.015)[0]
    min_gutter_w = max(3, round(0.005 * w))
    gutters: list[int] = []
    if white_xs.size > 0:
        cur: list[int] = []
        for idx in white_xs:
            val = int(idx)
            if not cur or val > cur[-1] + 2:
                if len(cur) >= min_gutter_w and round(0.04 * tw) < cur[0] and cur[-1] < tw - round(0.04 * tw):
                    gutters.append(x0 + round(sum(cur) / len(cur)))
                cur = [val]
            else:
                cur.append(val)
        if len(cur) >= min_gutter_w and round(0.04 * tw) < cur[0] and cur[-1] < tw - round(0.04 * tw):
            gutters.append(x0 + round(sum(cur) / len(cur)))

    return v_rules, gutters


def _infer_label_right_x(
    bounds: list[int],
    tx: int,
    tw: int,
    w: int,
) -> int:
    """Distinguish verso/single tables (wide left row-label column -> label_right_x > 0)
    from recto tables (uniform narrow data columns -> label_right_x == 0).
    """
    if len(bounds) < 2:
        return 0

    right_half = [x for x in bounds if tx + 0.42 * tw <= x <= tx + 0.96 * tw]
    min_col_w = max(8, round(0.025 * tw))
    if len(right_half) >= 2:
        raw_gaps = [b - a for a, b in itertools.pairwise(right_half) if b > a]
    else:
        raw_gaps = [b - a for a, b in itertools.pairwise(bounds) if b > a]
    gaps = [g for g in raw_gaps if g >= min_col_w] or raw_gaps
    if not gaps:
        return 0

    data_med = float(np.median(gaps))
    if data_med <= 0:
        return 0

    # Walk leftward from right-of-center until hitting a wide label column (> 1.85x data_med)
    ordered = [tx, *sorted(x for x in bounds if tx + 5 < x < tx + tw - 5)]
    mid_idx = 0
    for idx, x in enumerate(ordered):
        if x >= tx + 0.48 * tw:
            mid_idx = idx
            break
    if mid_idx == 0:
        mid_idx = len(ordered) - 1

    label_x = 0
    for idx in range(mid_idx, 0, -1):
        span = ordered[idx] - ordered[idx - 1]
        if span > 1.85 * data_med:
            candidate = ordered[idx]
            # If the table has narrow dotted-leader white gaps immediately right of the wide gap
            # (e.g. 1951 dotted leaders), advance past sub-0.70*data_med gaps to the data start.
            j = idx
            while j + 1 < len(ordered) and (ordered[j + 1] - ordered[j]) < 0.70 * data_med:
                j += 1
            if j > idx and j + 1 < len(ordered) and (ordered[j + 1] - ordered[j]) >= 0.75 * data_med:
                candidate = ordered[j]
            if candidate <= tx + 0.58 * tw and (candidate - tx) >= max(round(0.14 * tw), round(1.8 * data_med)):
                label_x = candidate
            break

    # Sanity guard: if label_x falls too close to left edge with small total span, treat as 0
    if label_x > 0 and (label_x - tx) < 0.12 * w:
        return 0
    return label_x


def _resolve_paddle_scale(
    paddle_blocks: list[dict[str, Any]],
    w: int,
    h: int,
    image_path: Path | None = None,
    paddle_image_size: tuple[int, int] | None = None,
) -> tuple[float, float]:
    """Resolve pixel scale factor mapping `paddle_blocks` onto target `(w, h)` image."""
    if paddle_image_size and paddle_image_size[0] > 0 and paddle_image_size[1] > 0:
        return w / paddle_image_size[0], h / paddle_image_size[1]

    all_boxes: list[tuple[float, float, float, float]] = []
    for blk in paddle_blocks:
        bb = blk.get("block_bbox")
        if isinstance(bb, (list, tuple)) and len(bb) == 4:
            with_vals = [float(v) for v in bb]
            all_boxes.append((with_vals[0], with_vals[1], with_vals[2], with_vals[3]))

    if not all_boxes:
        return 1.0, 1.0
    max_coord = max(max(b) for b in all_boxes)
    if max_coord <= 1.0:
        return float(w), float(h)

    if image_path is not None:
        base_stem = re.sub(r"_w\d+$", "", image_path.stem)
        if base_stem != image_path.stem:
            sib = image_path.with_name(f"{base_stem}{image_path.suffix}")
            if sib.is_file():
                try:
                    with Image.open(sib) as sim:
                        sw, sh = sim.size
                    if sw > 0 and sh > 0 and (sw, sh) != (w, h):
                        max_x = max(b[2] for b in all_boxes)
                        max_y = max(b[3] for b in all_boxes)
                        if max_x <= sw * 1.05 and max_y <= sh * 1.05:
                            return w / sw, h / sh
                except OSError:
                    pass
    return 1.0, 1.0


def _extract_paddle_table_box(
    paddle_blocks: list[dict[str, Any]] | None,
    w: int,
    h: int,
    *,
    image_path: Path | None = None,
    paddle_image_size: tuple[int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    if not paddle_blocks:
        return None
    sx, sy = _resolve_paddle_scale(
        paddle_blocks, w, h, image_path=image_path, paddle_image_size=paddle_image_size
    )
    boxes: list[tuple[int, int, int, int]] = []
    for blk in paddle_blocks:
        if blk.get("block_label") != "table":
            continue
        bb = blk.get("block_bbox")
        if not bb or len(bb) != 4:
            continue
        x1, y1, x2, y2 = [float(v) for v in bb]
        x1, x2 = x1 * sx, x2 * sx
        y1, y2 = y1 * sy, y2 * sy
        ix1, iy1 = max(0, round(x1)), max(0, round(y1))
        ix2, iy2 = min(w, round(x2)), min(h, round(y2))
        if ix2 > ix1 + 20 and iy2 > iy1 + 20:
            boxes.append((ix1, iy1, ix2, iy2))
    if not boxes:
        return None
    pad_x = max(4, round(0.004 * w))
    pad_y = max(4, round(0.003 * h))
    ux1 = max(0, min(b[0] for b in boxes) - pad_x)
    uy1 = max(0, min(b[1] for b in boxes) - pad_y)
    ux2 = min(w, max(b[2] for b in boxes) + pad_x)
    uy2 = min(h, max(b[3] for b in boxes) + pad_y)
    return (ux1, uy1, ux2 - ux1, uy2 - uy1)


def detect_table_layout(
    image_path: Path | str,
    paddle_blocks: list[dict[str, Any]] | None = None,
    *,
    paddle_image_size: tuple[int, int] | None = None,
) -> TableLayout:
    """Detect `(table_box_px, header_bottom_y, label_right_x, vertical_rule_xs)`.

    Uses `paddle_blocks` (`block_label == "table"` with `block_bbox`) when provided and falls
    back to skew-tolerant luminance horizontal/vertical rule and whitespace-gutter projection.
    `table_box_px` uses `(x, y, w, h)` pixel coordinates.
    """
    path = Path(image_path)
    with Image.open(path) as im:
        arr = np.asarray(im.convert("L"))
    h, w = arr.shape
    dark = arr < 150

    paddle_box = _extract_paddle_table_box(
        paddle_blocks,
        w,
        h,
        image_path=path,
        paddle_image_size=paddle_image_size,
    )
    if paddle_box is not None:
        tx, ty, tw, th = paddle_box
        h_rules = _detect_horizontal_rules(dark, tx + round(0.03 * tw), tx + tw - round(0.03 * tw), ty, ty + th)
    else:
        h_rules = _detect_horizontal_rules(dark, round(0.06 * w), round(0.94 * w), 0, h)
        top_cands = [y for y in h_rules if round(0.03 * h) <= y <= round(0.45 * h)]
        bot_cands = [y for y in h_rules if y >= round(0.60 * h)]

        if top_cands:
            ty = max(0, top_cands[0] - max(4, round(0.005 * h)))
        else:
            row_ink = dark[:, round(0.08 * w) : round(0.92 * w)].mean(axis=1)
            active_rows = np.where(row_ink > 0.01)[0]
            ty = int(active_rows[0]) if active_rows.size else 0

        if bot_cands:
            y_end = min(h, bot_cands[-1] + max(6, round(0.006 * h)))
        else:
            # Find lowest substantial content row excluding bottom Google watermark / folio (< 0.94*h)
            row_ink = dark[: round(0.94 * h), round(0.08 * w) : round(0.92 * w)].mean(axis=1)
            active_rows = np.where(row_ink > 0.012)[0]
            y_end = min(h, int(active_rows[-1]) + max(8, round(0.01 * h))) if active_rows.size else h

        if y_end <= ty + max(20, round(0.05 * h)):
            ty, y_end = 0, h

        # Horizontal bounds from ink density inside [ty : y_end]
        col_ink = dark[ty:y_end, :].mean(axis=0)
        active_cols = np.where(col_ink > 0.01)[0]
        if active_cols.size:
            pad_x = max(8, round(0.012 * w))
            tx = max(0, int(active_cols[0]) - pad_x)
            x_end = min(w, int(active_cols[-1]) + pad_x)
        else:
            tx, x_end = 0, w
        tw = max(1, x_end - tx)
        th = max(1, y_end - ty)

    # Locate header_bottom_y inside upper portion of table_box_px, making sure multi-tier leaf
    # headers (Persons/Males/Females) and printed column-number rows (1 | 2 | 3) are NOT clipped.
    hdr_max_y = ty + min(round(0.45 * th), round(0.38 * h))
    top_rules = [y for y in h_rules if ty <= y <= hdr_max_y]
    body_rules = [y for y in h_rules if hdr_max_y < y < ty + round(0.92 * th)]
    min_hdr_gap = max(24, round(0.045 * h))
    colnum_min = max(10, round(0.012 * h))
    colnum_max = max(32, round(0.055 * h))

    def _advance_past_sparse_leaf_band(anchor_y: int) -> int:
        probe_end = min(ty + th, anchor_y + max(34, round(0.055 * h)))
        if probe_end <= anchor_y + 12:
            return anchor_y
        rm = dark[anchor_y + 6 : probe_end, tx : tx + tw].mean(axis=1)
        white_gaps = np.where(rm < 0.008)[0]
        dense_rows = np.where(rm > 0.035)[0]
        if white_gaps.size and dense_rows.size:
            last_white = [int(g) for g in white_gaps if g < dense_rows[-1]]
            if last_white:
                return anchor_y + 6 + last_white[-1]
        return anchor_y

    hdr_y = min(ty + round(0.24 * th), hdr_max_y)
    if len(top_rules) >= 2:
        # If the table body is unruled horizontally (typical archival census layout where only
        # header tiers & totals carry horizontal rules), every horizontal rule inside hdr_max_y
        # belongs to the multi-level header (spanner -> leaf P/M/F -> column numbers).
        if len(body_rules) <= 4:
            hdr_y = _advance_past_sparse_leaf_band(top_rules[-1])
        else:
            found_gap = False
            for i in range(len(top_rules) - 1):
                if top_rules[i + 1] - top_rules[i] >= min_hdr_gap:
                    cur_y = top_rules[i + 1]
                    j = i + 2
                    while j < len(top_rules) and colnum_min <= (top_rules[j] - cur_y) <= colnum_max:
                        cur_y = top_rules[j]
                        j += 1
                    hdr_y = cur_y
                    found_gap = True
                    break
            if not found_gap:
                hdr_y = top_rules[-1]
    elif len(top_rules) == 1:
        # Handle tables with a single rule above P/M/F + col numbers (e.g. 1941 style)
        hdr_y = _advance_past_sparse_leaf_band(top_rules[0])

    hdr_y = max(ty + min(20, th // 4), min(hdr_y, ty + th - 10))

    v_rules, gutters = _detect_vertical_rules_and_gutters(dark, tx, ty, tw, th, hdr_y)
    col_bounds = v_rules if len(v_rules) >= 3 else gutters
    label_right_x = _infer_label_right_x(col_bounds, tx, tw, w)

    return TableLayout(
        table_box_px=(tx, ty, tw, th),
        header_bottom_y=hdr_y,
        label_right_x=label_right_x,
        vertical_rule_xs=col_bounds,
    )


def make_header_stitched_bands(
    image_path: Path | str,
    n_bands: int = 2,
    paddle_blocks: list[dict[str, Any]] | None = None,
    overlap_frac: float = 0.04,
    upscale: float = 1.0,
    sharpen: bool = False,
    out_dir: Path | None = None,
    crop_id_prefix: str | None = None,
) -> list[tuple[Image.Image, CropSpec]]:
    """Split a dense page into `n_bands` (2 or 3) overlapping horizontal bands with stitched header.

    Uses `detect_table_layout` to preserve the full column header on every lower band and returns
    `[(band_image, CropSpec), ...]`.
    """
    if n_bands < 2:
        raise ValueError(f"n_bands must be >= 2, got {n_bands}")

    path = Path(image_path)
    parent_sha = _file_sha256(path)
    layout = detect_table_layout(path, paddle_blocks=paddle_blocks)
    tx, ty, tw, th = layout.table_box_px
    hdr_y = layout.header_bottom_y

    with Image.open(path) as im:
        img = im.convert("RGB")
        w, h = img.size

    is_inset = ty > round(0.32 * h)
    hdr_top = max(0, ty - round(0.02 * h)) if is_inset else 0
    x_left = max(0, tx - round(0.01 * w)) if is_inset else 0
    x_right = min(w, tx + tw + round(0.01 * w)) if is_inset else w
    body_start = min(h - 1, max(hdr_top + 1, hdr_y))
    body_end = min(h, ty + th + round(0.02 * h)) if is_inset else h
    if body_end <= body_start + 10:
        body_end = h

    body_h = body_end - body_start
    ov_px = max(8, round(h * overlap_frac))
    hdr_strip = img.crop((x_left, hdr_top, x_right, body_start))
    prefix = crop_id_prefix or path.stem

    results: list[tuple[Image.Image, CropSpec]] = []
    for b in range(n_bands):
        slice_y0 = body_start + round(body_h * (b / n_bands))
        slice_y1 = body_start + round(body_h * ((b + 1) / n_bands))

        if b == 0:
            crop_y0 = hdr_top
            crop_y1 = min(body_end, slice_y1 + ov_px)
            band_img = img.crop((x_left, crop_y0, x_right, crop_y1))
            header_stitched = False
            box_px = (x_left, crop_y0, x_right - x_left, crop_y1 - crop_y0)
        else:
            crop_y0 = max(body_start, slice_y0 - ov_px)
            crop_y1 = body_end if b == n_bands - 1 else min(body_end, slice_y1 + ov_px)
            body_slice = img.crop((x_left, crop_y0, x_right, crop_y1))
            band_img = Image.new(
                "RGB",
                (x_right - x_left, hdr_strip.height + body_slice.height),
                (255, 255, 255),
            )
            band_img.paste(hdr_strip, (0, 0))
            band_img.paste(body_slice, (0, hdr_strip.height))
            header_stitched = True
            box_px = (x_left, crop_y0, x_right - x_left, crop_y1 - crop_y0)

        work, prep = _apply_upscale_and_sharpen(band_img, upscale=upscale, sharpen=sharpen)
        crop_id = f"{prefix}__band_{b}of{n_bands}"
        crop_path, crop_sha = _save_or_hash_crop(work, out_dir=out_dir, crop_id=crop_id)
        bx, by, bw, bh = box_px
        spec = CropSpec(
            crop_id=crop_id,
            kind="band",
            parent_image_path=str(path),
            parent_image_sha256=parent_sha,
            crop_image_path=crop_path,
            crop_image_sha256=crop_sha,
            box_px=box_px,
            box_norm=(bx / w, by / h, bw / w, bh / h),
            scale_factor=upscale,
            preprocessing=prep,
            header_stitched=header_stitched,
            label_strip_stitched=False,
        )
        results.append((work, spec))

    return results


def _choose_column_split_xs(
    dark: np.ndarray,
    data_x0: int,
    data_x1: int,
    ty: int,
    hdr_y: int,
    v_rules: list[int],
    n_col_groups: int,
) -> list[int]:
    """Choose `n_col_groups - 1` vertical split x-coordinates aligned with column rules/gutters."""
    if n_col_groups <= 1:
        return []
    h = dark.shape[0]
    span = data_x1 - data_x0
    min_margin = max(20, round(0.08 * span))
    inner = [x for x in sorted(set(v_rules)) if data_x0 + min_margin < x < data_x1 - min_margin]

    hdr_sub = dark[max(0, ty + max(2, round(0.002 * h))) : max(1, hdr_y), :]
    hdr_h = hdr_sub.shape[0]
    super_y0 = max(0, round(0.04 * hdr_h))
    super_y1 = max(super_y0 + 8, round(0.30 * hdr_h))
    tol_half = max(10, round(0.005 * dark.shape[1]))
    splits: list[int] = []
    prev_x = data_x0

    for g in range(1, n_col_groups):
        target = data_x0 + round(span * (g / n_col_groups))
        tol_win = round(0.24 * span)
        cands = [x for x in inner if prev_x + min_margin // 2 < x and abs(x - target) <= tol_win]
        if not cands:
            cands = [x for x in inner if x > prev_x + min_margin // 2]

        if cands:
            # Prefer boundaries aligned with full-height superheader rules traversing the
            # upper superheader band (y ~ 4%..30% of header) so groups aren't split mid-word.
            def _split_cost(
                cx: int,
                tgt: int = target,
                sy0: int = super_y0,
                sy1: int = super_y1,
                thalf: int = tol_half,
            ) -> float:
                dist_norm = abs(cx - tgt) / max(1.0, float(span))
                x_lo = max(0, cx - thalf)
                x_hi = min(dark.shape[1], cx + thalf + 1)
                if hdr_sub.size and sy1 > sy0:
                    super_band = hdr_sub[sy0:sy1, x_lo:x_hi]
                    has_super_rule = float(super_band.mean(axis=0).max()) > 0.65
                    hdr_bonus = -0.35 if has_super_rule else 0.0
                    narrow = hdr_sub[sy0:sy1, max(0, cx - 3) : min(dark.shape[1], cx + 4)]
                    cross_pen = 0.35 * float(narrow.mean()) if not has_super_rule else 0.0
                else:
                    hdr_bonus = 0.0
                    cross_pen = 0.0
                return dist_norm + cross_pen + hdr_bonus

            best_x = min(cands, key=_split_cost)
        else:
            # Fallback: find cleanest whitespace valley near target
            lo = max(prev_x + 10, target - round(0.10 * span))
            hi = min(data_x1 - 10, target + round(0.10 * span))
            if hi > lo:
                body_ink = dark[hdr_y : dark.shape[0], lo:hi].mean(axis=0)
                best_x = lo + int(np.argmin(body_ink))
            else:
                best_x = target

        splits.append(best_x)
        prev_x = best_x

    return splits


def make_col_row_tiles(
    image_path: Path | str,
    paddle_blocks: list[dict[str, Any]] | None = None,
    n_col_groups: int = 2,
    n_row_bands: int = 2,
    overlap_frac: float = 0.04,
    upscale: float | None = None,
    sharpen: bool = False,
    out_dir: Path | None = None,
    crop_id_prefix: str | None = None,
) -> list[tuple[Image.Image, CropSpec]]:
    """Tile a wide dense table (`cols >= 24`) into `(n_row_bands x n_col_groups)` clean crops.

    Slices columns strictly along detected vertical rules/gutters (never mid-digit), stitches
    the column-group header strip onto lower row bands AND stitches the left row-label strip
    (when `label_right_x > 0`) onto right column groups, upscaling narrow tiles if beneficial.
    Returns row-major `[(tile_image, CropSpec), ...]` ordered `(r=0..n_row_bands-1, c=0..n_col_groups-1)`.
    """
    if n_col_groups < 1 or n_row_bands < 1:
        raise ValueError("n_col_groups and n_row_bands must be >= 1")

    path = Path(image_path)
    parent_sha = _file_sha256(path)
    layout = detect_table_layout(path, paddle_blocks=paddle_blocks)
    tx, ty, tw, th = layout.table_box_px
    hdr_y = layout.header_bottom_y
    label_x = layout.label_right_x

    with Image.open(path) as im:
        rgb = im.convert("RGB")
        gray = np.asarray(im.convert("L"))
    w, h = rgb.size
    dark = gray < 150

    is_inset = ty > round(0.32 * h)
    hdr_top = max(0, ty - round(0.02 * h)) if is_inset else max(0, ty - round(0.04 * h))
    x_left = max(0, tx - round(0.01 * w)) if is_inset else 0
    x_right = min(w, tx + tw + round(0.01 * w)) if is_inset else w
    body_start = min(h - 1, max(hdr_top + 1, hdr_y))
    body_end = min(h, ty + th + round(0.015 * h))
    if body_end <= body_start + 10:
        body_end = h

    data_x0 = label_x if label_x > 0 else x_left
    split_xs = _choose_column_split_xs(
        dark=dark,
        data_x0=data_x0,
        data_x1=x_right,
        ty=ty,
        hdr_y=body_start,
        v_rules=layout.vertical_rule_xs,
        n_col_groups=n_col_groups,
    )

    col_ranges: list[tuple[int, int]] = []
    edges = [data_x0, *split_xs, x_right]
    pad_rule = max(2, round(0.0015 * w))
    for c_idx in range(n_col_groups):
        cx0 = x_left if (c_idx == 0 and label_x > 0) else max(x_left, edges[c_idx] - pad_rule)
        cx1 = min(x_right, edges[c_idx + 1] + pad_rule)
        col_ranges.append((cx0, cx1))

    body_h = body_end - body_start
    ov_px = max(8, round(h * overlap_frac))
    prefix = crop_id_prefix or path.stem
    results: list[tuple[Image.Image, CropSpec]] = []

    for r_idx in range(n_row_bands):
        slice_y0 = body_start + round(body_h * (r_idx / n_row_bands))
        slice_y1 = body_start + round(body_h * ((r_idx + 1) / n_row_bands))
        ry0 = body_start if r_idx == 0 else max(body_start, slice_y0 - ov_px)
        ry1 = body_end if r_idx == n_row_bands - 1 else min(body_end, slice_y1 + ov_px)
        header_stitched = r_idx > 0

        for c_idx, (cx0, cx1) in enumerate(col_ranges):
            needs_label_strip = label_x > 0 and c_idx > 0
            label_w = (label_x - x_left + pad_rule) if needs_label_strip else 0

            hdr_h = body_start - hdr_top
            body_band_h = ry1 - ry0
            col_w = cx1 - cx0

            if not header_stitched and not needs_label_strip:
                tile = rgb.crop((cx0, hdr_top, cx1, ry1))
                box_px = (cx0, hdr_top, col_w, ry1 - hdr_top)
            else:
                tile_w = label_w + col_w
                tile_h = hdr_h + body_band_h
                tile = Image.new("RGB", (tile_w, tile_h), (255, 255, 255))

                # Column-group header (always placed at top-right or full-top)
                col_hdr = rgb.crop((cx0, hdr_top, cx1, body_start))
                col_body = rgb.crop((cx0, ry0, cx1, ry1))
                tile.paste(col_hdr, (label_w, 0))
                tile.paste(col_body, (label_w, hdr_h))

                if needs_label_strip:
                    lbl_end = min(w, label_x + pad_rule)
                    lbl_hdr = rgb.crop((x_left, hdr_top, lbl_end, body_start))
                    lbl_body = rgb.crop((x_left, ry0, lbl_end, ry1))
                    tile.paste(lbl_hdr, (0, 0))
                    tile.paste(lbl_body, (0, hdr_h))

                box_px = (cx0, ry0, col_w, body_band_h)

            eff_scale = (
                upscale
                if upscale is not None
                else (min(2.0, round(1500.0 / max(1, tile.width), 2)) if tile.width < 1200 else 1.0)
            )
            work, prep = _apply_upscale_and_sharpen(tile, upscale=eff_scale, sharpen=sharpen)
            crop_id = f"{prefix}__tile_r{r_idx}_c{c_idx}"
            crop_path, crop_sha = _save_or_hash_crop(work, out_dir=out_dir, crop_id=crop_id)
            bx, by, bw, bh = box_px
            spec = CropSpec(
                crop_id=crop_id,
                kind="col_row_tile",
                parent_image_path=str(path),
                parent_image_sha256=parent_sha,
                crop_image_path=crop_path,
                crop_image_sha256=crop_sha,
                box_px=box_px,
                box_norm=(bx / w, by / h, bw / w, bh / h),
                scale_factor=eff_scale,
                preprocessing=prep,
                header_stitched=header_stitched,
                label_strip_stitched=needs_label_strip,
            )
            results.append((work, spec))

    return results


def _normalize_tile_grid(
    tile_results: dict[tuple[int, int], dict[str, Any]] | list[dict[str, Any]] | list[list[dict[str, Any]]],
    n_row_bands: int,
    n_col_groups: int,
) -> list[list[dict[str, Any]]]:
    if isinstance(tile_results, dict):
        return [
            [dict(tile_results.get((r, c)) or {}) for c in range(n_col_groups)]
            for r in range(n_row_bands)
        ]
    if tile_results and isinstance(tile_results[0], list):
        grid: list[list[dict[str, Any]]] = []
        for r in range(n_row_bands):
            row_list = tile_results[r] if r < len(tile_results) else []
            grid.append(
                [dict(row_list[c]) if c < len(row_list) else {} for c in range(n_col_groups)]  # type: ignore[index]
            )
        return grid
    flat = list(tile_results)
    expected = n_row_bands * n_col_groups
    if len(flat) != expected:
        raise ValueError(
            f"Expected {expected} flat tile_results for {n_row_bands}x{n_col_groups}, got {len(flat)}"
        )
    return [
        [dict(flat[r * n_col_groups + c]) for c in range(n_col_groups)]  # type: ignore[arg-type]
        for r in range(n_row_bands)
    ]


def _align_horizontal_tile_pair(
    left_tbl: dict[str, Any],
    right_tbl: dict[str, Any],
    warnings: list[str],
    band_idx: int,
    col_idx: int,
) -> dict[str, Any]:
    """Horizontally concatenate two column-group extractions from the same row band."""
    l_cols = left_tbl.get("columns") or []
    r_cols = right_tbl.get("columns") or []
    l_rows = left_tbl.get("rows") or []
    r_rows = right_tbl.get("rows") or []

    merged_cols: list[dict[str, Any]] = []
    for i, lc in enumerate(l_cols):
        merged_cols.append(
            {
                "col_index": i,
                "printed_col_num": lc.get("printed_col_num", ""),
                "header_path": list(lc.get("header_path") or []),
            }
        )
    offset = len(merged_cols)
    for i, rc in enumerate(r_cols):
        merged_cols.append(
            {
                "col_index": offset + i,
                "printed_col_num": rc.get("printed_col_num", ""),
                "header_path": list(rc.get("header_path") or []),
            }
        )

    l_data = [r for r in l_rows if r.get("row_type") != "section_header"]
    r_data = [r for r in r_rows if r.get("row_type") != "section_header"]

    if len(l_data) == len(r_data):
        aligned_r: list[dict[str, Any] | None] = list(r_data)
    else:
        warnings.append(
            f"Tile band {band_idx} col_group {col_idx} row-count mismatch ({len(l_data)} vs {len(r_data)})."
        )
        l_anc = [i for i, r in enumerate(l_data) if r.get("row_type") in _ANCHOR_ROW_TYPES]
        r_anc = [i for i, r in enumerate(r_data) if r.get("row_type") in _ANCHOR_ROW_TYPES]
        # If label strips are present on both halves, match also by normalized row labels
        if not l_anc and not r_anc:
            l_lbls = [normalize_row_label(r.get("row_label", "")) for r in l_data]
            r_lbls = [normalize_row_label(r.get("row_label", "")) for r in r_data]
            if any(l_lbls) and any(r_lbls):
                l_anc = [i for i, lb in enumerate(l_lbls) if lb]
                r_anc = [
                    j
                    for j, rb in enumerate(r_lbls)
                    if rb and rb in set(l_lbls)
                ]
        pairs = _align_anchors_dp(l_anc, r_anc, len(l_data), len(r_data), l_data, r_data)
        if not pairs:
            aligned_r = [r_data[i] if i < len(r_data) else None for i in range(len(l_data))]
        else:
            aligned_r = [None] * len(l_data)
            prev_l, prev_r = 0, 0
            for la, ra in pairs:
                seg = _align_segment_rows(l_data[prev_l:la], r_data[prev_r:ra], r_data[:prev_r])
                for off, rr in enumerate(seg):
                    aligned_r[prev_l + off] = rr
                aligned_r[la] = r_data[ra]
                prev_l, prev_r = la + 1, ra + 1
            tail = _align_segment_rows(l_data[prev_l:], r_data[prev_r:], r_data[:prev_r])
            for off, rr in enumerate(tail):
                aligned_r[prev_l + off] = rr

    merged_rows: list[dict[str, Any]] = []
    pos = 0
    for lr in l_rows:
        if lr.get("row_type") == "section_header":
            rc = dict(lr)
            rc["row_index"] = len(merged_rows)
            rc["cells"] = list(lr.get("cells") or [])
            merged_rows.append(rc)
            continue
        rr = aligned_r[pos] if pos < len(aligned_r) else None
        pos += 1
        l_cells = list(lr.get("cells") or [])
        r_cells = list(rr.get("cells") or []) if rr is not None else [""] * len(r_cols)
        l_healed = [int(c) for c in (lr.get("healed_cols") or [])]
        r_healed = [len(l_cols) + int(c) for c in ((rr or {}).get("healed_cols") or [])]
        merged_healed = sorted(set(l_healed + r_healed))
        row_out: dict[str, Any] = {
            "row_index": len(merged_rows),
            "row_type": lr.get("row_type", "data"),
            "group_path": list(lr.get("group_path") or []),
            "row_label": lr.get("row_label", ""),
            "cells": l_cells + r_cells,
        }
        if merged_healed:
            row_out["healed_cols"] = merged_healed
        merged_rows.append(row_out)

    out = dict(left_tbl)
    out["columns"] = merged_cols
    out["rows"] = merged_rows
    out["footnotes"] = list(
        dict.fromkeys(list(left_tbl.get("footnotes") or []) + list(right_tbl.get("footnotes") or []))
    )
    if left_tbl.get("source_scan_pages") or right_tbl.get("source_scan_pages"):
        out["source_scan_pages"] = list(
            dict.fromkeys(
                list(left_tbl.get("source_scan_pages") or [])
                + list(right_tbl.get("source_scan_pages") or [])
            )
        )
    return out


def merge_col_row_tiles(
    tile_results: dict[tuple[int, int], dict[str, Any]] | list[dict[str, Any]] | list[list[dict[str, Any]]],
    n_row_bands: int,
    n_col_groups: int,
) -> dict[str, Any]:
    """Reassemble `(row_band, col_group)` tile extractions horizontally and vertically.

    First joins column groups within each row band, then stitches row bands top-to-bottom via
    `merge_band_tables` (with overlap sequence alignment).
    """
    if n_row_bands < 1 or n_col_groups < 1:
        raise ValueError("n_row_bands and n_col_groups must be >= 1")

    grid = _normalize_tile_grid(tile_results, n_row_bands, n_col_groups)
    warnings: list[str] = []

    band_tables: list[dict[str, Any]] = []
    for r in range(n_row_bands):
        cur_band = grid[r][0]
        for c in range(1, n_col_groups):
            cur_band = _align_horizontal_tile_pair(
                cur_band,
                grid[r][c],
                warnings=warnings,
                band_idx=r,
                col_idx=c,
            )
        band_tables.append(cur_band)

    assembled = band_tables[0]
    for r in range(1, n_row_bands):
        assembled = merge_band_tables(assembled, band_tables[r])

    for i, col in enumerate(assembled.get("columns") or []):
        col["col_index"] = i
    for i, row in enumerate(assembled.get("rows") or []):
        row["row_index"] = i
    if warnings:
        assembled["tile_warnings"] = warnings
    return assembled


def _refine_body_vertical_span_from_paddle(
    paddle_blocks: list[dict[str, Any]] | None,
    body_start: int,
    body_end: int,
    img_h: int,
) -> tuple[int, int]:
    """Use Paddle layout block Y-anchors (`table` / body blocks) to trim bottom whitespace or bleed-through."""
    if not paddle_blocks:
        return body_start, body_end
    table_y1s: list[int] = []
    text_y0s: list[int] = []
    text_y1s: list[int] = []
    for blk in paddle_blocks:
        if not isinstance(blk, dict):
            continue
        bbox = blk.get("block_bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        try:
            _x0, y0, _x1, y1 = (round(float(v)) for v in bbox)
        except (TypeError, ValueError):
            continue
        lbl = str(blk.get("block_label") or "").lower()
        if lbl == "table" and y1 > body_start + 40:
            table_y1s.append(min(img_h, y1 + max(6, round(0.008 * img_h))))
        elif lbl not in {"header", "footer", "page_number", "number"} and y0 >= body_start - 12:
            text_y0s.append(y0)
            text_y1s.append(y1)
    if table_y1s:
        cand_end = max(table_y1s)
        if body_start + 40 < cand_end < body_end:
            body_end = cand_end
    elif text_y1s:
        cand_end = min(img_h, max(text_y1s) + max(8, round(0.01 * img_h)))
        if body_start + 40 < cand_end < body_end:
            body_end = cand_end
    if text_y0s:
        first_y0 = min(text_y0s)
        if body_start < first_y0 <= body_start + round(0.06 * img_h):
            body_start = max(body_start, first_y0 - 6)
    return body_start, body_end


def crop_row_band(
    image_path: Path | str,
    row_indices: list[int],
    total_rows: int,
    paddle_blocks: list[dict[str, Any]] | None = None,
    upscale: float = 2.0,
    sharpen: bool = True,
    *,
    col_indices: list[int] | None = None,
    total_cols: int | None = None,
    context_rows: int = 1,
    layout: TableLayout | None = None,
    out_dir: Path | None = None,
    crop_id_prefix: str | None = None,
) -> tuple[Image.Image, CropSpec]:
    """Create a surgical zoomed crop around `row_indices` with column header (and label strip if sliced)."""
    path = Path(image_path)
    parent_sha = _file_sha256(path)
    if layout is None:
        layout = detect_table_layout(path, paddle_blocks=paddle_blocks)
    tx, ty, tw, th = layout.table_box_px
    hdr_y = layout.header_bottom_y
    label_x = layout.label_right_x

    with Image.open(path) as im:
        rgb = im.convert("RGB")
    w, h = rgb.size

    hdr_top = max(0, ty - round(0.02 * h))
    body_start = min(h - 1, max(hdr_top + 1, hdr_y))
    body_end = min(h, ty + th + round(0.015 * h))
    if body_end <= body_start + 10:
        body_end = h
    body_start, body_end = _refine_body_vertical_span_from_paddle(
        paddle_blocks,
        body_start,
        body_end,
        h,
    )
    body_h = max(12, body_end - body_start)

    n_rows = max(1, total_rows)
    # Dense tall tables (>= 35 rows) have variable district/UA spacer heights; widen context to >= 3 rows
    eff_context = max(context_rows, 3) if n_rows >= 35 else max(0, context_rows)
    if row_indices:
        r_min = max(0, min(n_rows - 1, min(row_indices) - eff_context))
        r_max = max(0, min(n_rows - 1, max(row_indices) + eff_context))
    else:
        r_min, r_max = 0, n_rows - 1

    # Add generous vertical safety margin to tolerate variable row heights
    row_slot = body_h / n_rows
    pad_y = max(8 if n_rows >= 35 else 4, round((0.65 if n_rows >= 35 else 0.35) * row_slot))
    crop_y0 = max(body_start, round(body_start + r_min * row_slot) - pad_y)
    crop_y1 = min(body_end, round(body_start + (r_max + 1) * row_slot) + pad_y)
    if crop_y1 <= crop_y0:
        crop_y1 = min(body_end, crop_y0 + max(12, round(row_slot)))

    x_left = max(0, tx)
    x_right = min(w, tx + tw)
    data_x0 = label_x if label_x > 0 else x_left

    needs_label_strip = False
    col_x0, col_x1 = x_left, x_right
    if col_indices and total_cols and total_cols >= 15:
        c_min = max(0, min(col_indices) - 2)
        c_max = min(total_cols - 1, max(col_indices) + 2)
        col_slot = (x_right - data_x0) / total_cols
        col_x0 = max(data_x0, round(data_x0 + c_min * col_slot) - 6)
        col_x1 = min(x_right, round(data_x0 + (c_max + 1) * col_slot) + 6)
        if label_x > 0 and col_x0 > x_left:
            needs_label_strip = True

    hdr_h = body_start - hdr_top
    band_h = crop_y1 - crop_y0
    label_w = (label_x - x_left + 4) if needs_label_strip else 0

    composed = Image.new("RGB", (label_w + (col_x1 - col_x0), hdr_h + band_h), (255, 255, 255))
    composed.paste(rgb.crop((col_x0, hdr_top, col_x1, body_start)), (label_w, 0))
    composed.paste(rgb.crop((col_x0, crop_y0, col_x1, crop_y1)), (label_w, hdr_h))
    if needs_label_strip:
        lbl_end = min(w, label_x + 4)
        composed.paste(rgb.crop((x_left, hdr_top, lbl_end, body_start)), (0, 0))
        composed.paste(rgb.crop((x_left, crop_y0, lbl_end, crop_y1)), (0, hdr_h))

    work, prep = _apply_upscale_and_sharpen(composed, upscale=upscale, sharpen=sharpen)
    prefix = crop_id_prefix or path.stem
    r_tag = f"r{min(row_indices)}-{max(row_indices)}" if row_indices else "rall"
    crop_id = f"{prefix}__rowband_{r_tag}"
    crop_path, crop_sha = _save_or_hash_crop(work, out_dir=out_dir, crop_id=crop_id)

    box_px = (col_x0, crop_y0, col_x1 - col_x0, band_h)
    spec = CropSpec(
        crop_id=crop_id,
        kind="row_band",
        parent_image_path=str(path),
        parent_image_sha256=parent_sha,
        crop_image_path=crop_path,
        crop_image_sha256=crop_sha,
        box_px=box_px,
        box_norm=(box_px[0] / w, box_px[1] / h, box_px[2] / w, box_px[3] / h),
        scale_factor=upscale,
        preprocessing=prep,
        header_stitched=True,
        label_strip_stitched=needs_label_strip,
    )
    return work, spec


def crop_edge_gutter(
    image_path: Path | str,
    side: str = "left",
    frac: float = 0.22,
    upscale: float = 2.0,
    sharpen: bool = True,
    *,
    y_range: tuple[int, int] | None = None,
    out_dir: Path | None = None,
    crop_id_prefix: str | None = None,
) -> tuple[Image.Image, CropSpec]:
    """Create a zoomed inner-gutter crop (`side='left'|'right'`) to recover `[illegible]` edge columns."""
    if side not in ("left", "right"):
        raise ValueError(f"side must be 'left' or 'right', got {side!r}")
    if not (0.0 < frac <= 1.0):
        raise ValueError(f"frac must be in (0, 1], got {frac}")

    path = Path(image_path)
    parent_sha = _file_sha256(path)
    with Image.open(path) as im:
        rgb = im.convert("RGB")
    w, h = rgb.size

    crop_w = max(1, round(w * frac))
    x0 = 0 if side == "left" else max(0, w - crop_w)
    x1 = min(w, x0 + crop_w)
    if y_range is not None:
        y0 = max(0, min(h - 1, y_range[0]))
        y1 = max(y0 + 1, min(h, y_range[1]))
    else:
        y0, y1 = 0, h

    gutter_img = rgb.crop((x0, y0, x1, y1))
    work, prep = _apply_upscale_and_sharpen(gutter_img, upscale=upscale, sharpen=sharpen)

    prefix = crop_id_prefix or path.stem
    crop_id = f"{prefix}__gutter_{side}"
    crop_path, crop_sha = _save_or_hash_crop(work, out_dir=out_dir, crop_id=crop_id)
    box_px = (x0, y0, x1 - x0, y1 - y0)
    spec = CropSpec(
        crop_id=crop_id,
        kind="edge_gutter",
        parent_image_path=str(path),
        parent_image_sha256=parent_sha,
        crop_image_path=crop_path,
        crop_image_sha256=crop_sha,
        box_px=box_px,
        box_norm=(box_px[0] / w, box_px[1] / h, box_px[2] / w, box_px[3] / h),
        scale_factor=upscale,
        preprocessing=prep,
        header_stitched=False,
        label_strip_stitched=False,
    )
    return work, spec
