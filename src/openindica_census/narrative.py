"""Prose, front-matter, full-document Markdown, and HTML reader edition generators."""

from __future__ import annotations

import html as html_lib
from pathlib import Path
from typing import Any

from openindica_census.provenance import normalize_volume_meta


def _escape_md_cell(text: Any) -> str:
    s = str(text if text is not None else "").replace("\n", " ").strip()
    return s.replace("|", "\\|")


def _render_markdown_table(table: dict[str, Any]) -> str:
    """Render an extracted or inset table into clean GitHub-Flavored Markdown."""
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    if not columns and not rows:
        return ""

    has_group = any(bool(r.get("group_path")) for r in rows)
    headers: list[str] = []
    if has_group:
        headers.append("Group")
    headers.append("Item / Division")
    for idx, col in enumerate(columns):
        hp = " > ".join(str(x).strip() for x in (col.get("header_path") or []) if str(x).strip())
        pnum = str(col.get("printed_col_num") or "").strip()
        col_label = hp or f"Col {col.get('col_index', idx)}"
        if pnum:
            col_label = f"{col_label} ({pnum})"
        headers.append(col_label)

    lines = [
        "| " + " | ".join(_escape_md_cell(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows:
        rtype = str(r.get("row_type") or "data")
        gp = " > ".join(str(x).strip() for x in (r.get("group_path") or []) if str(x).strip())
        label = str(r.get("row_label") or "").strip()
        if rtype == "section_header":
            banner = f"**{_escape_md_cell(label or gp)}**"
            empty_cols = [""] * (len(headers) - 1)
            row_cells = [banner, *empty_cols]
        else:
            if rtype in ("subtotal", "total", "grand_total") and label:
                label_cell = f"**{_escape_md_cell(label)}**"
            else:
                label_cell = _escape_md_cell(label)
            raw_cells = list(r.get("cells") or [])
            padded = [
                _escape_md_cell(raw_cells[i] if i < len(raw_cells) else "")
                for i in range(len(columns))
            ]
            row_cells = ([_escape_md_cell(gp)] if has_group else []) + [label_cell, *padded]
        lines.append("| " + " | ".join(row_cells) + " |")
    return "\n".join(lines)


def _scan_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    return int(val)


def _build_source_url_map(
    ordered_records: list[dict[str, Any]],
    ia_id: str,
    item_url: str = "",
) -> dict[int, str]:
    url_map: dict[int, str] = {}
    for rec in ordered_records:
        sp = _scan_int(rec.get("scan_page"), 0)
        u = str(
            rec.get("source_page_url")
            or (rec.get("image_provenance") or {}).get("source_page_url")
            or ""
        ).strip()
        if u:
            url_map[sp] = u
        elif item_url and "archive.org" not in item_url:
            url_map[sp] = f"{item_url}#page={sp}"
    return url_map


def _lookup_scan_url(
    scan_page: int,
    ia_id: str,
    url_map: dict[int, str],
    item_url: str = "",
) -> str:
    if scan_page in url_map:
        return url_map[scan_page]
    if item_url and "archive.org" not in item_url:
        return f"{item_url}#page={scan_page}"
    return f"https://archive.org/details/{ia_id}/page/n{scan_page}"


def _format_scan_anchor_and_link(
    ia_id: str,
    scan_page: int,
    printed_page: str,
    source_page_url: str | None = None,
) -> tuple[str, str]:
    printed_clean = printed_page.strip()
    anchor_printed = printed_clean or "-"
    link_label = printed_clean or f"n{scan_page}"
    url = source_page_url or f"https://archive.org/details/{ia_id}/page/n{scan_page}"
    anchor = f"<!-- scan: n{scan_page:04d} | printed: {anchor_printed} -->"
    link = f"[p. {link_label}]({url})"
    return anchor, link


def _build_scan_to_manifest_map(
    tables_manifest: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    mapping: dict[int, dict[str, Any]] = {}
    for entry in tables_manifest:
        for sp in entry.get("scan_pages") or []:
            mapping[int(sp)] = entry
    return mapping


def _render_footnotes(footnotes: list[str]) -> list[str]:
    clean = [str(fn).strip() for fn in footnotes if str(fn).strip()]
    if not clean:
        return []
    out = ["", "**Footnotes:**"]
    for fn in clean:
        out.append(f"- {fn}")
    return out


def _render_margin_notes(margin_notes: list[str] | Any) -> list[str]:
    if not margin_notes:
        return []
    if isinstance(margin_notes, str):
        items = [margin_notes.strip()] if margin_notes.strip() else []
    else:
        items = [str(m).strip() for m in margin_notes if str(m).strip()]
    if not items:
        return []
    return ["", *[f"> *Margin note:* {m}" for m in items]]


def build_volume_narrative_md(
    ordered_records: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any] | None = None,
) -> str:
    """Build a scholarly Markdown companion preserving prose, front-matter, and table markers."""
    meta = normalize_volume_meta(volume_meta, ia_id=ia_id)
    bib = meta["bibliographic"]
    src = meta["source"]
    rights = meta["rights"]

    ordered = sorted(ordered_records, key=lambda r: _scan_int(r.get("scan_page"), 0))
    item_url = str(src.get("item_url") or "")
    url_map = _build_source_url_map(ordered, ia_id, item_url)
    scan_to_manifest = _build_scan_to_manifest_map(tables_manifest)
    emitted_table_ids: set[str] = set()

    parts: list[str] = [
        f"# {bib['title']}",
        "",
        f"> **Source Archive:** [{src['item_url']}]({src['item_url']}) (`{ia_id}`)  ",
        f"> **Holding Institution:** {src['holding_institution']}  ",
        f"> **Publication Year:** {bib.get('publication_year') or 'Unspecified'}  ",
        f"> **Rights:** {rights['status']} · {rights['data_license']} ({rights['attribution_note']})",
        "",
    ]

    if tables_manifest:
        parts.extend(["## Statistical Tables Index", ""])
        for tbl in tables_manifest:
            tid = str(tbl.get("table_id") or "")
            ttitle = str(tbl.get("table_title") or tid).strip() or tid
            pp = str(tbl.get("printed_pages") or "-").strip() or "-"
            surl = str(tbl.get("source_url") or src["item_url"])
            pr = tbl.get("pass_rate")
            pr_txt = "unchecked" if pr is None else f"{float(pr) * 100:.1f}%"
            parts.append(
                f"- **{ttitle}** (pp. {pp}; QA: {pr_txt}) — "
                f"[Scan]({surl}) · "
                f"[Diplomatic CSV](csv_diplomatic/{tid}.csv) · "
                f"[Tidy CSV](csv_tidy/{tid}.tidy.csv) · "
                f"[Parquet](parquet/{tid}.parquet)"
            )
        parts.extend(["", "---", ""])

    for rec in ordered:
        scan_page = _scan_int(rec.get("scan_page"), 0)
        ext = rec.get("extraction")
        if not isinstance(ext, dict) or ("page_class" not in ext and "columns" not in ext):
            ext = rec

        page_class = str(ext.get("page_class") or rec.get("page_class") or "")
        printed_page = str(
            ext.get("printed_page_number") or rec.get("printed_page") or ""
        ).strip()
        table_title = str(ext.get("table_title") or "").strip()
        prose_text = str(ext.get("prose_text") or rec.get("prose_text") or "").strip()
        footnotes = list(ext.get("footnotes") or rec.get("footnotes") or [])
        margin_notes = ext.get("margin_notes") or rec.get("margin_notes") or []
        source_url = _lookup_scan_url(scan_page, ia_id, url_map, item_url)
        anchor, scan_link = _format_scan_anchor_and_link(
            ia_id=ia_id,
            scan_page=scan_page,
            printed_page=printed_page,
            source_page_url=source_url,
        )

        if page_class == "blank_or_library_slip":
            parts.append(f"<!-- scan: n{scan_page:04d} | printed: - | blank_or_library_slip -->")
            parts.append("")
            continue

        if page_class == "front_matter_toc_or_map":
            parts.append(anchor)
            if prose_text:
                if table_title and not prose_text.lstrip("# ").startswith(table_title):
                    parts.append(f"## {table_title} ({scan_link})")
                    parts.append("")
                else:
                    parts.append(f"*Front matter / section page ({scan_link})*")
                    parts.append("")
                parts.append(prose_text)
            elif table_title:
                # Graceful fallback for cached Stage-1 front-matter dividers (e.g. n0336 MILITARY CANTONMENTS.)
                parts.append(f"## {table_title} ({scan_link})")
            else:
                parts.append(f"### Front Matter / Plate / Map ({scan_link})")

            if ext.get("columns") or ext.get("rows"):
                md_tbl = _render_markdown_table(ext)
                if md_tbl:
                    parts.extend(["", md_tbl])
            parts.extend(_render_margin_notes(margin_notes))
            parts.extend(_render_footnotes(footnotes))
            parts.append("")
            continue

        if page_class == "prose_only":
            parts.append(anchor)
            if table_title and (not prose_text or not prose_text.lstrip("# ").startswith(table_title)):
                parts.append(f"### {table_title} ({scan_link})")
            else:
                parts.append(f"#### Narrative Page ({scan_link})")
            parts.append("")
            if prose_text:
                parts.append(prose_text)
            else:
                # Graceful fallback when cached Stage-1 records predate prose_text
                if ext.get("rows"):
                    md_tbl = _render_markdown_table(ext)
                    if md_tbl:
                        parts.append(md_tbl)
                elif not table_title and not footnotes:
                    parts.append(
                        f"*(Narrative page captured without `prose_text`; inspect scan at {scan_link}.)*"
                    )
            parts.extend(_render_margin_notes(margin_notes))
            parts.extend(_render_footnotes(footnotes))
            parts.append("")
            continue

        if page_class == "prose_with_inset_table":
            manifest_entry = scan_to_manifest.get(scan_page)
            parts.append(anchor)
            heading = table_title or (
                str(manifest_entry.get("table_title") or "") if manifest_entry else ""
            )
            if heading:
                parts.append(f"### {heading} ({scan_link})")
            else:
                parts.append(f"### Narrative with Inset Table ({scan_link})")
            parts.append("")
            if prose_text:
                parts.append(prose_text)
                parts.append("")
            md_tbl = _render_markdown_table(ext)
            if md_tbl:
                parts.append(md_tbl)
                parts.append("")
            if manifest_entry:
                tid = str(manifest_entry.get("table_id") or "")
                emitted_table_ids.add(tid)
                parts.append(
                    f"*Exported table `{tid}`:* "
                    f"[Diplomatic CSV](csv_diplomatic/{tid}.csv) · "
                    f"[Tidy CSV](csv_tidy/{tid}.tidy.csv) · "
                    f"[Parquet](parquet/{tid}.parquet)"
                )
            parts.extend(_render_margin_notes(margin_notes))
            parts.extend(_render_footnotes(footnotes))
            parts.append("")
            continue

        # Statistical table pages (single, verso, recto, or legacy 'table')
        parts.append(anchor)
        manifest_entry = scan_to_manifest.get(scan_page)
        if manifest_entry:
            tid = str(manifest_entry.get("table_id") or "")
            ttitle = str(manifest_entry.get("table_title") or table_title or tid).strip() or tid
            if tid not in emitted_table_ids:
                emitted_table_ids.add(tid)
                all_scan_pages = [int(p) for p in (manifest_entry.get("scan_pages") or [scan_page])]
                scan_links = ", ".join(
                    f"[n{sp:04d}]({_lookup_scan_url(sp, ia_id, url_map, item_url)})"
                    for sp in all_scan_pages
                )
                pp_str = str(manifest_entry.get("printed_pages") or printed_page or "-").strip() or "-"
                passed = int(manifest_entry.get("checks_passed", 0) or 0)
                failed = int(manifest_entry.get("checks_failed", 0) or 0)
                pr = manifest_entry.get("pass_rate")
                pr_str = "unchecked" if pr is None else f"{float(pr) * 100:.2f}%"
                ill = int(manifest_entry.get("illegible_count", 0) or 0)

                parts.extend(
                    [
                        f"### Statistical Table: {ttitle}",
                        "",
                        f"- **Table ID:** `{tid}` · **Printed Pages:** {pp_str} · **Source Scans:** {scan_links}",
                        (
                            f"- **Shape & QA:** {manifest_entry.get('columns', 0)} cols × {manifest_entry.get('rows', 0)} rows · "
                            f"Checks: {passed} passed, {failed} failed ({pr_str}) · Illegible: {ill}"
                        ),
                        (
                            f"- **Data Files:** [Diplomatic CSV](csv_diplomatic/{tid}.csv) · "
                            f"[Tidy CSV](csv_tidy/{tid}.tidy.csv) · "
                            f"[Parquet](parquet/{tid}.parquet)"
                        ),
                    ]
                )
                if prose_text:
                    parts.extend(["", prose_text])
            else:
                parts.append(
                    f"> Continuation of table `{tid}` ({ttitle}) — {scan_link}"
                )
        else:
            heading = table_title or f"Statistical Table ({scan_link})"
            parts.append(f"### {heading} ({scan_link})")
            if prose_text:
                parts.extend(["", prose_text])

        parts.extend(_render_footnotes(footnotes))
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def write_volume_narrative_md(
    out_dir: Path,
    ordered_records: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any] | None = None,
) -> Path:
    """Build and write ``volume_narrative.md`` inside ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    md = build_volume_narrative_md(
        ordered_records=ordered_records,
        tables_manifest=tables_manifest,
        ia_id=ia_id,
        volume_meta=volume_meta,
    )
    path = out_dir / "volume_narrative.md"
    path.write_text(md, encoding="utf-8")
    return path


def _build_table_lookup(
    assembled_tables: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for entry, tbl in zip(tables_manifest, assembled_tables):
        tid = str(entry.get("table_id") or "")
        if tid:
            lookup[tid] = tbl
    return lookup


def build_volume_full_md(
    ordered_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any] | None = None,
) -> str:
    """Build a complete single-file Markdown edition with all prose AND all assembled tables inline."""
    meta = normalize_volume_meta(volume_meta, ia_id=ia_id)
    bib = meta["bibliographic"]
    src = meta["source"]
    rights = meta["rights"]

    ordered = sorted(ordered_records, key=lambda r: _scan_int(r.get("scan_page"), 0))
    item_url = str(src.get("item_url") or "")
    url_map = _build_source_url_map(ordered, ia_id, item_url)
    scan_to_manifest = _build_scan_to_manifest_map(tables_manifest)
    tables_by_id = _build_table_lookup(assembled_tables, tables_manifest)
    emitted_table_ids: set[str] = set()

    parts: list[str] = [
        f"# {bib['title']} (Complete Edition)",
        "",
        f"> **Source Archive:** [{src['item_url']}]({src['item_url']}) (`{ia_id}`)  ",
        f"> **Holding Institution:** {src['holding_institution']}  ",
        f"> **Publication Year:** {bib.get('publication_year') or 'Unspecified'}  ",
        f"> **Rights:** {rights['status']} · {rights['data_license']} ({rights['attribution_note']})",
        "",
    ]

    if tables_manifest:
        parts.extend(["## Table of Contents — Statistical Tables", ""])
        for tbl in tables_manifest:
            tid = str(tbl.get("table_id") or "")
            ttitle = str(tbl.get("table_title") or tid).strip() or tid
            pp = str(tbl.get("printed_pages") or "-").strip() or "-"
            pr = tbl.get("pass_rate")
            pr_txt = "unchecked" if pr is None else f"{float(pr) * 100:.1f}%"
            parts.append(
                f"- **{ttitle}** (`{tid}`, pp. {pp}, QA: {pr_txt}) — "
                f"[Diplomatic CSV](csv_diplomatic/{tid}.csv) · [Parquet](parquet/{tid}.parquet)"
            )
        parts.extend(["", "---", ""])

    for rec in ordered:
        scan_page = _scan_int(rec.get("scan_page"), 0)
        ext = rec.get("extraction")
        if not isinstance(ext, dict) or ("page_class" not in ext and "columns" not in ext):
            ext = rec

        page_class = str(ext.get("page_class") or rec.get("page_class") or "")
        printed_page = str(
            ext.get("printed_page_number") or rec.get("printed_page") or ""
        ).strip()
        table_title = str(ext.get("table_title") or "").strip()
        prose_text = str(ext.get("prose_text") or rec.get("prose_text") or "").strip()
        footnotes = list(ext.get("footnotes") or rec.get("footnotes") or [])
        margin_notes = ext.get("margin_notes") or rec.get("margin_notes") or []
        source_url = _lookup_scan_url(scan_page, ia_id, url_map, item_url)
        anchor, scan_link = _format_scan_anchor_and_link(
            ia_id=ia_id,
            scan_page=scan_page,
            printed_page=printed_page,
            source_page_url=source_url,
        )

        if page_class == "blank_or_library_slip":
            parts.append(f"<!-- scan: n{scan_page:04d} | printed: - | blank_or_library_slip -->")
            parts.append("")
            continue

        if page_class in ("front_matter_toc_or_map", "prose_only", "prose_with_inset_table"):
            parts.append(anchor)
            if table_title and (not prose_text or not prose_text.lstrip("# ").startswith(table_title)):
                parts.append(f"## {table_title} ({scan_link})")
                parts.append("")
            elif page_class == "front_matter_toc_or_map":
                parts.append(f"*Front matter / section page ({scan_link})*")
                parts.append("")
            elif page_class == "prose_only":
                parts.append(f"### Narrative Page ({scan_link})")
                parts.append("")
            if prose_text:
                parts.append(prose_text)
                parts.append("")
            if ext.get("columns") or ext.get("rows"):
                md_tbl = _render_markdown_table(ext)
                if md_tbl:
                    parts.append(md_tbl)
                    parts.append("")
            manifest_entry = scan_to_manifest.get(scan_page)
            if manifest_entry:
                emitted_table_ids.add(str(manifest_entry.get("table_id") or ""))
            parts.extend(_render_margin_notes(margin_notes))
            parts.extend(_render_footnotes(footnotes))
            parts.append("")
            continue

        # Statistical table page: emit full assembled table inline on first encounter
        parts.append(anchor)
        manifest_entry = scan_to_manifest.get(scan_page)
        if manifest_entry:
            tid = str(manifest_entry.get("table_id") or "")
            ttitle = str(manifest_entry.get("table_title") or table_title or tid).strip() or tid
            if tid not in emitted_table_ids:
                emitted_table_ids.add(tid)
                full_tbl = tables_by_id.get(tid) or ext
                all_scan_pages = [int(p) for p in (manifest_entry.get("scan_pages") or [scan_page])]
                scan_links = ", ".join(
                    f"[n{sp:04d}]({_lookup_scan_url(sp, ia_id, url_map, item_url)})"
                    for sp in all_scan_pages
                )
                pp_str = str(manifest_entry.get("printed_pages") or printed_page or "-").strip() or "-"
                passed = int(manifest_entry.get("checks_passed", 0) or 0)
                failed = int(manifest_entry.get("checks_failed", 0) or 0)
                pr = manifest_entry.get("pass_rate")
                pr_str = "unchecked" if pr is None else f"{float(pr) * 100:.2f}%"
                ill = int(manifest_entry.get("illegible_count", 0) or 0)

                parts.extend(
                    [
                        f"## {ttitle}",
                        "",
                        (
                            f"> **Table ID:** `{tid}` · **Printed Pages:** {pp_str} · "
                            f"**Scans:** {scan_links} · **QA:** {passed}/{passed + failed} ({pr_str}), "
                            f"illegible: {ill} · [Diplomatic CSV](csv_diplomatic/{tid}.csv) · "
                            f"[Tidy CSV](csv_tidy/{tid}.tidy.csv) · [Parquet](parquet/{tid}.parquet)"
                        ),
                        "",
                    ]
                )
                if prose_text:
                    parts.extend([prose_text, ""])
                md_tbl = _render_markdown_table(full_tbl)
                if md_tbl:
                    parts.extend([md_tbl, ""])
                tbl_fns = list(full_tbl.get("footnotes") or footnotes)
                parts.extend(_render_footnotes(tbl_fns))
            else:
                parts.append(f"> *Continuation of `{tid}` ({ttitle}) — {scan_link}*")
        else:
            heading = table_title or f"Statistical Table ({scan_link})"
            parts.extend([f"## {heading}", ""])
            if prose_text:
                parts.extend([prose_text, ""])
            md_tbl = _render_markdown_table(ext)
            if md_tbl:
                parts.extend([md_tbl, ""])
            parts.extend(_render_footnotes(footnotes))
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def write_volume_full_md(
    out_dir: Path,
    ordered_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any] | None = None,
) -> Path:
    """Build and write complete single-file ``volume_full.md`` (prose + all inline tables)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    md = build_volume_full_md(
        ordered_records=ordered_records,
        assembled_tables=assembled_tables,
        tables_manifest=tables_manifest,
        ia_id=ia_id,
        volume_meta=volume_meta,
    )
    path = out_dir / "volume_full.md"
    path.write_text(md, encoding="utf-8")
    return path


def _render_html_table(table: dict[str, Any]) -> str:
    """Render an assembled or inset table into semantic HTML with merged multi-level headers."""
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    if not columns and not rows:
        return ""

    esc = html_lib.escape
    has_group = any(bool(r.get("group_path")) for r in rows)
    stub_headers = (["Group"] if has_group else []) + ["Item / Division"]
    max_depth = max((len(c.get("header_path") or []) for c in columns), default=1)
    max_depth = max(1, max_depth)
    has_pnums = any(str(c.get("printed_col_num") or "").strip() for c in columns)

    paths: list[list[str]] = []
    for idx, col in enumerate(columns):
        hp = [str(x).strip() for x in (col.get("header_path") or []) if str(x).strip()]
        if not hp:
            hp = [f"Col {col.get('col_index', idx)}"]
        while len(hp) < max_depth:
            hp.append("")
        paths.append(hp)

    thead_rows: list[str] = []
    for lvl in range(max_depth):
        cells_html: list[str] = []
        if lvl == 0:
            rowspan = max_depth + (1 if has_pnums else 0)
            for sh in stub_headers:
                cells_html.append(f'<th rowspan="{rowspan}" class="stub-col">{esc(sh)}</th>')
        ci = 0
        while ci < len(columns):
            prefix = tuple(paths[ci][: lvl + 1])
            cj = ci + 1
            while cj < len(columns) and tuple(paths[cj][: lvl + 1]) == prefix:
                cj += 1
            span = cj - ci
            val = paths[ci][lvl]
            colspan_attr = f' colspan="{span}"' if span > 1 else ""
            cells_html.append(f"<th{colspan_attr}>{esc(val)}</th>")
            ci = cj
        thead_rows.append("<tr>" + "".join(cells_html) + "</tr>")

    if has_pnums:
        pnum_cells = [
            f'<th class="col-num">{esc(str(c.get("printed_col_num") or ""))}</th>'
            for c in columns
        ]
        thead_rows.append("<tr>" + "".join(pnum_cells) + "</tr>")

    total_cols = len(stub_headers) + len(columns)
    tbody_rows: list[str] = []
    for r in rows:
        rtype = str(r.get("row_type") or "data")
        gp = " > ".join(str(x).strip() for x in (r.get("group_path") or []) if str(x).strip())
        lbl = str(r.get("row_label") or "").strip()
        if rtype == "section_header":
            tbody_rows.append(
                f'<tr class="sec-row"><td colspan="{total_cols}">{esc(lbl or gp)}</td></tr>'
            )
            continue
        cls = "sum-row" if rtype in ("subtotal", "total", "grand_total") else ""
        tr_open = f'<tr class="{cls}">' if cls else "<tr>"
        row_cells: list[str] = []
        if has_group:
            row_cells.append(f'<td class="stub-col">{esc(gp)}</td>')
        row_cells.append(f'<td class="stub-col">{esc(lbl)}</td>')
        raw_cells = list(r.get("cells") or [])
        for ci in range(len(columns)):
            val = str(raw_cells[ci]) if ci < len(raw_cells) else ""
            cell_cls = "num ill" if "[illegible]" in val.lower() else "num"
            row_cells.append(f'<td class="{cell_cls}">{esc(val)}</td>')
        tbody_rows.append(tr_open + "".join(row_cells) + "</tr>")

    return (
        '<div class="table-scroll"><table>'
        f"<thead>{''.join(thead_rows)}</thead>"
        f"<tbody>{''.join(tbody_rows)}</tbody>"
        "</table></div>"
    )


def _render_reader_review_triage(review_items: list[dict[str, Any]] | None) -> str:
    """Render a concise collapsible Human Review Checklist card & table for ``volume_reader.html``."""
    if review_items is None:
        return ""
    esc = html_lib.escape
    p1_cnt = sum(1 for r in review_items if r.get("priority_tier") == "P1_ILLEGIBLE")
    p2_cnt = sum(1 for r in review_items if r.get("priority_tier") == "P2_WITNESS_SPLIT_MATH_FAIL")
    p3_cnt = sum(1 for r in review_items if r.get("priority_tier") == "P3_PRINTED_ERRATUM_CANDIDATE")
    total_cnt = len(review_items)

    cap = 250
    shown = review_items[:cap]
    open_attr = " open" if 0 < total_cnt <= 50 else ""

    rows_html: list[str] = []
    for item in shown:
        tier = str(item.get("priority_tier") or "")
        short_badge = "P1" if tier.startswith("P1") else ("P2" if tier.startswith("P2") else "P3")
        badge_cls = (
            "rt-p1" if short_badge == "P1" else ("rt-p2" if short_badge == "P2" else "rt-p3")
        )
        sp_val = item.get("scan_page")
        sp_txt = f"n{int(sp_val):04d}" if str(sp_val).isdigit() else str(sp_val or "-")
        pp_txt = str(item.get("printed_page") or "").strip()
        pp_sub = f" (p. {esc(pp_txt)})" if pp_txt else ""
        surl = str(item.get("source_page_url") or "")
        part_sps = str(item.get("participating_scan_pages") or "")
        part_note = (
            f'<br/><span class="muted">Spans scans: {esc(part_sps.replace(";", ", "))}</span>'
            if ";" in part_sps
            else ""
        )

        tid = str(item.get("table_id") or "")
        gp = str(item.get("group_path") or "").strip()
        rlbl = str(item.get("row_label") or "").strip()
        geo_disp = f"{gp} → {rlbl}" if (gp and rlbl and gp != rlbl) else (gp or rlbl or "-")
        r_idx = item.get("row_index")
        col_hdr = str(item.get("col_header") or "")

        rule_str = str(item.get("rule") or "")
        delta_str = str(item.get("delta_display") or item.get("delta") or "")
        pad_split = str(item.get("paddle_disagreements") or "")
        if short_badge == "P1":
            diag_html = f"<code>{esc(str(item.get('printed') or '[illegible]'))}</code>"
        else:
            diag_html = (
                f"<code>{esc(rule_str)}</code>"
                + (f"<br/><strong>Δ = {esc(delta_str)}</strong>" if delta_str else "")
            )
        if pad_split:
            diag_html += f"<br/><span class='rt-split'>{esc(pad_split)}</span>"

        crop_rel = str(item.get("crop_relpath") or "")
        crop_links: list[str] = []
        if crop_rel:
            crop_links.append(
                f'<a href="{esc(crop_rel)}" target="_blank" rel="noopener">Zoom crop ↗</a>'
            )
        for ex_c in item.get("extra_crop_relpaths") or []:
            if ex_c and ex_c != crop_rel:
                crop_links.append(
                    f'<a href="{esc(str(ex_c))}" target="_blank" rel="noopener">Spread crop ↗</a>'
                )
        if surl:
            crop_links.append(
                f'<a href="{esc(surl)}" target="_blank" rel="noopener">Scan ↗</a>'
            )

        links_cell = " · ".join(crop_links) if crop_links else '<span class="muted">-</span>'
        rows_html.append(
            "<tr>"
            f"<td><span class='rt-badge {badge_cls}'>{short_badge}</span></td>"
            f"<td><code>{esc(sp_txt)}</code>{pp_sub}{part_note}</td>"
            f"<td><a href='#{esc(tid)}'><code>{esc(tid)}</code></a><br/>"
            f"<strong>{esc(geo_disp)}</strong> <span class='muted'>(row {esc(str(r_idx))}"
            f"{' · ' + esc(col_hdr) if col_hdr else ''})</span></td>"
            f"<td>{diag_html}</td>"
            f"<td>{esc(str(item.get('what_to_verify') or item.get('verification_instruction') or ''))}</td>"
            f"<td>{links_cell}</td>"
            "</tr>"
        )

    trunc_note = (
        f'<p class="muted">Showing top {len(shown):,} of {total_cnt:,} prioritized items. '
        'Open <a href="HUMAN_REVIEW_GUIDE.md"><code>HUMAN_REVIEW_GUIDE.md</code></a>, '
        '<a href="verification_queue.csv"><code>verification_queue.csv</code></a>, or '
        '<code>volume_tables.xlsx</code> (<code>Reviewer_Checklist</code> tab) for the full uncapped queue.</p>'
        if total_cnt > cap
        else ""
    )
    body_html = (
        '<p class="muted">Zero unresolved discrepancies or illegible cells — 100% automated verification closure.</p>'
        if total_cnt == 0
        else (
            f"{trunc_note}"
            '<div class="table-scroll"><table class="rt-table">'
            "<thead><tr><th>Tier</th><th>Scan Page</th><th>Table &amp; Geographic Unit</th>"
            "<th>Check / Witness Split</th><th>What to Verify</th><th>Links</th></tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody></table></div>"
        )
    )

    return (
        '<section class="review-triage" id="human-review-checklist">'
        f"<details{open_attr}>"
        "<summary>"
        f"Human Review Checklist ({total_cnt:,} actionable items: "
        f"<span class='rt-badge rt-p1'>P1 Illegible: {p1_cnt:,}</span> "
        f"<span class='rt-badge rt-p2'>P2 Witness Split: {p2_cnt:,}</span> "
        f"<span class='rt-badge rt-p3'>P3 Print Erratum / Footnote: {p3_cnt:,}</span>)"
        "</summary>"
        '<div class="rt-links">'
        'Guides &amp; Sign-Off Sheets: <a href="HUMAN_REVIEW_GUIDE.md"><strong>HUMAN_REVIEW_GUIDE.md</strong></a> · '
        '<a href="verification_queue.csv"><code>verification_queue.csv</code></a> · '
        '<a href="volume_tables.xlsx"><code>volume_tables.xlsx</code> (<code>Reviewer_Checklist</code>)</a> · '
        '<a href="verification_report.html">Visual QA Report</a>'
        "</div>"
        f"{body_html}"
        "</details>"
        "</section>"
    )


def build_volume_reader_html(
    ordered_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any] | None = None,
    review_items: list[dict[str, Any]] | None = None,
) -> str:
    """Build a self-contained semantic HTML reading edition (prose + scrollable multi-level tables)."""
    meta = normalize_volume_meta(volume_meta, ia_id=ia_id)
    bib = meta["bibliographic"]
    src = meta["source"]
    rights = meta["rights"]
    esc = html_lib.escape

    ordered = sorted(ordered_records, key=lambda r: _scan_int(r.get("scan_page"), 0))
    item_url = str(src.get("item_url") or "")
    url_map = _build_source_url_map(ordered, ia_id, item_url)
    scan_to_manifest = _build_scan_to_manifest_map(tables_manifest)
    tables_by_id = _build_table_lookup(assembled_tables, tables_manifest)
    emitted_table_ids: set[str] = set()

    toc_items: list[str] = []
    for entry in tables_manifest:
        tid = str(entry.get("table_id") or "")
        ttitle = str(entry.get("table_title") or tid).strip() or tid
        pp = str(entry.get("printed_pages") or "-").strip() or "-"
        pr = entry.get("pass_rate")
        pr_txt = "unchecked" if pr is None else f"{float(pr) * 100:.1f}%"
        toc_items.append(
            f'<li><a href="#{esc(tid)}">{esc(ttitle)}</a> '
            f'<span class="muted">(pp. {esc(pp)} · {esc(str(entry.get("columns", 0)))}×{esc(str(entry.get("rows", 0)))} · QA {esc(pr_txt)})</span></li>'
        )

    sections: list[str] = []
    for rec in ordered:
        scan_page = _scan_int(rec.get("scan_page"), 0)
        ext = rec.get("extraction")
        if not isinstance(ext, dict) or ("page_class" not in ext and "columns" not in ext):
            ext = rec
        page_class = str(ext.get("page_class") or rec.get("page_class") or "")
        if page_class == "blank_or_library_slip":
            continue

        printed_page = str(ext.get("printed_page_number") or rec.get("printed_page") or "").strip()
        table_title = str(ext.get("table_title") or "").strip()
        prose_text = str(ext.get("prose_text") or rec.get("prose_text") or "").strip()
        footnotes = [str(f).strip() for f in (ext.get("footnotes") or rec.get("footnotes") or []) if str(f).strip()]
        source_url = _lookup_scan_url(scan_page, ia_id, url_map, item_url)
        pp_lbl = f"p. {printed_page}" if printed_page else f"n{scan_page:04d}"

        def _prose_html(text: str) -> str:
            paras = [p.strip() for p in text.split("\n\n") if p.strip()]
            return "".join(f"<p>{esc(p).replace(chr(10), '<br/>')}</p>" for p in paras)

        def _fn_html(fns: list[str]) -> str:
            if not fns:
                return ""
            items = "".join(f"<li>{esc(f)}</li>" for f in fns)
            return f'<div class="footnotes"><strong>Footnotes</strong><ul>{items}</ul></div>'

        if page_class in ("front_matter_toc_or_map", "prose_only", "prose_with_inset_table"):
            heading = table_title or ("Front Matter" if page_class == "front_matter_toc_or_map" else "Narrative")
            block = [
                f'<section class="page-block" id="scan-n{scan_page:04d}">',
                f'<h2>{esc(heading)} <a class="scan-link" href="{esc(source_url)}" target="_blank" rel="noopener">[{esc(pp_lbl)} ↗]</a></h2>',
            ]
            if prose_text:
                block.append(f'<div class="prose">{_prose_html(prose_text)}</div>')
            if ext.get("columns") or ext.get("rows"):
                block.append(_render_html_table(ext))
            block.append(_fn_html(footnotes))
            block.append("</section>")
            sections.append("\n".join(block))
            manifest_entry = scan_to_manifest.get(scan_page)
            if manifest_entry:
                emitted_table_ids.add(str(manifest_entry.get("table_id") or ""))
            continue

        manifest_entry = scan_to_manifest.get(scan_page)
        if manifest_entry:
            tid = str(manifest_entry.get("table_id") or "")
            if tid in emitted_table_ids:
                continue
            emitted_table_ids.add(tid)
            full_tbl = tables_by_id.get(tid) or ext
            ttitle = str(manifest_entry.get("table_title") or table_title or tid).strip() or tid
            all_scans = [int(p) for p in (manifest_entry.get("scan_pages") or [scan_page])]
            scan_links = " ".join(
                f'<a href="{esc(_lookup_scan_url(sp, ia_id, url_map, item_url))}" target="_blank" rel="noopener">n{sp:04d}</a>'
                for sp in all_scans
            )
            pp_str = str(manifest_entry.get("printed_pages") or printed_page or "-").strip() or "-"
            passed = int(manifest_entry.get("checks_passed", 0) or 0)
            failed = int(manifest_entry.get("checks_failed", 0) or 0)
            pr = manifest_entry.get("pass_rate")
            pr_str = "unchecked" if pr is None else f"{float(pr) * 100:.2f}%"
            tbl_fns = [str(f).strip() for f in (full_tbl.get("footnotes") or footnotes) if str(f).strip()]
            block = [
                f'<section class="table-block" id="{esc(tid)}">',
                f"<h2>{esc(ttitle)}</h2>",
                (
                    f'<div class="table-meta"><code>{esc(tid)}</code> · Printed pp. {esc(pp_str)} · '
                    f"Scans: {scan_links} · QA: {passed}/{passed + failed} ({esc(pr_str)}) · "
                    f'<a href="csv_diplomatic/{esc(tid)}.csv">Diplomatic CSV</a> · '
                    f'<a href="csv_tidy/{esc(tid)}.tidy.csv">Tidy CSV</a></div>'
                ),
            ]
            if prose_text:
                block.append(f'<div class="prose">{_prose_html(prose_text)}</div>')
            block.append(_render_html_table(full_tbl))
            block.append(_fn_html(tbl_fns))
            block.append("</section>")
            sections.append("\n".join(block))
        else:
            heading = table_title or f"Statistical Table ({pp_lbl})"
            block = [
                f'<section class="table-block" id="scan-n{scan_page:04d}">',
                f'<h2>{esc(heading)} <a class="scan-link" href="{esc(source_url)}" target="_blank" rel="noopener">[{esc(pp_lbl)} ↗]</a></h2>',
            ]
            if prose_text:
                block.append(f'<div class="prose">{_prose_html(prose_text)}</div>')
            block.append(_render_html_table(ext))
            block.append(_fn_html(footnotes))
            block.append("</section>")
            sections.append("\n".join(block))

    title = esc(str(bib.get("title") or ia_id))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title} — OpenIndica-Census Reading Edition</title>
