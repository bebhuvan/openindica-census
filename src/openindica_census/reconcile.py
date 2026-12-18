"""Deterministic historical number parsing, ditto expansion, and mathematical reconciliation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

NIL_RE = re.compile(r"^(?:[.\-—–_]+|nil|blank)$", re.IGNORECASE)
FOOTNOTE_SUFFIX_RE = re.compile(r"([*†‡§‖¶]+)$")
DITTO_PREFIX_RE = re.compile(r'^(?:,,|"|“|”|do\.?)\s+(.+)$', re.IGNORECASE)


@dataclass(frozen=True)
class ParsedCell:
    raw: str
    value: float | None
    is_nil: bool = False
    is_illegible: bool = False
    footnote_marker: str | None = None


@dataclass
class CheckResult:
    rule: str
    status: str  # "pass" | "fail" | "skipped_illegible"
    row_index: int | None = None
    row_label: str = ""
    col_indices: list[int] = field(default_factory=list)
    computed: float | None = None
    printed: float | None = None
    diff: float | None = None
    details: str = ""


@dataclass
class ReconciliationReport:
    n_columns: int
    n_rows: int
    width_mismatches: list[int]
    illegible_cells: list[tuple[int, int, str]]
    checks: list[CheckResult]

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.status == "pass")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c.status == "fail")

    @property
    def pass_rate(self) -> float:
        denom = self.passed + self.failed
        return 1.0 if denom == 0 else self.passed / denom

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_columns": self.n_columns,
            "n_rows": self.n_rows,
            "width_mismatches": self.width_mismatches,
            "illegible_count": len(self.illegible_cells),
            "illegible_cells": [
                {"row_index": r, "col_index": c, "raw": raw} for r, c, raw in self.illegible_cells
            ],
            "checks_passed": self.passed,
            "checks_failed": self.failed,
            "pass_rate": round(self.pass_rate, 4),
            "failures": [
                {
                    "rule": c.rule,
                    "row_index": c.row_index,
                    "row_label": c.row_label,
                    "col_indices": c.col_indices,
                    "computed": c.computed,
                    "printed": c.printed,
                    "diff": c.diff,
                    "details": c.details,
                }
                for c in self.checks
                if c.status == "fail"
            ],
        }


def parse_census_number(raw: str) -> ParsedCell:
    """Parse a historical Census cell preserving footnote marks, nil leaders, and [illegible]."""
    s = raw.strip()
    if not s:
        return ParsedCell(raw=raw, value=0.0, is_nil=True)
    if "[illegible]" in s.lower():
        return ParsedCell(raw=raw, value=None, is_illegible=True)
    if NIL_RE.match(s):
        return ParsedCell(raw=raw, value=0.0, is_nil=True)

    fn_marker = None
    m_fn = FOOTNOTE_SUFFIX_RE.search(s)
    if m_fn:
        fn_marker = m_fn.group(1)
        s = s[: m_fn.start()].strip()

    # Normalize Victorian raised mid-dot decimal (4·88 -> 4.88), Unicode minus, and thousands commas
    norm = s.replace("·", ".").replace("−", "-").replace(",", "").replace(" ", "")
    try:
        return ParsedCell(raw=raw, value=float(norm), footnote_marker=fn_marker)
    except ValueError:
        return ParsedCell(raw=raw, value=None, footnote_marker=fn_marker)


def expand_ditto_label(row_label: str, prev_prefix: str | None) -> tuple[str, str | None]:
    """Expand leading ditto marks (e.g. ',, Múrmi' -> 'Nipáli, Múrmi') for the Tidy layer."""
    s = row_label.strip()
    m = DITTO_PREFIX_RE.match(s)
    if m and prev_prefix:
        return f"{prev_prefix}, {m.group(1).strip()}", prev_prefix
    if "," in s:
        new_prefix = s.split(",", 1)[0].strip()
        return s, new_prefix
    return s, prev_prefix


def _leaf_header(col: dict[str, Any]) -> str:
    hp = col.get("header_path") or []
    return hp[-1].strip().lower().rstrip(".") if hp else ""


def _parent_header(col: dict[str, Any]) -> str:
    hp = col.get("header_path") or []
    return " > ".join(h.strip().lower().rstrip(".") for h in hp[:-1])


def detect_mf_total_triples(columns: list[dict[str, Any]]) -> list[tuple[int, int, int]]:
    """Detect adjacent (Males, Females, Total) column triples sharing a parent header."""
    triples: list[tuple[int, int, int]] = []
    for i in range(len(columns) - 2):
        h0, h1, h2 = _leaf_header(columns[i]), _leaf_header(columns[i + 1]), _leaf_header(columns[i + 2])
        p0, p1, p2 = _parent_header(columns[i]), _parent_header(columns[i + 1]), _parent_header(columns[i + 2])
        if (
            h0 in ("male", "males")
            and h1 in ("female", "females")
            and h2 in ("total", "persons", "both sexes")
            and p0 == p1 == p2
        ):
            triples.append((i, i + 1, i + 2))
    return triples


def detect_split_total_groups(columns: list[dict[str, Any]]) -> list[tuple[int, list[int]]]:
    """Detect (Total X = Part1 X + Part2 X) groups such as 1951 Table B-II livelihood splits."""
    groups: list[tuple[int, list[int]]] = []
    # Find columns whose parent header contains 'total' and whose leaf is 'males'/'females'
    for idx, col in enumerate(columns):
        leaf = _leaf_header(col)
        parent = _parent_header(col)
        if leaf in ("male", "males", "female", "females") and parent.endswith("total"):
            super_prefix = parent[: -len("total")].rstrip(" >")
            parts = [
                j
                for j, other in enumerate(columns)
                if j != idx
                and _leaf_header(other) == leaf
                and _parent_header(other).startswith(super_prefix)
                and not _parent_header(other).endswith("total")
            ]
            if len(parts) >= 2:
                groups.append((idx, parts))
    return groups


def detect_percentage_groups(columns: list[dict[str, Any]]) -> list[list[int]]:
    """Detect contiguous groups of >= 4 columns sharing a 'percentage'/'per cent' parent header."""
    groups: list[list[int]] = []
    cur_parent: str | None = None
    cur_cols: list[int] = []
    for idx, col in enumerate(columns):
        parent = _parent_header(col)
        is_pct = "percent" in parent or "per cent" in parent or "%" in parent
        if is_pct and parent == cur_parent:
            cur_cols.append(idx)
        else:
            if len(cur_cols) >= 4:
                groups.append(cur_cols)
            cur_parent = parent if is_pct else None
            cur_cols = [idx] if is_pct else []
    if len(cur_cols) >= 4:
        groups.append(cur_cols)
    return groups


def reconcile_table(table: dict[str, Any], tol: float = 1e-6, pct_tol: float = 0.30) -> ReconciliationReport:
    """Run all deterministic mathematical checks on an extracted census table."""
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    n_cols = len(columns)

    width_mismatches: list[int] = []
    illegible_cells: list[tuple[int, int, str]] = []
    parsed_grid: dict[int, list[ParsedCell]] = {}

    for r in rows:
        r_idx = int(r.get("row_index", -1))
        if r.get("row_type") == "section_header":
            continue
        cells = r.get("cells") or []
        if len(cells) != n_cols:
            width_mismatches.append(r_idx)
        p_cells = [parse_census_number(str(c)) for c in cells]
        parsed_grid[r_idx] = p_cells
        for c_idx, pc in enumerate(p_cells):
            if pc.is_illegible:
                illegible_cells.append((r_idx, c_idx, pc.raw))

    checks: list[CheckResult] = []

    # 1. Horizontal Males + Females == Total
    for m_i, f_i, t_i in detect_mf_total_triples(columns):
        for r in rows:
            r_idx = int(r.get("row_index", -1))
            p_cells = parsed_grid.get(r_idx)
            if not p_cells or len(p_cells) != n_cols:
                continue
            pm, pf, pt = p_cells[m_i], p_cells[f_i], p_cells[t_i]
            if pm.is_illegible or pf.is_illegible or pt.is_illegible:
                checks.append(
                    CheckResult(
                        rule="horizontal_m_plus_f",
                        status="skipped_illegible",
                        row_index=r_idx,
                        row_label=r.get("row_label", ""),
                        col_indices=[m_i, f_i, t_i],
                    )
                )
                continue
            if pm.value is None or pf.value is None or pt.value is None:
                continue
            comp = pm.value + pf.value
            diff = comp - pt.value
            checks.append(
                CheckResult(
                    rule="horizontal_m_plus_f",
                    status="pass" if abs(diff) <= tol else "fail",
                    row_index=r_idx,
                    row_label=r.get("row_label", ""),
                    col_indices=[m_i, f_i, t_i],
                    computed=comp,
                    printed=pt.value,
                    diff=diff,
                )
            )

    # 2. Horizontal Total X == Part1 X + Part2 X (skip on unstitched facing-spread halves
    #    where grand-total columns sum across both verso and recto pages)
    is_unstitched_half = table.get("is_facing_spread_half") in ("verso_left", "recto_right")
    if not is_unstitched_half:
        for tot_i, part_indices in detect_split_total_groups(columns):
            for r in rows:
                r_idx = int(r.get("row_index", -1))
                p_cells = parsed_grid.get(r_idx)
                if not p_cells or len(p_cells) != n_cols:
                    continue
                pt = p_cells[tot_i]
                p_parts = [p_cells[j] for j in part_indices]
                if pt.is_illegible or any(p.is_illegible for p in p_parts):
                    checks.append(
                        CheckResult(
                            rule="horizontal_split_total",
                            status="skipped_illegible",
                            row_index=r_idx,
                            row_label=r.get("row_label", ""),
                            col_indices=[tot_i, *part_indices],
                        )
                    )
                    continue
                if pt.value is None or any(p.value is None for p in p_parts):
                    continue
                comp = sum(p.value for p in p_parts)  # type: ignore[misc]
                diff = comp - pt.value
                checks.append(
                    CheckResult(
                        rule="horizontal_split_total",
                        status="pass" if abs(diff) <= tol else "fail",
                        row_index=r_idx,
                        row_label=r.get("row_label", ""),
                        col_indices=[tot_i, *part_indices],
                        computed=comp,
                        printed=pt.value,
                        diff=diff,
                    )
                )

    # 3. Horizontal 100% percentage distribution checks (e.g. 1872 age-bracket percentages)
    for pct_cols in detect_percentage_groups(columns):
        for r in rows:
            r_idx = int(r.get("row_index", -1))
            p_cells = parsed_grid.get(r_idx)
            if not p_cells or len(p_cells) != n_cols:
                continue
            grp = [p_cells[c] for c in pct_cols]
            if any(pc.is_illegible for pc in grp):
                checks.append(
                    CheckResult(
                        rule="horizontal_pct_100",
                        status="skipped_illegible",
                        row_index=r_idx,
                        row_label=r.get("row_label", ""),
                        col_indices=pct_cols,
                    )
                )
                continue
            if any(pc.value is None for pc in grp):
                continue
            comp = sum(pc.value for pc in grp)  # type: ignore[misc]
            if comp == 0.0:
                continue
            diff = comp - 100.0
            checks.append(
                CheckResult(
                    rule="horizontal_pct_100",
                    status="pass" if abs(diff) <= pct_tol else "fail",
                    row_index=r_idx,
                    row_label=r.get("row_label", ""),
                    col_indices=pct_cols,
                    computed=round(comp, 4),
                    printed=100.0,
                    diff=round(diff, 4),
                )
            )

    # 4. Vertical group-subtotal checks (consecutive data rows summing into each subtotal row)
    subtotal_rows = [r for r in rows if r.get("row_type") == "subtotal"]
    if subtotal_rows:
        for c_idx in range(n_cols):
            running = 0.0
            has_data = False
            has_bad = False
            for r in rows:
                r_type = r.get("row_type")
                if r_type == "section_header":
                    continue
                r_idx = int(r.get("row_index", -1))
                p_cells = parsed_grid.get(r_idx)
                if not p_cells or len(p_cells) != n_cols:
                    continue
                pc = p_cells[c_idx]
                if r_type == "data":
                    has_data = True
                    if pc.is_illegible or pc.value is None:
                        has_bad = True
                    else:
                        running += pc.value
                elif r_type == "subtotal":
                    if has_data:
                        if has_bad or pc.is_illegible:
                            checks.append(
                                CheckResult(
                                    rule="vertical_group_subtotal",
                                    status="skipped_illegible",
                                    row_index=r_idx,
                                    row_label=r.get("row_label", ""),
                                    col_indices=[c_idx],
                                )
                            )
                        elif pc.value is not None:
                            diff = running - pc.value
                            checks.append(
                                CheckResult(
                                    rule="vertical_group_subtotal",
                                    status="pass" if abs(diff) <= tol else "fail",
                                    row_index=r_idx,
                                    row_label=r.get("row_label", ""),
                                    col_indices=[c_idx],
                                    computed=running,
                                    printed=pc.value,
                                    diff=diff,
                                )
                            )
                    running = 0.0
                    has_data = False
                    has_bad = False

    # 5. Vertical column sums against bottom total/grand_total row (exclude any row whose label
    #    explicitly says 'total' from data_rows so misclassified subtotals are never double-counted)
    data_rows = [
        r
        for r in rows
        if r.get("row_type") == "data"
        and "total" not in str(r.get("row_label") or "").lower()
        and len(parsed_grid.get(int(r.get("row_index", -1)), [])) == n_cols
    ]
    total_rows = [
        r
        for r in rows
        if r.get("row_type") in ("total", "grand_total")
        and len(parsed_grid.get(int(r.get("row_index", -1)), [])) == n_cols
    ]

    if data_rows and total_rows and not subtotal_rows:
        tot = total_rows[-1]
        tot_idx = int(tot.get("row_index", -1))
        for c_idx in range(n_cols):
            col_cells = [parsed_grid[int(r["row_index"])][c_idx] for r in data_rows]
            tot_cell = parsed_grid[tot_idx][c_idx]
            if tot_cell.is_illegible or any(pc.is_illegible for pc in col_cells):
                checks.append(
                    CheckResult(
                        rule="vertical_col_sum",
                        status="skipped_illegible",
                        row_index=tot_idx,
                        row_label=tot.get("row_label", ""),
                        col_indices=[c_idx],
                    )
                )
                continue
            if tot_cell.value is None or any(pc.value is None for pc in col_cells):
                continue
            comp = sum(pc.value for pc in col_cells)  # type: ignore[misc]
            diff = comp - tot_cell.value
            checks.append(
                CheckResult(
                    rule="vertical_col_sum",
                    status="pass" if abs(diff) <= tol else "fail",
                    row_index=tot_idx,
                    row_label=tot.get("row_label", ""),
                    col_indices=[c_idx],
                    computed=comp,
                    printed=tot_cell.value,
                    diff=diff,
                )
            )

    return ReconciliationReport(
        n_columns=n_cols,
        n_rows=len(rows),
        width_mismatches=width_mismatches,
        illegible_cells=illegible_cells,
        checks=checks,
    )