<style>
  :root {{ --bg:#fafaf9; --card:#ffffff; --ink:#1c1917; --muted:#57534e; --line:#d6d3d1; --accent:#1e3a8a; --head:#1f3a5f; }}
  body {{ font-family: Georgia, "Times New Roman", serif; background:var(--bg); color:var(--ink); margin:0; padding:1.5rem 2rem 4rem; line-height:1.6; }}
  .wrap {{ max-width:1440px; margin:0 auto; }}
  header {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:1.5rem 1.75rem; margin-bottom:1.5rem; }}
  h1 {{ margin:0 0 .4rem; font-size:1.7rem; color:var(--accent); }}
  h2 {{ margin:2rem 0 .5rem; font-size:1.25rem; color:var(--accent); border-bottom:1px solid var(--line); padding-bottom:.3rem; }}
  .meta, .table-meta, .muted {{ font-family: system-ui, -apple-system, sans-serif; color:var(--muted); font-size:.86rem; }}
  .table-meta {{ margin-bottom:.65rem; }}
  .scan-link {{ font-family: system-ui, sans-serif; font-size:.8rem; font-weight:400; margin-left:.4rem; }}
  nav.toc {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:1rem 1.4rem; margin-bottom:1.75rem; font-family: system-ui, sans-serif; font-size:.88rem; }}
  nav.toc summary {{ cursor:pointer; font-weight:600; color:var(--accent); }}
  nav.toc ol {{ margin:.6rem 0 0; padding-left:1.3rem; }}
  nav.toc li {{ margin:.2rem 0; }}
  section.review-triage {{ background:var(--card); border:1px solid var(--line); border-left:4px solid var(--accent); border-radius:8px; padding:1rem 1.4rem; margin-bottom:1.25rem; font-family: system-ui, sans-serif; font-size:.86rem; }}
  section.review-triage summary {{ cursor:pointer; font-weight:600; color:var(--accent); display:flex; flex-wrap:wrap; align-items:center; gap:.45rem; }}
  .rt-links {{ margin:.6rem 0 .7rem; color:var(--muted); font-size:.83rem; }}
  .rt-badge {{ display:inline-block; padding:.12rem .45rem; border-radius:4px; font-size:.75rem; font-weight:700; }}
  .rt-p1 {{ background:#ede9fe; color:#5b21b6; }}
  .rt-p2 {{ background:#fee2e2; color:#991b1b; }}
  .rt-p3 {{ background:#fef3c7; color:#92400e; }}
  .rt-split {{ color:#991b1b; font-size:.79rem; }}
  table.rt-table thead th {{ text-align:left; }}
  .prose {{ max-width:78ch; font-size:1.02rem; }}
  .table-scroll {{ overflow-x:auto; border:1px solid var(--line); border-radius:6px; background:var(--card); margin:.5rem 0 1rem; }}
  table {{ border-collapse:collapse; font-family: system-ui, -apple-system, sans-serif; font-size:.82rem; width:100%; }}
  th, td {{ border:1px solid #e7e5e4; padding:.35rem .5rem; vertical-align:top; }}
  thead th {{ background:var(--head); color:#fff; font-weight:600; text-align:center; position:sticky; top:0; }}
  thead th.col-num {{ background:#335c81; font-size:.75rem; }}
  td.stub-col {{ text-align:left; white-space:nowrap; background:#fcfcfb; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  td.ill {{ background:#f3e8ff; color:#6b21a8; }}
  tr.sum-row td {{ font-weight:700; background:#f5f5f4; }}
  tr.sec-row td {{ font-weight:700; background:#eff6ff; color:var(--accent); text-align:left; }}
  .footnotes {{ font-family: system-ui, sans-serif; font-size:.83rem; color:var(--muted); margin-top:.4rem; }}
  .footnotes ul {{ margin:.25rem 0 0; padding-left:1.2rem; }}
  a {{ color:#1d4ed8; text-decoration:none; }}
  a:hover {{ text-decoration:underline; }}
  code {{ background:#f5f5f4; padding:.1rem .28rem; border-radius:3px; font-size:.85em; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>{title}</h1>
    <div class="meta">
      Internet Archive: <a href="{esc(str(src.get('item_url') or ''))}" target="_blank" rel="noopener"><code>{esc(ia_id)}</code> ↗</a> ·
      Holding Institution: {esc(str(src.get('holding_institution') or ''))} ·
      Published: {esc(str(bib.get('publication_year') or 'Unspecified'))} ·
      Rights: {esc(str(rights.get('status') or ''))} ({esc(str(rights.get('data_license') or 'CC0-1.0'))}) ·
      <a href="HUMAN_REVIEW_GUIDE.md">Human Review Guide</a> ·
      <a href="verification_queue.csv">Verification Queue CSV</a> ·
      <a href="verification_report.html">QA &amp; Errata Audit Report</a>
    </div>
  </header>
  {_render_reader_review_triage(review_items)}
  <nav class="toc">
    <details open>
      <summary>Statistical Tables Index ({len(tables_manifest)} tables)</summary>
      <ol>{"".join(toc_items) or "<li class='muted'>No statistical tables in this slice.</li>"}</ol>
    </details>
  </nav>
  <main>
    {"".join(sections)}
  </main>
</div>
</body>
</html>
"""


def write_volume_reader_html(
    out_dir: Path,
    ordered_records: list[dict[str, Any]],
    assembled_tables: list[dict[str, Any]],
    tables_manifest: list[dict[str, Any]],
    ia_id: str,
    volume_meta: dict[str, Any] | None = None,
    review_items: list[dict[str, Any]] | None = None,
) -> Path:
    """Build and write self-contained ``volume_reader.html`` reading edition."""
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = build_volume_reader_html(
        ordered_records=ordered_records,
        assembled_tables=assembled_tables,
        tables_manifest=tables_manifest,
        ia_id=ia_id,
        volume_meta=volume_meta,
        review_items=review_items,
    )
    path = out_dir / "volume_reader.html"
    path.write_text(doc, encoding="utf-8")
    return path
