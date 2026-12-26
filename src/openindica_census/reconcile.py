"""Deterministic historical number parsing, ditto expansion, and mathematical reconciliation."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

NIL_RE = re.compile(r"^(?:[.\-—–_…\s]+|nil|blank|neg(?:ligible)?\.?|n\.?)$", re.IGNORECASE)
UNAVAILABLE_RE = re.compile(
    r"^(?:n\.?\s*a\.?|not\s+available\.?|unavailable\.?|(?:information\s+)?not\s+obtainable\.?|\?+)$",
    re.IGNORECASE,
)
NOT_APPLICABLE_RE = re.compile(
    r"^(?:n\.?\s*app\.?|not\s+applicable\.?|inapplicable\.?|x|∞|\$?\\infty\$?|infinity)$",
    re.IGNORECASE,
)
FOOTNOTE_SUFFIX_RE = re.compile(r"([*†‡§‖¶]+)$")
DITTO_PREFIX_RE = re.compile(
    r'^(?:,,|"|“|”|„|\.?do\.?,?|\.?ditto\.?,?)(?:\s+(.+))?$',
    re.IGNORECASE,
)

CURRENCY_HEADER_RE = re.compile(
    r"\b(?:rs\.?|rupees?|income|expenditure|taxation|revenue|cost|ann(?:a|as)?\.?|pies?)\b"
    r"|rs\.?\s*a\.?\s*p\.?",
    re.IGNORECASE,
)
AREA_AGA_HEADER_RE = re.compile(
    r"\ba\.?\s*g\.?\s*a\.?\b|\bacres?\b.*?\bgunthas?\b",
    re.IGNORECASE,
)
NON_ADDITIVE_HEADER_RE = re.compile(
    r"%|\b(?:percent(?:ages?|s)?|per\s+cent|rate|rates|ratio|ratios|average|averages|mean|"
    r"density|proportion|proportions|per\s+head|per\s+sq(?:uare)?|"
    r"number\s+per|"
    r"per\s+(?:100|1,?000|10,?000|mille)|"
    r"(?:100|1,?000|10,?000)\s+of\s+(?:general|total|classified|livelihood)|"
    r"on\s+total\s+(?:[a-z]+\s+){0,2}population|"
    r"total\s*[/,\s]\s*rural\s*[/,\s]\s*urban|"
    r"(?:location|town|village|census|ward|block|enumerator|l\.?c\.?)\s+(?:code|no\.?|number)s?|"
    r"(?:sl|sr|s)\.?\s*no\.?|serial|code)\b",
    re.IGNORECASE,
)

_INTEGER_COUNT_POS_RE = re.compile(
    r"\b(?:persons?|males?|females?|houses?|households?|workers?|cultivators?|labourers?|"
    r"earners?|dependents?|literates?|illiterates?|educated|castes?|tribes?|population|"
    r"inhabitants|villages?|towns?|enclosures?|families)\b",
    re.IGNORECASE,
)
_FRACTIONAL_OR_SCALED_HEADER_RE = re.compile(
    r"%|\b(?:area|sq\.?|square|miles?|km²?|kilomet(?:res?|ers?)|acres?|hectares?|gunthas?|"
    r"per\b|rates?|ratios?|averages?|mean|density|proportions?|000'?s|thousands?|lakhs?|millions?)\b",
    re.IGNORECASE,
)
_LEADING_PAREN_FN_RE = re.compile(r"^\(([a-zA-Z])\)\s*(.+)$")
_PAREN_NEG_RE = re.compile(r"^\(\s*[-−–—]\s*\)\s*(\d[\d,.\s·]*)$")
_LEADING_QUAD_MARK_RE = re.compile(r"^[|\[](?:\s*)(\d[\d,.]*)$")
_LEADING_DOT_SPECK_RE = re.compile(r"^[.·](?:\s+(\d[\d,]*)|(\d{1,3}(?:,\d{2,3})+))$")
PHYSICAL_AREA_HEADER_RE = re.compile(
    r"\b(?:hectares?|acres?|gunthas?|sq\.?\s*(?:miles?|km|kilomet(?:res?|ers?)|m\.?)|"
    r"square\s+(?:miles?|kilomet(?:res?|ers?)|acres?)|km²|km\.?\s*2)\b",
    re.IGNORECASE,
)
_LEAF_NOISE_STRIP_RE = re.compile(
    r"^[\s.…\-—–_:,;|()\[\]{}'\"*†‡§‖¶]+|[\s.…\-—–_:,;|()\[\]{}'\"*†‡§‖¶]+$"
)
_PURE_SEX_CONTINUATION_RE = re.compile(
    r"^[\s.…\-—–_/{}()\[\]|]*\b(?:males?|females?)\b[\s.…\-—–_/{}()\[\]|*†‡§‖¶]*$",
    re.IGNORECASE,
)
_SEX_BRACE_TAIL_RE = re.compile(
    r"(?:[\s.…\-—–_]*[/{()\[\]|]+[\s.…\-—–_]*|\s+[.…]{2,}\s*|\s+[—–]\s*|\s+)"
    r"(?:males?|females?)\b[\s.…\-—–_/{}()\[\]|*†‡§‖¶]*$",
    re.IGNORECASE,
)

RS_A_P_RE = re.compile(r"^(?:Rs\.?\s*)?(-?\d[\d,]*)\s+(\d{1,2})\s+(\d{1,2})$", re.IGNORECASE)
RS_A_RE = re.compile(r"^(?:Rs\.?\s*)?(-?\d[\d,]*)\s+(\d{1,2})$", re.IGNORECASE)
A_G_A_RE = re.compile(r"^(-?\d[\d,]*)\s+(\d{1,2})\s+(\d{1,2})([¼½¾]?)$")
_FRAC_MAP = {"": 0.0, "¼": 0.25, "½": 0.5, "¾": 0.75}
_PCT_SECTION_RE = re.compile(r"%|\b(?:percent(?:ages?|s)?|per\s+cent)\b", re.IGNORECASE)
_NEW_TABLE_SECTION_RE = re.compile(r"^\s*(?:no\.?\s+[ivx\d]+|table|statement|form)\b", re.IGNORECASE)
_DECIMAL_VAL_RE = re.compile(r"\d+[·.]\d+")
UNSEXED_COLON_RE = re.compile(r"^\[unsexed\s*:\s*(.+?)\]$", re.IGNORECASE)
UNSEXED_TAG_RE = re.compile(r"\[unsexed\]", re.IGNORECASE)
SPANNED_TAG_RE = re.compile(r"^\[(?:spanned|straddled)(?:\s*:[^\]]*)?\]$", re.IGNORECASE)

_MALE_WORD_RE = re.compile(r"\bmales?\b", re.IGNORECASE)
_FEMALE_WORD_RE = re.compile(r"\bfemales?\b", re.IGNORECASE)
_TOTAL_WORD_RE = re.compile(r"\btotals?\b", re.IGNORECASE)
_LEADING_NUM_RE = re.compile(r"^\d+\.?\s*")
_TRAILING_PUNCT_RE = re.compile(r"[\s.…\-—–_:]+$")
_AGE_RANGE_RE = re.compile(
    r"(?:above|exceeding)\s+(\d+)\s+.*?(?:not\s+exceeding|up\s+to|and|to)\s+(\d+)",
    re.IGNORECASE,
)
_AGE_UPPER_RE = re.compile(r"(?:not\s+exceeding|up\s+to|under)\s+(\d+)", re.IGNORECASE)
_AGE_LOWER_RE = re.compile(r"(?:above|exceeding|over)\s+(\d+)", re.IGNORECASE)
_STRICT_ROMAN_RE = re.compile(
    r"^m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$",
    re.IGNORECASE,
)
_ROMAN_VALS = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
_UA_HEADER_RE = re.compile(
    r"\b(?:urban\s+agglomeration|u\.?\s*a\.?|town\s+group)\b",
    re.IGNORECASE,
)
_UA_COMP_PREFIX_RE = re.compile(r"^\(\s*([a-zivx]{1,4})\s*\)\s+\S", re.IGNORECASE)

NON_ADDITIVE_TABLE_TITLE_RE = re.compile(
    r"\b(?:sex[-\s]?ratios?|females\s+per\s+1,?000\s+males)\b"
    r"|\b(?:percentage\s+distribution|distribution\s+per\s+cent|proportions?\s+per\s+(?:cent|100|1,?000|10,?000))\b"
    r"|\b(?:distribution|proportion|number)\s+of\s+(?:100|1,?000|10,?000)\s+"
    r"(?:persons?|males?|females?|workers?|population|households?)\b"
    r"|\b(?:literacy|work(?:er)?|growth|birth|death|fertility|mortality|infant)\s+rates?\b"
    r"|\brates?\s+in\s+1[89]\d{2}\b",
    re.IGNORECASE,
)
MIXED_COUNT_AND_RATE_TITLE_RE = re.compile(
    r"\b(?:number|population|actuals?|persons?)\b.*?\band\s+(?:their\s+)?"
    r"(?:percent(?:ages?)?|per\s+cent|proportions?|rates?|ratios?)\b"
    r"|\b(?:actual\s+numbers?|numbers?\s+and\s+(?:percent|proportion|rate))",
    re.IGNORECASE,
)
_EXPLICIT_COUNT_SUPERHEADER_RE = re.compile(
    r"^\s*(?:actual\b|number\s+of\b|total\s+number\s+of\b)",
    re.IGNORECASE,
)

_TOTAL_TOP_GROUPS = frozenset(
    {
        "total",
        "grand total",
        "all religions",
        "population of all religions",
        "total population",
        "all classes",
        "all castes",
        "total of all religions",
        "all communities",
    }
)

_TIGHT_VERTICAL_RULES = frozenset(
    {
        "vertical_entity_mf_total",
        "vertical_approx_sexual_split",
        "vertical_sex_stratified_total",
        "vertical_tru_total",
        "vertical_ua_subcomponent_sum",
    }
)


@dataclass(frozen=True)
class ParsedCell:
    raw: str
    value: float | None
    is_nil: bool = False
    is_illegible: bool = False
    footnote_marker: str | None = None
    currency_unit: str | None = None
    is_straddled: bool = False
    is_spanned_placeholder: bool = False
    is_unavailable: bool = False
    is_not_applicable: bool = False
    is_blank: bool = False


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
    row_indices: list[int] = field(default_factory=list)


@dataclass
class ReconciliationReport:
    n_columns: int
    n_rows: int
    width_mismatches: list[int]
    illegible_cells: list[tuple[int, int, str]]
    checks: list[CheckResult]
    printed_col_continuity: dict[str, Any] = field(default_factory=dict)
    blank_coords: set[tuple[int, int]] = field(default_factory=set)

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.status == "pass")

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c.status == "fail")

    @property
    def pass_rate(self) -> float | None:
        denom = self.passed + self.failed
        return None if denom == 0 else self.passed / denom

    @property
    def status(self) -> str:
        denom = self.passed + self.failed
        if denom == 0:
            return "unchecked"
        return "pass" if self.failed == 0 else "fail"

    @property
    def checked_coords(self) -> set[tuple[int, int]]:
        coords: set[tuple[int, int]] = set()
        for c in self.checks:
            if c.status not in ("pass", "fail"):
                continue
            rows_involved: set[int] = set(c.row_indices) if c.row_indices else set()
            if c.row_index is not None:
                rows_involved.add(c.row_index)
            for ri in rows_involved:
                for ci in c.col_indices:
                    if (ri, ci) not in self.blank_coords:
                        coords.add((ri, ci))
        return coords

    @property
    def failed_coords(self) -> set[tuple[int, int]]:
        coords: set[tuple[int, int]] = set()
        for c in self.checks:
            if c.status != "fail":
                continue
            if not c.rule.startswith("vertical_") or c.rule in _TIGHT_VERTICAL_RULES:
                rows_involved: set[int] = set(c.row_indices) if c.row_indices else set()
                if c.row_index is not None:
                    rows_involved.add(c.row_index)
            else:
                rows_involved = {c.row_index} if c.row_index is not None else set()
            for ri in rows_involved:
                for ci in c.col_indices:
                    if (ri, ci) not in self.blank_coords:
                        coords.add((ri, ci))
        return coords

    def to_dict(self) -> dict[str, Any]:
        pr = self.pass_rate
        return {
            "n_columns": self.n_columns,
            "n_rows": self.n_rows,
            "status": self.status,
            "width_mismatches": self.width_mismatches,
            "illegible_count": len(self.illegible_cells),
            "illegible_cells": [
                {"row_index": r, "col_index": c, "raw": raw} for r, c, raw in self.illegible_cells
            ],
            "checks_passed": self.passed,
            "checks_failed": self.failed,
            "checks_skipped_illegible": sum(
                1 for c in self.checks if c.status == "skipped_illegible"
            ),
            "pass_rate": None if pr is None else round(pr, 4),
            "checked_cells_count": len(self.checked_coords),
            "failed_cells_count": len(self.failed_coords),
            "printed_col_continuity": self.printed_col_continuity,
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


def _strip_footnote(text: str) -> tuple[str, str | None]:
    m_fn = FOOTNOTE_SUFFIX_RE.search(text)
    if not m_fn:
        return text, None
    return text[: m_fn.start()].strip(), m_fn.group(1)


def is_area_aga_column(col: dict[str, Any]) -> bool:
    """Return True if column headers or unit metadata indicate Bombay A. G. A. (Acres, Gunthas, Annas)."""
    hdr = " > ".join(str(h) for h in (col.get("header_path") or []))
    unit = str(col.get("unit") or "")
    combined = f"{hdr} {unit}".strip()
    return bool(AREA_AGA_HEADER_RE.search(combined))


def is_currency_column(col: dict[str, Any]) -> bool:
    """Return True if column headers or unit metadata indicate Rs. a. p. currency values."""
    if is_area_aga_column(col):
        return False
    hdr = " > ".join(str(h) for h in (col.get("header_path") or []))
    unit = str(col.get("unit") or "")
    combined = f"{hdr} {unit}".strip()
    return bool(CURRENCY_HEADER_RE.search(combined))


def is_non_additive_column(col: dict[str, Any]) -> bool:
    """Return True if column headers represent rates, percentages, ratios, or averages."""
    hdr = " > ".join(str(h) for h in (col.get("header_path") or []))
    return bool(NON_ADDITIVE_HEADER_RE.search(hdr))


def is_non_additive_table(table_title: str, columns: list[dict[str, Any]]) -> bool:
    """Return True if the entire table presents rates, sex-ratios, percentages, or per-1,000 proportions."""
    title = " ".join(str(table_title or "").split())
    if not title or not NON_ADDITIVE_TABLE_TITLE_RE.search(title):
        return False
    if MIXED_COUNT_AND_RATE_TITLE_RE.search(title):
        return False
    for col in columns:
        hp = [str(h).strip() for h in (col.get("header_path") or []) if str(h).strip()]
        if hp and _EXPLICIT_COUNT_SUPERHEADER_RE.search(hp[0]):
            return False
    return True


def is_physical_area_column(col: dict[str, Any], table_title: str = "") -> bool:
    """Return True if column represents additive physical/decimal area (hectares, acres, Km², Sq. miles)."""
    if is_non_additive_column(col) or is_area_aga_column(col) or is_currency_column(col):
        return False
    hdr = " > ".join(str(h) for h in (col.get("header_path") or []))
    unit = str(col.get("unit") or "")
    combined = f"{hdr} {unit}".strip()
    if PHYSICAL_AREA_HEADER_RE.search(combined):
        return True
    low = combined.lower()
    return bool(
        ("area" in low or "land use" in low) and PHYSICAL_AREA_HEADER_RE.search(table_title)
    )


def is_integer_count_column(col: dict[str, Any]) -> bool:
    """Return True if column strictly represents discrete integer counts (persons, houses, workers)."""
    if is_non_additive_column(col) or is_currency_column(col) or is_area_aga_column(col):
        return False
    hdr = " > ".join(str(h) for h in (col.get("header_path") or []))
    unit = str(col.get("unit") or "")
    combined = f"{hdr} {unit}".strip()
    if _FRACTIONAL_OR_SCALED_HEADER_RE.search(combined):
        return False
    return bool(_INTEGER_COUNT_POS_RE.search(combined))


def parse_census_number(
    raw: str,
    is_currency: bool | None = None,
    is_area_aga: bool = False,
    is_integer_count: bool = False,
) -> ParsedCell:
    """Parse a historical Census cell handling Rs.a.p., A.G.A., straddled tags, nil leaders, and [illegible]."""
    s = str(raw).strip()
    if not s:
        return ParsedCell(raw=raw, value=0.0, is_nil=True, is_blank=True)
    if "[illegible]" in s.lower():
        return ParsedCell(raw=raw, value=None, is_illegible=True)

    lead_fn: str | None = None
    m_pfn = _LEADING_PAREN_FN_RE.match(s)
    if m_pfn:
        lead_fn = f"({m_pfn.group(1)})"
        s = m_pfn.group(2).strip()

    s_no_fn, tail_fn = _strip_footnote(s)
    fn_marker = f"{lead_fn or ''}{tail_fn or ''}" or None

    if SPANNED_TAG_RE.match(s_no_fn):
        return ParsedCell(
            raw=raw,
            value=None,
            footnote_marker=fn_marker,
            is_straddled=True,
            is_spanned_placeholder=True,
        )

    m_unsexed_colon = UNSEXED_COLON_RE.match(s_no_fn)
    if m_unsexed_colon or UNSEXED_TAG_RE.search(s_no_fn):
        inner = (
            m_unsexed_colon.group(1).strip()
            if m_unsexed_colon
            else UNSEXED_TAG_RE.sub("", s_no_fn).strip()
        )
        if not inner:
            return ParsedCell(
                raw=raw,
                value=None,
                footnote_marker=fn_marker,
                is_straddled=True,
            )
        parsed_inner = parse_census_number(
            inner,
            is_currency=is_currency,
            is_area_aga=is_area_aga,
            is_integer_count=is_integer_count,
        )
        combined_fn = (
            f"{parsed_inner.footnote_marker or ''}{fn_marker or ''}" or None
        )
        return ParsedCell(
            raw=raw,
            value=parsed_inner.value,
            is_nil=parsed_inner.is_nil,
            is_illegible=parsed_inner.is_illegible,
            footnote_marker=combined_fn,
            currency_unit=parsed_inner.currency_unit,
            is_straddled=True,
            is_spanned_placeholder=parsed_inner.is_spanned_placeholder,
        )

    if not s_no_fn or NIL_RE.match(s_no_fn):
        return ParsedCell(raw=raw, value=0.0, is_nil=True, footnote_marker=fn_marker)

    if UNAVAILABLE_RE.match(s_no_fn):
        return ParsedCell(raw=raw, value=None, is_unavailable=True, footnote_marker=fn_marker)

    if NOT_APPLICABLE_RE.match(s_no_fn):
        return ParsedCell(raw=raw, value=None, is_not_applicable=True, footnote_marker=fn_marker)

    m_pneg = _PAREN_NEG_RE.match(s_no_fn)
    s_signed = f"-{m_pneg.group(1).strip()}" if m_pneg else s_no_fn
    s_clean = s_signed.replace("·", ".").replace("−", "-").strip()
    m_quad = _LEADING_QUAD_MARK_RE.match(s_clean)
    if m_quad:
        s_clean = m_quad.group(1).strip()
    m_speck = _LEADING_DOT_SPECK_RE.match(s_clean)
    if m_speck:
        # Stray JBIG2/dot-leader speck before whitespace or comma-grouped thousands (e.g. `. 2,938`)
        s_clean = (m_speck.group(1) or m_speck.group(2) or "").strip()
    if re.match(r"^-?\d{1,3}(?:\.\d{3})+,\d{2,3}$", s_clean):
        # Typographical period printed in place of a thousands comma before another comma
        # (e.g. `38.116,082` on 1981 PCA p. 21 West Bengal Non-workers).
        s_clean = s_clean.replace(".", ",")
    elif is_integer_count and re.match(r"^-?\d{1,3}(?:,\d{2,3})*\.\d{3}$", s_clean):
        # Typographical period printed in place of a thousands comma on a strictly discrete integer
        # count column (e.g. `55.157` houses or `2,907.911` female workers on 1981 PCA).
        s_clean = s_clean.replace(".", ",")

    if is_area_aga:
        m_aga = A_G_A_RE.match(s_clean)
        if m_aga:
            acres_str, g_str, a_str, a_frac = (
                m_aga.group(1),
                m_aga.group(2),
                m_aga.group(3),
                m_aga.group(4),
            )
            gunthas = int(g_str)
            annas = int(a_str) + _FRAC_MAP.get(a_frac, 0.0)
            if 0 <= gunthas < 40 and 0.0 <= annas < 16.0:
                acres = int(acres_str.replace(",", ""))
                sign = -1 if acres_str.startswith("-") else 1
                val = round(sign * (abs(acres) + gunthas / 40.0 + annas / 640.0), 6)
                return ParsedCell(
                    raw=raw,
                    value=val,
                    footnote_marker=fn_marker,
                    currency_unit="A.G.A.",
                )

    if not is_area_aga and is_currency is not False:
        m_rap = RS_A_P_RE.match(s_clean)
        if m_rap:
            rupees_str, a_str, p_str = m_rap.group(1), m_rap.group(2), m_rap.group(3)
            annas, pies = int(a_str), int(p_str)
            if 0 <= annas < 16 and 0 <= pies < 12:
                rupees = int(rupees_str.replace(",", ""))
                sign = -1 if rupees_str.startswith("-") else 1
                val = round(sign * (abs(rupees) + annas / 16.0 + pies / 192.0), 6)
                return ParsedCell(
                    raw=raw,
                    value=val,
                    footnote_marker=fn_marker,
                    currency_unit="Rs.a.p.",
                )

    if is_currency is True:
        m_ra = RS_A_RE.match(s_clean)
        if m_ra:
            rupees_str, a_str = m_ra.group(1), m_ra.group(2)
            annas = int(a_str)
            if 0 <= annas < 16:
                rupees = int(rupees_str.replace(",", ""))
                sign = -1 if rupees_str.startswith("-") else 1
                val = round(sign * (abs(rupees) + annas / 16.0), 6)
                return ParsedCell(
                    raw=raw,
                    value=val,
                    footnote_marker=fn_marker,
                    currency_unit="Rs.a.p.",
                )
        s_clean = re.sub(r"^Rs\.?\s*", "", s_clean, flags=re.IGNORECASE)

    norm = s_clean.replace(",", "").replace(" ", "")
    try:
        return ParsedCell(
            raw=raw,
            value=float(norm),
            footnote_marker=fn_marker,
            currency_unit="Rs.a.p." if is_currency is True else None,
        )
    except ValueError:
        return ParsedCell(raw=raw, value=None, footnote_marker=fn_marker)


def expand_ditto_label(
    row_label: str,
    prev_prefix: str | None,
    *,
    row_type: str | None = None,
) -> tuple[str, str | None]:
    """Expand leading ditto marks (e.g. ',, Múrmi', 'Do. Camp*', 'Do, II') for the Tidy layer."""
    s = str(row_label or "").strip()
    if row_type in ("section_header", "subtotal", "total", "grand_total"):
        return s, None

    s_clean = _strip_label_dots(s)
    if not s_clean:
        # Preserve active entity prefix across unlabelled Female brace partner rows in 2-row 1872 blocks
        return s, prev_prefix
    if re.match(r"^(?:grand\s+|sub[-\s]?)?tot(?:als?)?\b", s_clean, re.IGNORECASE):
        return s, None
    if _PURE_SEX_CONTINUATION_RE.match(s):
        return s, prev_prefix

    m = DITTO_PREFIX_RE.match(s)
    if m:
        raw_suffix = (m.group(1) or "").strip()
        if not prev_prefix:
            return s, None
        if not raw_suffix:
            return prev_prefix, prev_prefix
        clean_suffix = _strip_label_dots(raw_suffix)
        if re.fullmatch(r"[IVXLCDM]+\.?", clean_suffix):
            return f"{prev_prefix} {clean_suffix.rstrip('.')}", prev_prefix
        return f"{prev_prefix}, {raw_suffix}", prev_prefix

    # Strip trailing 2-row brace sex qualifiers ('1. Nagar .. { Males ..', '1. Ahmedabad City / Females')
    entity_base = _strip_label_dots(_SEX_BRACE_TAIL_RE.sub("", s_clean)).strip()
    if not entity_base:
        return s, prev_prefix

    if "," in entity_base:
        cand = _strip_label_dots(entity_base.split(",", 1)[0]).strip()
        if not cand or DITTO_PREFIX_RE.match(cand):
            return s, prev_prefix
        return s, cand

    m_rom_cls = re.match(
        r"^(.+?\b(?:class|part|division|category|group|grade|tier|stage|type))\s+[IVXLCDM]+\.?$",
        entity_base,
        re.IGNORECASE,
    )
    if m_rom_cls:
        return s, m_rom_cls.group(1).strip()

    m_place = re.match(
        r"^(.+\S)\s+(?:city|town|taluka|talooka|suburbs?|cantonment|camp|station)\b[*†‡§‖¶.]*$",
        entity_base,
        re.IGNORECASE,
    )
    if m_place and not re.fullmatch(r"\d+\.?", m_place.group(1).strip()):
        return s, _strip_label_dots(m_place.group(1)).strip()

    return s, entity_base


def _norm_hdr_token(text: str) -> str:
    s = " ".join(str(text or "").split()).lower()
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    return s


def _leaf_header(col: dict[str, Any]) -> str:
    hp = col.get("header_path") or []
    if not hp:
        return ""
    s = " ".join(str(hp[-1] or "").split()).lower()
    return _LEAF_NOISE_STRIP_RE.sub("", s).strip()


def _parent_header(col: dict[str, Any]) -> str:
    hp = col.get("header_path") or []
    return " > ".join(_norm_hdr_token(h) for h in hp[:-1])


def _norm_sub_segment(seg: str) -> str:
    s = _norm_hdr_token(seg)
    s = s.replace("years of agr", "years of age")
    if s == "male":
        return "males"
    if s == "female":
        return "females"
    if s in ("persons", "both sexes"):
        return "total"
    return s


def _canonical_leaf_metric(leaf: str) -> str:
    s = _norm_hdr_token(leaf)
    if s in ("no. of persons", "number of persons", "no of persons", "persons"):
        return "num_persons"
    if "unable" in s and "read and write" in s:
        return "num_illiterate"
    if "not actually under instruction" in s and "able" in s:
        return "num_literate_not_school"
    if "under instruction" in s and "able" not in s and "can read" not in s:
        return "num_under_instruction"
    if ("able to read and write" in s or "can read and write" in s) and "percentage" not in s:
        return "num_literate"
    if s in ("male", "males"):
        return "males"
    if s in ("female", "females"):
        return "females"
    if s in ("total", "both sexes"):
        return "total"
    return s


def detect_mf_total_triples(columns: list[dict[str, Any]]) -> list[tuple[int, int, int]]:
    """Detect adjacent `(Males, Females, Total)` OR `(Persons/Total, Males, Females)` triples.

    Always returns `(male_col_idx, female_col_idx, total_col_idx)`.
    """
    triples: list[tuple[int, int, int]] = []
    tot_tokens = ("total", "persons", "person", "both sexes")
    male_tokens = ("male", "males")
    female_tokens = ("female", "females")
    i = 0
    while i <= len(columns) - 3:
        if any(is_non_additive_column(columns[k]) for k in (i, i + 1, i + 2)):
            i += 1
            continue
        h0 = _leaf_header(columns[i])
        h1 = _leaf_header(columns[i + 1])
        h2 = _leaf_header(columns[i + 2])
        p0 = _parent_header(columns[i])
        p1 = _parent_header(columns[i + 1])
        p2 = _parent_header(columns[i + 2])
        if p0 == p1 == p2:
            if h0 in male_tokens and h1 in female_tokens and h2 in tot_tokens:
                triples.append((i, i + 1, i + 2))
                i += 3
                continue
            if h0 in tot_tokens and h1 in male_tokens and h2 in female_tokens:
                triples.append((i + 1, i + 2, i))
                i += 3
                continue
        i += 1
    return triples


def detect_split_total_groups(columns: list[dict[str, Any]]) -> list[tuple[int, list[int]]]:
    """Detect hierarchical (Total X = Part1 X + Part2 X) splits with non-empty super-prefix.

    Never matches top-level groups when `super_prefix == ""` (those are handled separately
    by `detect_cross_religion_groups` only on complete/stitched tables).
    """
    groups: list[tuple[int, list[int]]] = []
    for idx, col in enumerate(columns):
        if is_non_additive_column(col):
            continue
        leaf = _leaf_header(col)
        parent = _parent_header(col)
        if leaf in ("male", "males", "female", "females", "total", "persons") and parent.endswith(
            "total"
        ):
            super_prefix = parent[: -len("total")].rstrip(" >")
            if not super_prefix:
                continue
            parts = [
                j
                for j, other in enumerate(columns)
                if j != idx
                and not is_non_additive_column(other)
                and _leaf_header(other) == leaf
                and _parent_header(other).startswith(super_prefix)
                and not _parent_header(other).endswith("total")
            ]
            if len(parts) >= 2:
                groups.append((idx, parts))
    return groups


def detect_literacy_breakdown_groups(
    columns: list[dict[str, Any]],
) -> list[tuple[int, list[int]]]:
    """Detect Bombay Form No. III literacy splits (No. of persons == Under instruction + Able + Unable)."""
    by_parent: dict[str, list[int]] = {}
    for idx, col in enumerate(columns):
        if is_non_additive_column(col):
            continue
        parent = _parent_header(col)
        if parent:
            by_parent.setdefault(parent, []).append(idx)

    groups: list[tuple[int, list[int]]] = []
    for col_idxs in by_parent.values():
        if len(col_idxs) < 3:
            continue
        tot_candidates = [
            i for i in col_idxs if _canonical_leaf_metric(_leaf_header(columns[i])) == "num_persons"
        ]
        if len(tot_candidates) != 1:
            continue
        tot_i = tot_candidates[0]
        parts = [
            i
            for i in col_idxs
            if i != tot_i
            and _canonical_leaf_metric(_leaf_header(columns[i]))
            in ("num_under_instruction", "num_literate_not_school", "num_illiterate")
        ]
        if len(parts) >= 2 and len(parts) == len(col_idxs) - 1:
            groups.append((tot_i, parts))
    return groups


_NON_EXHAUSTIVE_POP_SUBSET_RE = re.compile(
    r"\b(?:scheduled\s+castes?|scheduled\s+tribes?|s\.?\s*c\.?|s\.?\s*t\.?|"
    r"literates?|illiterates?|educated|workers?|non[-\s]?workers?|cultivators?|labourers?|"
    r"houseless|institutional|disabled|infirm|blind|deaf|dumb|lepers?|idiots?|insane|"
    r"municipal\s+income|municipal\s+expenditure|gross\s+municipal|income|expenditure|taxation)\b",
    re.IGNORECASE,
)
_NAMED_RELIGION_RE = re.compile(
    r"\b(?:hindoos?|hindooes|hindus?|mahomedans?|mahommedans?|muhammadans?|mussulmans?|muslims?|"
    r"christians?|sikhs?|buddhists?|jains?|parsis?|parsees?|zoroastrians?|jews?)\b",
    re.IGNORECASE,
)
_RESIDUAL_RELIGION_RE = re.compile(
    r"\b(?:others?|other\s+religions?|all\s+other|religion\s+not\s+stated)\b",
    re.IGNORECASE,
)
_CONTD_MARKER_RE = re.compile(r"\b(?:contd\.?|continued)\b", re.IGNORECASE)
_ALL_ATOMIC_PCA_CATS = frozenset(
    {"I", "II", "III", "IV", "V(a)", "V(b)", "VI", "VII", "VIII", "IX"}
)
_PCA_ROMAN_ORDER = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX")


def _is_unclosed_partial_religion_partition(
    candidate_groups: set[str],
    tot_idx: int,
    part_indices: list[int],
    has_printed_nums: bool,
    has_contd_marker: bool,
) -> bool:
    """Return True if a religion partition lacks a residual 'other*' column on a left-Total partial spread."""
    if not any(_NAMED_RELIGION_RE.search(g) for g in candidate_groups):
        return False
    if any(_RESIDUAL_RELIGION_RE.search(g) for g in candidate_groups):
        return False
    return bool(
        part_indices
        and tot_idx < min(part_indices)
        and (has_contd_marker or has_printed_nums or len(candidate_groups) >= 4)
    )


def _extract_pca_worker_cats(col: dict[str, Any]) -> frozenset[str]:
    """Return atomic industrial worker categories (`I..IX`, splitting `V` into `V(a)`/`V(b)`) covered by `col`."""
    if is_non_additive_column(col):
        return frozenset()
    hp = [str(h).strip() for h in (col.get("header_path") or []) if str(h).strip()]
    if len(hp) < 2:
        return frozenset()
    parent_raw = " / ".join(hp[:-1])
    parent_low = parent_raw.lower()
    if re.search(
        r"\b(?:non[-\s]?workers?|marginal\s+workers?|total\s+(?:main\s+)?workers?)\b",
        parent_low,
    ):
        return frozenset()

    # 1. Bracketed / range multi-category header (e.g. 'Other workers [III, IV, V(b) and VI to IX]')
    for m_brk in re.finditer(r"\[([^\]]+)\]|\(([^)]+(?:to|—|–|-)[^)]+)\)", parent_raw):
        inner = (m_brk.group(1) or m_brk.group(2) or "").upper()
        found: set[str] = set()
        for m_rng in re.finditer(
            r"\b(I|II|III|IV|V|VI|VII|VIII|IX)\s*(?:TO|—|–|-)\s*(I|II|III|IV|V|VI|VII|VIII|IX)\b",
            inner,
        ):
            s_idx = _PCA_ROMAN_ORDER.index(m_rng.group(1))
            e_idx = _PCA_ROMAN_ORDER.index(m_rng.group(2))
            if s_idx <= e_idx:
                for r_tok in _PCA_ROMAN_ORDER[s_idx : e_idx + 1]:
                    if r_tok == "V":
                        found.update(("V(a)", "V(b)"))
                    else:
                        found.add(r_tok)
        if re.search(r"\bV\s*\(\s*A\s*\)", inner):
            found.add("V(a)")
        if re.search(r"\bV\s*\(\s*B\s*\)", inner):
            found.add("V(b)")
        inner_stripped = re.sub(r"\bV\s*\(\s*[AB]\s*\)", "", inner)
        for m_tok in re.finditer(r"\b(I|II|III|IV|V|VI|VII|VIII|IX)\b", inner_stripped):
            tok = m_tok.group(1)
            if tok == "V":
                found.update(("V(a)", "V(b)"))
            else:
                found.add(tok)
        if len(found) >= 2:
            return frozenset(found)

    # 2. Explicit V(a) / V(b) household vs non-household manufacturing split (1971/1981/1991)
    if re.search(r"\bv\s*\(\s*a\s*\)", parent_low) or (
        re.search(r"\bv\b", parent_low) and re.search(r"\(\s*a\s*\)", parent_low)
    ):
        return frozenset({"V(a)"})
    if re.search(r"\bv\s*\(\s*b\s*\)", parent_low) or (
        re.search(r"\bv\b", parent_low) and re.search(r"\(\s*b\s*\)", parent_low)
    ):
        return frozenset({"V(b)"})

    # 3. Single industrial category I..IX
    if not re.search(
        r"\b(?:workers?|cultivators?|agricultural|livestock|forestry|mining|quarrying|"
        r"household|manufacturing|construction|trade|commerce|transport|storage|services?)\b",
        parent_low,
    ):
        return frozenset()
    for seg in hp[:-1]:
        m_rom = re.search(
            r"(?:^\s*(I|II|III|IV|V|VI|VII|VIII|IX)\b|\(\s*(I|II|III|IV|V|VI|VII|VIII|IX)\s*\))",
            seg.strip(),
        )
        if m_rom:
            tok = m_rom.group(1) or m_rom.group(2)
            if tok == "V":
                return frozenset({"V(a)", "V(b)"})
            return frozenset({tok})
    return frozenset()


def detect_pca_cross_spread_groups(columns: list[dict[str, Any]]) -> list[tuple[int, list[int]]]:
    """Detect cross-spread PCA activity (`Pop == Workers + [Marginal +] Non-workers`) and `Workers == sum(I..IX)`."""
    if len(columns) < 3:
        return []

    groups: list[tuple[int, list[int]]] = []
    for sex_key in ("total", "males", "females"):
        pop_cols: list[int] = []
        tot_w_cols: list[int] = []
        main_w_cols: list[int] = []
        marg_w_cols: list[int] = []
        non_w_cols: list[int] = []
        cat_cols: list[tuple[int, frozenset[str]]] = []

        for idx, col in enumerate(columns):
            if is_non_additive_column(col):
                continue
            hp = [str(h).strip() for h in (col.get("header_path") or []) if str(h).strip()]
            if not hp:
                continue
            leaf_sex = _norm_sub_segment(_leaf_header(col))
            if leaf_sex != sex_key:
                continue
            parent_low = " / ".join(hp[:-1]).lower() if len(hp) >= 2 else hp[0].lower()
            top_norm = _norm_hdr_token(hp[0])

            if len(hp) == 2 and top_norm.startswith("total population"):
                pop_cols.append(idx)
            elif re.search(r"\bnon[-\s]?workers?\b", parent_low):
                non_w_cols.append(idx)
            elif re.search(r"\bmarginal\s+workers?\b", parent_low):
                marg_w_cols.append(idx)
            elif re.search(r"\btotal\s+main\s+workers?\b", parent_low) or (
                len(hp) == 2 and re.fullmatch(r"main\s+workers?", top_norm)
            ):
                main_w_cols.append(idx)
            elif re.search(r"\btotal\s+workers?\b", parent_low):
                tot_w_cols.append(idx)
            else:
                cats = _extract_pca_worker_cats(col)
                if cats:
                    cat_cols.append((idx, cats))

        if len(pop_cols) == 1 and len(non_w_cols) == 1:
            if len(tot_w_cols) == 1:
                groups.append((pop_cols[0], [tot_w_cols[0], non_w_cols[0]]))
            elif len(main_w_cols) == 1 and len(marg_w_cols) == 1:
                groups.append((pop_cols[0], [main_w_cols[0], marg_w_cols[0], non_w_cols[0]]))

        if len(tot_w_cols) == 1 and len(main_w_cols) == 1 and len(marg_w_cols) == 1:
            groups.append((tot_w_cols[0], [main_w_cols[0], marg_w_cols[0]]))

        w_target = (
            tot_w_cols[0]
            if len(tot_w_cols) == 1
            else (main_w_cols[0] if len(main_w_cols) == 1 else None)
        )
        if w_target is not None and cat_cols:
            union_cats: set[str] = set()
            total_cat_len = 0
            for _, cset in cat_cols:
                union_cats.update(cset)
                total_cat_len += len(cset)
            if total_cat_len == len(union_cats) and union_cats == _ALL_ATOMIC_PCA_CATS:
                groups.append((w_target, [ci for ci, _ in cat_cols]))

    return groups


def _is_total_top_token(tok: str) -> bool:
    return tok in _TOTAL_TOP_GROUPS or tok.startswith(("population of all ", "total population"))


def _strip_total_prefix_sub(col: dict[str, Any], prefix_len: int) -> tuple[str, tuple[str, ...]] | None:
    hp = [_norm_hdr_token(h) for h in (col.get("header_path") or [])]
    if len(hp) <= prefix_len:
        return None
    rem = hp[prefix_len:]
    head = rem[0]
    if _is_total_top_token(head):
        if len(rem) < 2:
            return None
        return head, tuple(_norm_sub_segment(x) for x in rem[1:])
    if head.startswith("total "):
        rest = head[len("total ") :].strip()
        return "total", tuple(_norm_sub_segment(x) for x in [rest, *rem[1:]])
    return None


def detect_cross_religion_groups(
    columns: list[dict[str, Any]],
    *,
    table_title: str = "",
    footnotes: list[str] | None = None,
) -> list[tuple[int, list[int]]]:
    """Detect top-level / shared-prefix cross-religion & cross-group totals (II.A, III.A, Towns, C-9)."""
    if len(columns) < 3:
        return []

    has_printed_nums = any(str(c.get("printed_col_num") or "").strip() for c in columns)
    meta_text = " ".join([table_title, *(str(f) for f in (footnotes or []))])
    has_contd_marker = bool(_CONTD_MARKER_RE.search(meta_text))

    # Check if columns share a non-total outer prefix (e.g. 'Details of Population.')
    first_tokens = {
        _norm_hdr_token(c["header_path"][0])
        for c in columns
        if len(c.get("header_path") or []) >= 2
    }
    candidate_prefixes = [0]
    if len(first_tokens) == 1:
        only_first = next(iter(first_tokens))
        if not _is_total_top_token(only_first):
            candidate_prefixes.append(1)

    groups: list[tuple[int, list[int]]] = []
    seen_targets: set[int] = set()

    for pref_len in candidate_prefixes:
        mode_a_cands: list[tuple[int, list[int], set[str], tuple[str, ...]]] = []
        mode_b_cands: list[tuple[int, list[int], set[str]]] = []

        # Collect Mode A & Mode B candidates first so partial subset matches (missing a superheader
        # or spine-clipped religion group) do not assert incomplete cross-religion equalities.
        for idx, col in enumerate(columns):
            if idx in seen_targets or is_non_additive_column(col):
                continue
            parsed_tot = _strip_total_prefix_sub(col, pref_len)
            if parsed_tot is None:
                continue
            _, tot_sub = parsed_tot
            tot_hp = [_norm_hdr_token(h) for h in (col.get("header_path") or [])]
            tot_pref = tuple(tot_hp[:pref_len])

            # Mode A: exact sub-header match (II.A, Population in Towns, Statement B)
            exact_parts: list[int] = []
            exact_groups: set[str] = set()
            for j, other in enumerate(columns):
                if j == idx or is_non_additive_column(other):
                    continue
                ohp = [_norm_hdr_token(h) for h in (other.get("header_path") or [])]
                if len(ohp) < pref_len + 2 or tuple(ohp[:pref_len]) != tot_pref:
                    continue
                o_top = ohp[pref_len]
                if _is_total_top_token(o_top) or o_top.startswith("total "):
                    continue
                if _NON_EXHAUSTIVE_POP_SUBSET_RE.search(o_top):
                    continue
                o_sub = tuple(_norm_sub_segment(x) for x in ohp[pref_len + 1 :])
                if o_sub == tot_sub:
                    exact_parts.append(j)
                    exact_groups.add(o_top)

            if (
                len(exact_groups) >= 2
                and exact_groups != {"christians", "others"}
                and not _is_unclosed_partial_religion_partition(
                    exact_groups, idx, exact_parts, has_printed_nums, has_contd_marker
                )
            ):
                mode_a_cands.append((idx, exact_parts, exact_groups, tot_sub))
                continue

            # Mode B: cross-bucket leaf metric match (III.A: 5 religions x 3 age buckets -> Total Pop)
            if len(tot_sub) == 1:
                tot_metric = _canonical_leaf_metric(tot_sub[0])
                if tot_metric in ("num_persons", "num_literate", "males", "females"):
                    by_group: dict[str, list[tuple[int, str]]] = {}
                    for j, other in enumerate(columns):
                        if j == idx or is_non_additive_column(other):
                            continue
                        ohp = [_norm_hdr_token(h) for h in (other.get("header_path") or [])]
                        if len(ohp) != len(tot_hp) + 1 or tuple(ohp[:pref_len]) != tot_pref:
                            continue
                        o_top = ohp[pref_len]
                        if _is_total_top_token(o_top) or o_top.startswith("total "):
                            continue
                        if _NON_EXHAUSTIVE_POP_SUBSET_RE.search(o_top):
                            continue
                        if _canonical_leaf_metric(ohp[-1]) == tot_metric:
                            bucket = _norm_sub_segment(ohp[-2])
                            by_group.setdefault(o_top, []).append((j, bucket))

                    if (
                        len(by_group) >= 2
                        and set(by_group) != {"christians", "others"}
                        and all(len({b for _, b in v}) == len(v) for v in by_group.values())
                        and not _is_unclosed_partial_religion_partition(
                            set(by_group),
                            idx,
                            [j for items in by_group.values() for j, _ in items],
                            has_printed_nums,
                            has_contd_marker,
                        )
                    ):
                        part_indices = [j for items in by_group.values() for j, _ in items]
                        mode_b_cands.append((idx, part_indices, set(by_group)))

        max_a = max((len(g) for _, _, g, _ in mode_a_cands), default=0)
        for idx, parts, egroups, tsub in mode_a_cands:
            if len(egroups) < max_a:
                continue
            # Also skip if an ungrouped single-level column shares this exact leaf subheader
            # (indicates a religion column lost its superheader prefix in OCR/tiling).
            has_orphan = False
            if len(tsub) == 1:
                for j, other in enumerate(columns):
                    if j == idx or j in parts or is_non_additive_column(other):
                        continue
                    ohp = [_norm_hdr_token(h) for h in (other.get("header_path") or [])]
                    if len(ohp) == 1 and _norm_sub_segment(ohp[0]) == tsub[0]:
                        has_orphan = True
                        break
            if not has_orphan:
                groups.append((idx, parts))
                seen_targets.add(idx)

        max_b = max((len(g) for _, _, g in mode_b_cands), default=0)
        for idx, parts, bgroups in mode_b_cands:
            if len(bgroups) < max_b:
                continue
            groups.append((idx, parts))
            seen_targets.add(idx)

    # Also detect standalone Total Population == Total Males + Total Females (e.g. Statement B)
    tot_pop_cols = [
        i
        for i, c in enumerate(columns)
        if i not in seen_targets
        and not is_non_additive_column(c)
        and len(c.get("header_path") or []) == 1
        and _norm_hdr_token(c["header_path"][0]) in ("total population", "total")
    ]
    if len(tot_pop_cols) == 1:
        tp_idx = tot_pop_cols[0]
        m_cols = [
            i
            for i, c in enumerate(columns)
            if not is_non_additive_column(c) and _leaf_header(c) in ("total male", "total males")
        ]
        f_cols = [
            i
            for i, c in enumerate(columns)
            if not is_non_additive_column(c)
            and _leaf_header(c) in ("total female", "total females")
        ]
        if len(m_cols) == 1 and len(f_cols) == 1:
            groups.append((tp_idx, [m_cols[0], f_cols[0]]))

    return groups


def _pct_leaf_partition_bucket(col: dict[str, Any]) -> str:
    leaf = _leaf_header(col)
    if "houses" in leaf or "inhabitants of houses" in leaf:
        return "houses"
    if leaf in ("male", "males", "female", "females") or leaf.startswith(("of male", "of female")):
        return "sex"
    return "general"


def detect_percentage_groups(columns: list[dict[str, Any]]) -> list[list[int]]:
    """Detect contiguous groups of >= 4 columns sharing a percentage-distribution parent & partition."""
    groups: list[list[int]] = []
    cur_key: tuple[str, str] | None = None
    cur_cols: list[int] = []
    for idx, col in enumerate(columns):
        parent = _parent_header(col)
        is_rate_pct = any(
            k in parent
            for k in (
                "able to read",
                "upon the whole",
                "on total male",
                "on total female",
                "per head",
                "calculated on preceding",
            )
        )
        is_pct = (
            ("percent" in parent or "per cent" in parent or "%" in parent) and not is_rate_pct
        )
        key = (parent, _pct_leaf_partition_bucket(col)) if is_pct else None
        if is_pct and key == cur_key:
            cur_cols.append(idx)
        else:
            if len(cur_cols) >= 4:
                groups.append(cur_cols)
            cur_key = key
            cur_cols = [idx] if is_pct else []
    if len(cur_cols) >= 4:
        groups.append(cur_cols)
    return groups


def check_printed_col_continuity(columns: list[dict[str, Any]]) -> dict[str, Any]:
    """Check numeric `printed_col_num` sequence for gaps, duplicates, or out-of-order columns."""
    numeric_cols: list[tuple[int, int]] = []
    for idx, col in enumerate(columns):
        raw_num = str(col.get("printed_col_num") or "").strip().rstrip(".")
        if raw_num.isdigit():
            numeric_cols.append((idx, int(raw_num)))

    if not numeric_cols:
        return {
            "has_printed_col_nums": False,
            "count_numeric": 0,
            "start": None,
            "end": None,
            "gaps": [],
            "duplicates": [],
            "out_of_order": [],
            "contiguous_spans": [],
            "is_continuous": True,
            "warnings": [],
        }

    gaps: list[dict[str, Any]] = []
    out_of_order: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    contiguous_spans: list[dict[str, Any]] = []
    warnings: list[str] = []

    positions_by_num: dict[int, list[int]] = {}
    for col_idx, num in numeric_cols:
        positions_by_num.setdefault(num, []).append(col_idx)

    for prev, curr in itertools.pairwise(numeric_cols):
        _, prev_num = prev
        curr_idx, curr_num = curr
        if curr_num < prev_num:
            out_of_order.append({"prev": prev_num, "curr": curr_num, "col_index": curr_idx})
            warnings.append(
                f"Printed column out of order at col {curr_idx}: {prev_num} -> {curr_num}"
            )
        elif curr_num > prev_num + 1:
            missing = list(range(prev_num + 1, curr_num))
            gaps.append(
                {
                    "after": prev_num,
                    "before": curr_num,
                    "missing": missing,
                    "col_index": curr_idx,
                }
            )
            warnings.append(
                f"Printed column gap at col {curr_idx}: {prev_num} -> {curr_num} (missing {missing})"
            )

    for num, idxs in positions_by_num.items():
        if len(idxs) <= 1:
            continue
        is_contig = idxs == list(range(idxs[0], idxs[0] + len(idxs)))
        parents = {_parent_header(columns[i]) for i in idxs}
        leaves = [_leaf_header(columns[i]) for i in idxs]
        shared_parent_subcols = (
            is_contig
            and len(parents) == 1
            and next(iter(parents)) != ""
            and len(set(leaves)) == len(leaves)
        )
        if shared_parent_subcols:
            contiguous_spans.append({"col_num": num, "col_indices": idxs})
        else:
            duplicates.append({"col_num": num, "col_indices": idxs, "contiguous": is_contig})
            warnings.append(f"Duplicate printed column number {num} at col indices {idxs}")

    is_continuous = not gaps and not out_of_order and not duplicates
    return {
        "has_printed_col_nums": True,
        "count_numeric": len(numeric_cols),
        "start": numeric_cols[0][1],
        "end": numeric_cols[-1][1],
        "gaps": gaps,
        "duplicates": duplicates,
        "out_of_order": out_of_order,
        "contiguous_spans": contiguous_spans,
        "is_continuous": is_continuous,
        "warnings": warnings,
    }


def _roman_to_int(token: str) -> int | None:
    s = token.strip().lower()
    if not s or not _STRICT_ROMAN_RE.fullmatch(s):
        return None
    total = 0
    prev = 0
    for ch in reversed(s):
        val = _ROMAN_VALS[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if total > 0 else None


def _parse_page_folio(raw_page: Any) -> tuple[int, str] | None:
    s = str(raw_page or "").strip()
    if not s:
        return None
    s = re.sub(r"^(?:page|p\.?)\s*", "", s, flags=re.IGNORECASE).strip()
    s = s.strip("()[] \t.")
    s = re.sub(r"^(?:page|p\.?)\s*", "", s, flags=re.IGNORECASE).strip("()[] \t.")
    if not s:
        return None
    if s.isdigit():
        val = int(s)
        return (val, "arabic") if val > 0 else None
    rom = _roman_to_int(s)
    if rom is not None:
        return (rom, "roman")
    return None


def _parse_page_int(raw_page: Any) -> int | None:
    parsed = _parse_page_folio(raw_page)
    return parsed[0] if parsed is not None else None


def check_printed_page_continuity(page_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect OCR/print discontinuities in printed page numbers (Arabic and Roman folios)."""
    all_entries: list[dict[str, Any]] = []
    for idx, rec in enumerate(page_records):
        ext = rec.get("extraction") if isinstance(rec.get("extraction"), dict) else rec
        scan_page = rec.get("scan_page")
        if scan_page is None:
            sp_list = ext.get("source_scan_pages") or []
            scan_page = sp_list[0] if sp_list else idx
        raw_pp = str(ext.get("printed_page_number") or rec.get("printed_page_number") or "").strip()
        folio = _parse_page_folio(raw_pp)
        if folio is not None:
            pp_int, scheme = folio
            all_entries.append(
                {
                    "pos": idx,
                    "scan_page": int(scan_page),
                    "printed_page": raw_pp,
                    "printed_page_int": pp_int,
                    "scheme": scheme,
                }
            )

    # Partition into contiguous numeral-scheme runs (Roman front-matter vs Arabic main pagination)
    scheme_runs: list[list[dict[str, Any]]] = []
    for entry in all_entries:
        if not scheme_runs or scheme_runs[-1][-1]["scheme"] != entry["scheme"]:
            scheme_runs.append([entry])
        else:
            scheme_runs[-1].append(entry)

    warnings: list[dict[str, Any]] = []
    for entries in scheme_runs:
        outlier_indices: set[int] = set()

        # Pass 1: Isolate bracketed single-page outliers whose immediate neighbors align 1:1
        for i in range(1, len(entries) - 1):
            prev, curr, nxt = entries[i - 1], entries[i], entries[i + 1]
            d_scan_outer = nxt["scan_page"] - prev["scan_page"]
            d_pp_outer = nxt["printed_page_int"] - prev["printed_page_int"]
            if d_scan_outer > 0 and d_pp_outer == d_scan_outer:
                expected = prev["printed_page_int"] + (curr["scan_page"] - prev["scan_page"])
                if curr["printed_page_int"] != expected:
                    outlier_indices.add(i)
                    if curr["printed_page_int"] < prev["printed_page_int"]:
                        kind = "backward_jump"
                    elif curr["printed_page_int"] > nxt["printed_page_int"]:
                        kind = "bracket_spike"
                    else:
                        kind = "gap_or_jump"
                    warnings.append(
                        {
                            "kind": kind,
                            "scan_page": curr["scan_page"],
                            "printed_page": curr["printed_page"],
                            "printed_page_int": curr["printed_page_int"],
                            "expected_printed_page": expected,
                            "prev_scan_page": prev["scan_page"],
                            "prev_printed_page": prev["printed_page"],
                            "next_scan_page": nxt["scan_page"],
                            "next_printed_page": nxt["printed_page"],
                            "message": (
                                f"Scan n{curr['scan_page']:04d}: printed page "
                                f"{curr['printed_page']!r} ({kind}), expected {expected}"
                            ),
                        }
                    )

        # Pass 2: Check remaining non-outlier sequence for edge/multi-page discontinuities
        good = [e for i, e in enumerate(entries) if i not in outlier_indices]
        for i, curr in enumerate(good):
            prev = good[i - 1] if i > 0 else None
            nxt = good[i + 1] if i + 1 < len(good) else None

            kind = None
            if prev is not None and curr["printed_page_int"] < prev["printed_page_int"]:
                kind = "backward_jump"
            elif prev is not None and curr["printed_page_int"] == prev["printed_page_int"]:
                kind = "duplicate_printed_page"
            elif nxt is not None and curr["printed_page_int"] > nxt["printed_page_int"]:
                kind = "bracket_spike"
            elif prev is not None:
                d_scan = curr["scan_page"] - prev["scan_page"]
                d_pp = curr["printed_page_int"] - prev["printed_page_int"]
                if d_scan > 0 and abs(d_pp - d_scan) > 1:
                    kind = "gap_or_jump"

            if kind is not None:
                warnings.append(
                    {
                        "kind": kind,
                        "scan_page": curr["scan_page"],
                        "printed_page": curr["printed_page"],
                        "printed_page_int": curr["printed_page_int"],
                        "expected_printed_page": None,
                        "prev_scan_page": prev["scan_page"] if prev else None,
                        "prev_printed_page": prev["printed_page"] if prev else None,
                        "next_scan_page": nxt["scan_page"] if nxt else None,
                        "next_printed_page": nxt["printed_page"] if nxt else None,
                        "message": (
                            f"Scan n{curr['scan_page']:04d}: printed page "
                            f"{curr['printed_page']!r} ({kind})"
                        ),
                    }
                )

    warnings.sort(key=lambda w: w["scan_page"])
    return warnings


def _norm_geo(text: str) -> str:
    s = " ".join(str(text or "").split()).lower()
    s = _LEADING_NUM_RE.sub("", s).strip()
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    return re.sub(r"[^a-z0-9]+", "", s)


def _strip_label_dots(label: str) -> str:
    s = " ".join(str(label or "").split())
    s = re.sub(r"\s*[.…]{2,}\s*", " ", s)
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    return s


def _has_sex_token(row: dict[str, Any], sex: str) -> bool:
    lbl = _strip_label_dots(str(row.get("row_label") or ""))
    gp_tail = _strip_label_dots(str((row.get("group_path") or [""])[-1]))
    combined = f"{lbl} {gp_tail}"
    if sex == "male":
        return bool(_MALE_WORD_RE.search(lbl)) or (not lbl and bool(_MALE_WORD_RE.search(combined)))
    return bool(_FEMALE_WORD_RE.search(lbl)) or (not lbl and bool(_FEMALE_WORD_RE.search(combined)))


def _is_pure_sex_label(row: dict[str, Any], sex: str) -> bool:
    lbl = _strip_label_dots(str(row.get("row_label") or "")).lower()
    if not lbl or _TOTAL_WORD_RE.search(lbl):
        return False
    if sex == "male":
        return bool(re.fullmatch(r"males?", lbl))
    return bool(re.fullmatch(r"females?", lbl))


def _is_total_label(row: dict[str, Any]) -> bool:
    lbl = _strip_label_dots(str(row.get("row_label") or "")).lower()
    return bool(_TOTAL_WORD_RE.search(lbl)) and not _MALE_WORD_RE.search(lbl) and not _FEMALE_WORD_RE.search(lbl)


def _has_total_and_sex(row: dict[str, Any], sex: str) -> bool:
    lbl = _strip_label_dots(str(row.get("row_label") or "")).lower()
    gp_tail = _strip_label_dots(str((row.get("group_path") or [""])[-1])).lower()
    combined = f"{lbl} {gp_tail}"
    has_tot = bool(_TOTAL_WORD_RE.search(combined)) or row.get("row_type") in ("subtotal", "total")
    if sex == "male":
        return has_tot and bool(_MALE_WORD_RE.search(combined)) and not _FEMALE_WORD_RE.search(combined)
    return has_tot and bool(_FEMALE_WORD_RE.search(combined))


def _is_approx_sexual_row(row: dict[str, Any]) -> bool:
    lbl = str(row.get("row_label") or "").lower()
    return "approximate sexual" in lbl or ("approx" in lbl and "sexual" in lbl)


def _is_not_distinguished_row(row: dict[str, Any]) -> bool:
    return "not distinguished" in str(row.get("row_label") or "").lower()


def _is_grand_total_row(row: dict[str, Any]) -> bool:
    lbl = _strip_label_dots(str(row.get("row_label") or "")).lower()
    return (
        row.get("row_type") == "grand_total"
        or "grand total" in lbl
        or lbl.startswith("gran")
        or "total of presidency" in lbl
        or "total of the presidency" in lbl
    )


def _find_tru_sector_col_idx(columns: list[dict[str, Any]]) -> int | None:
    """Return index of a categorical `Total / Rural / Urban` sector column if present."""
    n = len(columns)
    cand_indices = [*range(min(3, n)), *range(max(3, n - 2), n)]
    for idx in cand_indices:
        hdr = " ".join(str(h).lower() for h in (columns[idx].get("header_path") or []))
        if "total" in hdr and "rural" in hdr and "urban" in hdr:
            return idx
    return None


def _tru_sector_token(row: dict[str, Any], tru_col_idx: int | None = None) -> str | None:
    """Return `'total'`, `'rural'`, or `'urban'` for post-independence PCA T/R/U sector rows."""
    lbl = _strip_label_dots(str(row.get("row_label") or "")).lower().strip()
    if lbl in ("total", "t") or lbl.endswith(" total") or re.search(r"[\s.)\]—–\-]t$", lbl):
        return "total"
    if lbl in ("rural", "r") or lbl.endswith(" rural") or re.search(r"[\s.)\]—–\-]r$", lbl):
        return "rural"
    if lbl in ("urban", "u") or lbl.endswith(" urban") or re.search(r"[\s.)\]—–\-]u$", lbl):
        return "urban"
    if tru_col_idx is not None:
        cells = row.get("cells") or []
        if 0 <= tru_col_idx < len(cells):
            ctok = _strip_label_dots(str(cells[tru_col_idx] or "")).lower().strip()
            if ctok in ("total", "t"):
                return "total"
            if ctok in ("rural", "r"):
                return "rural"
            if ctok in ("urban", "u"):
                return "urban"
    return None


def _group_key(row: dict[str, Any]) -> str:
    gp = row.get("group_path") or []
    return _norm_geo(str(gp[0])) if gp else ""


def _looks_like_half_table(table: dict[str, Any], columns: list[dict[str, Any]]) -> bool:
    if table.get("is_facing_spread_half") in ("verso_left", "recto_right"):
        return True
    if table.get("page_class") in (
        "statistical_table_spread_verso",
        "statistical_table_spread_recto",
    ):
        return True
    if columns:
        first_pnum = _parse_page_int(columns[0].get("printed_col_num"))
        if first_pnum is not None and first_pnum > 4:
            return True
    return False


def _col_tol(base_tol: float, is_currency_flags: list[bool], cols: list[int], cells: list[ParsedCell]) -> float:
    if any(is_currency_flags[c] for c in cols if c < len(is_currency_flags)):
        return max(base_tol, 1e-4)
    if any(pc.currency_unit in ("Rs.a.p.", "A.G.A.") for pc in cells):
        return max(base_tol, 1e-4)
    return base_tol


def _detect_straddled_spans_for_group(
    group_rows: list[int],
    parsed_by_pos: dict[int, list[ParsedCell]],
    columns: list[dict[str, Any]],
    skip_col: list[bool],
) -> list[tuple[int, int]]:
    """Find disjoint column spans [start, end] containing straddled/spanned cells in a group."""
    n_cols = len(columns)
    raw_spans: list[tuple[int, int]] = []

    # 1. Explicit [unsexed] + contiguous [spanned] spans
    for pos in group_rows:
        p_cells = parsed_by_pos[pos]
        c = 0
        while c < n_cols:
            pc = p_cells[c]
            if pc.is_straddled and not pc.is_spanned_placeholder and not skip_col[c]:
                end = c
                while end + 1 < n_cols and p_cells[end + 1].is_spanned_placeholder and not skip_col[end + 1]:
                    end += 1
                if end > c:
                    raw_spans.append((c, end))
                c = end + 1
            else:
                c += 1

    # 2. (Males, Females) column pairs where any row has is_straddled
    for c in range(n_cols - 1):
        if skip_col[c] or skip_col[c + 1]:
            continue
        if (
            _leaf_header(columns[c]) in ("male", "males")
            and _leaf_header(columns[c + 1]) in ("female", "females")
            and _parent_header(columns[c]) == _parent_header(columns[c + 1])
            and any(
                parsed_by_pos[pos][c].is_straddled or parsed_by_pos[pos][c + 1].is_straddled
                for pos in group_rows
            )
        ):
            raw_spans.append((c, c + 1))

    if not raw_spans:
        return []
    raw_spans.sort()
    merged: list[tuple[int, int]] = [raw_spans[0]]
    for s, e in raw_spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _row_span_value(p_cells: list[ParsedCell], start: int, end: int) -> tuple[float | None, bool]:
    """Return (sum of non-placeholder numeric cells across [start..end], has_illegible)."""
    span = p_cells[start : end + 1]
    if any(pc.is_illegible for pc in span):
        return None, True
    vals = [pc.value for pc in span if not pc.is_spanned_placeholder and pc.value is not None]
    if not vals:
        if any(not pc.is_spanned_placeholder and pc.value is None for pc in span):
            return None, False
        return 0.0, False
    if any(not pc.is_spanned_placeholder and pc.value is None for pc in span):
        return None, False
    return sum(vals), False


def _top_down_header_label(
    r: dict[str, Any],
    tru_col_idx: int | None = None,
) -> str:
    """Return normalized block label if `r` can head a top-down block (summary or populated unnumbered self-grouped header)."""
    raw_lbl = str(r.get("row_label") or "").strip()
    if not raw_lbl or _LEADING_NUM_RE.match(raw_lbl):
        return ""
    sub_lbl = _norm_geo(raw_lbl)
    if not sub_lbl or sub_lbl in ("total", "subtotal", "grandtotal", "do"):
        return ""
    if _tru_sector_token(r, tru_col_idx):
        return ""
    rtype = r.get("row_type")
    if rtype in ("subtotal", "total", "grand_total"):
        return sub_lbl
    if rtype == "data":
        cells = r.get("cells") or []
        has_numeric_payload = any(
            str(c).strip() and not NIL_RE.match(str(c).strip()) for c in cells
        )
        if not has_numeric_payload:
            return ""
        gps = {_norm_geo(str(g)) for g in (r.get("group_path") or [])}
        if sub_lbl in gps:
            return sub_lbl
    return ""


def _is_top_down_table(
    rows: list[dict[str, Any]],
    tru_col_idx: int | None = None,
) -> bool:
    """Return True if summary header rows appear BEFORE their `group_path`-matched non-T/R/U children."""
    non_sec = [r for r in rows if r.get("row_type") != "section_header"]
    if len(non_sec) < 2:
        return False
    explicit_summaries = [
        r for r in non_sec if r.get("row_type") in ("subtotal", "total", "grand_total")
    ]
    if any(_is_total_label(sr) for sr in explicit_summaries):
        return False
    allow_data_headers = len(explicit_summaries) == 0
    for idx, r in enumerate(non_sec):
        is_explicit_sum = r.get("row_type") in ("subtotal", "total", "grand_total")
        if not is_explicit_sum and not allow_data_headers:
            continue
        sub_lbl = _top_down_header_label(r, tru_col_idx)
        if not sub_lbl:
            continue
        matched_children: list[dict[str, Any]] = []
        has_trailing_group_total = False
        for nxt in non_sec[idx + 1 :]:
            n_type = nxt.get("row_type")
            if n_type in ("subtotal", "total", "grand_total"):
                has_trailing_group_total = _is_total_label(nxt)
                break
            nxt_hdr = _top_down_header_label(nxt, tru_col_idx)
            if nxt_hdr and nxt_hdr != sub_lbl:
                break
            if n_type == "data":
                gps = {_norm_geo(str(g)) for g in (nxt.get("group_path") or [])}
                if sub_lbl in gps and _norm_geo(str(nxt.get("row_label") or "")) != sub_lbl:
                    matched_children.append(nxt)
        if has_trailing_group_total:
            continue
        min_children = 1 if is_explicit_sum else 2
        if len(matched_children) >= min_children and not any(
            _tru_sector_token(ch, tru_col_idx) in ("rural", "urban") for ch in matched_children
        ):
            return True
    return False


def _check_group_sum(
    checks: list[CheckResult],
    rule_name: str,
    data_positions: list[int],
    summary_pos: int,
    rows: list[dict[str, Any]],
    row_idx_by_pos: dict[int, int],
    parsed_by_pos: dict[int, list[ParsedCell]],
    columns: list[dict[str, Any]],
    skip_col: list[bool],
    is_currency_col: list[bool],
    tol: float,
) -> None:
    """Verify vertical additive sum of `data_positions` into `summary_pos`, handling straddled spans."""
    if not data_positions:
        return
    sum_row = rows[summary_pos]
    sum_idx = row_idx_by_pos[summary_pos]
    sum_lbl = str(sum_row.get("row_label") or "")
    all_positions = [*data_positions, summary_pos]
    all_row_indices = [row_idx_by_pos[p] for p in all_positions]

    spans = _detect_straddled_spans_for_group(all_positions, parsed_by_pos, columns, skip_col)
    covered_cols: set[int] = set()
    for s, e in spans:
        covered_cols.update(range(s, e + 1))
        cols_list = list(range(s, e + 1))
        running = 0.0
        has_ill = False
        has_none = False
        used_cells: list[ParsedCell] = []
        for p in data_positions:
            v, ill = _row_span_value(parsed_by_pos[p], s, e)
            used_cells.extend(parsed_by_pos[p][s : e + 1])
            if ill:
                has_ill = True
                break
            if v is None:
                has_none = True
                break
            running += v
        sv, s_ill = _row_span_value(parsed_by_pos[summary_pos], s, e)
        used_cells.extend(parsed_by_pos[summary_pos][s : e + 1])
        if has_ill or s_ill:
            checks.append(
                CheckResult(
                    rule=rule_name,
                    status="skipped_illegible",
                    row_index=sum_idx,
                    row_label=sum_lbl,
                    col_indices=cols_list,
                    row_indices=all_row_indices,
                )
            )
            continue
        if has_none or sv is None:
            continue
        if all(
            pc.is_blank or pc.is_spanned_placeholder
            for pc in parsed_by_pos[summary_pos][s : e + 1]
        ):
            continue
        if all(pc.is_blank or pc.is_spanned_placeholder for pc in used_cells):
            continue
        ctol = _col_tol(tol, is_currency_col, cols_list, used_cells)
        diff = running - sv
        checks.append(
            CheckResult(
                rule=rule_name,
                status="pass" if abs(diff) <= ctol else "fail",
                row_index=sum_idx,
                row_label=sum_lbl,
                col_indices=cols_list,
                computed=round(running, 6),
                printed=round(sv, 6),
                diff=round(diff, 6),
                row_indices=all_row_indices,
            )
        )

    for c_idx in range(len(columns)):
        if skip_col[c_idx] or c_idx in covered_cols:
            continue
        col_cells = [parsed_by_pos[p][c_idx] for p in data_positions]
        tot_cell = parsed_by_pos[summary_pos][c_idx]
        if tot_cell.is_illegible or any(pc.is_illegible for pc in col_cells):
            checks.append(
                CheckResult(
                    rule=rule_name,
                    status="skipped_illegible",
                    row_index=sum_idx,
                    row_label=sum_lbl,
                    col_indices=[c_idx],
                    row_indices=all_row_indices,
                )
            )
            continue
        if tot_cell.value is None or any(pc.value is None for pc in col_cells):
            continue
        if tot_cell.is_blank:
            continue
        if (
            tot_cell.value != 0.0
            and len(col_cells) >= 2
            and all(pc.is_nil for pc in col_cells)
            and sum(1 for pc in col_cells if not pc.raw.strip()) >= max(1, (len(col_cells) + 1) // 2)
        ):
            # Parent-only summary attribute (e.g., 1931 Total number printed only on the State/Zone
            # summary row while child category cells are structurally blank "" or stray leader "..").
            continue
        comp = sum(pc.value for pc in col_cells)  # type: ignore[misc]
        ctol = _col_tol(tol, is_currency_col, [c_idx], [*col_cells, tot_cell])
        diff = comp - tot_cell.value
        active_col_row_indices = [
            row_idx_by_pos[p] for p in data_positions if not parsed_by_pos[p][c_idx].is_blank
        ]
        if not tot_cell.is_blank:
            active_col_row_indices.append(sum_idx)
        checks.append(
            CheckResult(
                rule=rule_name,
                status="pass" if abs(diff) <= ctol else "fail",
                row_index=sum_idx,
                row_label=sum_lbl,
                col_indices=[c_idx],
                computed=round(comp, 6),
                printed=round(tot_cell.value, 6),
                diff=round(diff, 6),
                row_indices=active_col_row_indices,
            )
        )


def _check_not_distinguished_split(
    checks: list[CheckResult],
    rule_name: str,
    data_positions: list[int],
    summary_pos: int,
    nd_pos: int,
    rows: list[dict[str, Any]],
    row_idx_by_pos: dict[int, int],
    parsed_by_pos: dict[int, list[ParsedCell]],
    columns: list[dict[str, Any]],
    skip_col: list[bool],
    is_currency_col: list[bool],
    tol: float,
) -> None:
    """Handle groups with a trailing `Total of ... not distinguished` row for straddled items."""
    n_cols = len(columns)
    spans = _detect_straddled_spans_for_group(
        [*data_positions, summary_pos, nd_pos], parsed_by_pos, columns, skip_col
    )
    mixed_spans: list[tuple[int, int]] = []
    covered_mixed: set[int] = set()
    for s, e in spans:
        has_straddled = any(
            any(parsed_by_pos[p][c].is_straddled for c in range(s, e + 1)) for p in data_positions
        )
        has_regular = any(
            all(not parsed_by_pos[p][c].is_straddled for c in range(s, e + 1))
            for p in data_positions
        )
        if has_straddled and has_regular:
            mixed_spans.append((s, e))
            covered_mixed.update(range(s, e + 1))

    # 1. Non-mixed columns check all data_positions against summary_pos normally
    non_mixed_skip = [skip_col[c] or (c in covered_mixed) for c in range(n_cols)]
    _check_group_sum(
        checks=checks,
        rule_name=rule_name,
        data_positions=data_positions,
        summary_pos=summary_pos,
        rows=rows,
        row_idx_by_pos=row_idx_by_pos,
        parsed_by_pos=parsed_by_pos,
        columns=columns,
        skip_col=non_mixed_skip,
        is_currency_col=is_currency_col,
        tol=tol,
    )

    # 2. Mixed spans: sex-split rows -> summary_pos per col; straddled rows -> nd_pos per span
    sum_row = rows[summary_pos]
    sum_idx = row_idx_by_pos[summary_pos]
    nd_row = rows[nd_pos]
    nd_idx = row_idx_by_pos[nd_pos]

    for s, e in mixed_spans:
        reg_pos = [
            p
            for p in data_positions
            if all(not parsed_by_pos[p][c].is_straddled for c in range(s, e + 1))
        ]
        strad_pos = [
            p
            for p in data_positions
            if any(parsed_by_pos[p][c].is_straddled for c in range(s, e + 1))
        ]
        for c_idx in range(s, e + 1):
            col_cells = [parsed_by_pos[p][c_idx] for p in reg_pos]
            tot_cell = parsed_by_pos[summary_pos][c_idx]
            if tot_cell.is_illegible or any(pc.is_illegible for pc in col_cells):
                checks.append(
                    CheckResult(
                        rule=rule_name,
                        status="skipped_illegible",
                        row_index=sum_idx,
                        row_label=str(sum_row.get("row_label") or ""),
                        col_indices=[c_idx],
                        row_indices=[row_idx_by_pos[p] for p in [*reg_pos, summary_pos]],
                    )
                )
            elif tot_cell.value is not None and all(pc.value is not None for pc in col_cells):
                if tot_cell.is_blank:
                    continue
                comp = sum(pc.value for pc in col_cells)  # type: ignore[misc]
                diff = comp - tot_cell.value
                checks.append(
                    CheckResult(
                        rule=rule_name,
                        status="pass" if abs(diff) <= tol else "fail",
                        row_index=sum_idx,
                        row_label=str(sum_row.get("row_label") or ""),
                        col_indices=[c_idx],
                        computed=round(comp, 6),
                        printed=round(tot_cell.value, 6),
                        diff=round(diff, 6),
                        row_indices=[row_idx_by_pos[p] for p in [*reg_pos, summary_pos]],
                    )
                )

        if strad_pos:
            cols_list = list(range(s, e + 1))
            running = 0.0
            has_ill = False
            has_none = False
            for p in strad_pos:
                v, ill = _row_span_value(parsed_by_pos[p], s, e)
                if ill:
                    has_ill = True
                    break
                if v is None:
                    has_none = True
                    break
                running += v
            nd_v, nd_ill = _row_span_value(parsed_by_pos[nd_pos], s, e)
            r_inds = [row_idx_by_pos[p] for p in [*strad_pos, nd_pos]]
            if has_ill or nd_ill:
                checks.append(
                    CheckResult(
                        rule=rule_name,
                        status="skipped_illegible",
                        row_index=nd_idx,
                        row_label=str(nd_row.get("row_label") or ""),
                        col_indices=cols_list,
                        row_indices=r_inds,
                    )
                )
            elif not has_none and nd_v is not None:
                if all(
                    pc.is_blank or pc.is_spanned_placeholder
                    for pc in parsed_by_pos[nd_pos][s : e + 1]
                ):
                    continue
                nd_used = [
                    *(c for p in strad_pos for c in parsed_by_pos[p][s : e + 1]),
                    *parsed_by_pos[nd_pos][s : e + 1],
                ]
                if all(pc.is_blank or pc.is_spanned_placeholder for pc in nd_used):
                    continue
                diff = running - nd_v
                checks.append(
                    CheckResult(
                        rule=rule_name,
                        status="pass" if abs(diff) <= tol else "fail",
                        row_index=nd_idx,
                        row_label=str(nd_row.get("row_label") or ""),
                        col_indices=cols_list,
                        computed=round(running, 6),
                        printed=round(nd_v, 6),
                        diff=round(diff, 6),
                        row_indices=r_inds,
                    )
                )


def _run_approx_sexual_checks(
    checks: list[CheckResult],
    rows: list[dict[str, Any]],
    row_idx_by_pos: dict[int, int],
    parsed_by_pos: dict[int, list[ParsedCell]],
    columns: list[dict[str, Any]],
    skip_col: list[bool],
    tol: float,
) -> None:
    """Verify `Approximate Sexual` M + F == parent unsexed row for each (Males, Females) pair."""
    n_cols = len(columns)
    mf_pairs = [
        (c, c + 1)
        for c in range(n_cols - 1)
        if not skip_col[c]
        and not skip_col[c + 1]
        and _leaf_header(columns[c]) in ("male", "males")
        and _leaf_header(columns[c + 1]) in ("female", "females")
        and _parent_header(columns[c]) == _parent_header(columns[c + 1])
    ]
    if not mf_pairs:
        return

    prev_parent_pos: int | None = None
    for pos, r in enumerate(rows):
        if pos not in parsed_by_pos:
            continue
        r_type = r.get("row_type")
        if _is_approx_sexual_row(r):
            if prev_parent_pos is None:
                continue
            p_cells_parent = parsed_by_pos[prev_parent_pos]
            p_cells_approx = parsed_by_pos[pos]
            parent_idx = row_idx_by_pos[prev_parent_pos]
            approx_idx = row_idx_by_pos[pos]
            lbl = str(r.get("row_label") or "")
            for c_m, c_f in mf_pairs:
                pm_p, pf_p = p_cells_parent[c_m], p_cells_parent[c_f]
                pm_a, pf_a = p_cells_approx[c_m], p_cells_approx[c_f]
                if pm_p.is_illegible or pf_p.is_illegible or pm_a.is_illegible or pf_a.is_illegible:
                    checks.append(
                        CheckResult(
                            rule="vertical_approx_sexual_split",
                            status="skipped_illegible",
                            row_index=approx_idx,
                            row_label=lbl,
                            col_indices=[c_m, c_f],
                            row_indices=[parent_idx, approx_idx],
                        )
                    )
                    continue
                is_parent_unsexed = (
                    pm_p.is_straddled
                    and pm_p.value is not None
                    and (pf_p.is_spanned_placeholder or pf_p.is_nil)
                ) or (
                    pm_p.value is not None
                    and pm_p.value > 0
                    and (pf_p.is_nil or pf_p.is_spanned_placeholder)
                    and pm_a.value is not None
                    and pf_a.value is not None
                    and (pm_a.value + pf_a.value) > 0
                )
                if not is_parent_unsexed:
                    continue
                if pm_a.value is None or pf_a.value is None or pm_p.value is None:
                    continue
                comp = pm_a.value + pf_a.value
                diff = comp - pm_p.value
                checks.append(
                    CheckResult(
                        rule="vertical_approx_sexual_split",
                        status="pass" if abs(diff) <= tol else "fail",
                        row_index=approx_idx,
                        row_label=lbl,
                        col_indices=[c_m, c_f],
                        computed=round(comp, 6),
                        printed=round(pm_p.value, 6),
                        diff=round(diff, 6),
                        row_indices=[parent_idx, approx_idx],
                    )
                )
        elif r_type == "data":
            prev_parent_pos = pos
        else:
            prev_parent_pos = None


def _extract_ua_comp_token(label: str) -> str | None:
    s = _strip_label_dots(str(label or "")).lstrip(". ")
    m = _UA_COMP_PREFIX_RE.match(s)
    return m.group(1).lower() if m else None


def _run_ua_hierarchy_checks(
    checks: list[CheckResult],
    non_sec_positions: list[int],
    rows: list[dict[str, Any]],
    row_idx_by_pos: dict[int, int],
    parsed_by_pos: dict[int, list[ParsedCell]],
    columns: list[dict[str, Any]],
    skip_col: list[bool],
    is_currency_col: list[bool],
    tol: float,
    tru_col_idx: int | None,
) -> set[int]:
    """Verify two-tier Urban Agglomeration / Town Group / Town-with-Parts rollups.

    Handles both `(a),(b),...` with optional `(i),(ii),...` sub-parts AND direct `(i),(ii),...`
    sub-parts under a Town-with-Parts header (whether the VLM tagged the parent `data` or `subtotal`).
    """
    ua_consumed: set[int] = set()
    ua_pos: int | None = None
    tier1_children: list[int] = []
    last_alpha_tok: str | None = None
    cur_tier1_pos: int | None = None
    cur_tier1_is_alpha = False
    tier2_children: list[int] = []
    in_tier2_roman = False

    def flush_tier2() -> None:
        nonlocal tier2_children, in_tier2_roman
        if cur_tier1_pos is not None and len(tier2_children) >= 2:
            _check_group_sum(
                checks=checks,
                rule_name="vertical_ua_subcomponent_sum",
                data_positions=tier2_children,
                summary_pos=cur_tier1_pos,
                rows=rows,
                row_idx_by_pos=row_idx_by_pos,
                parsed_by_pos=parsed_by_pos,
                columns=columns,
                skip_col=skip_col,
                is_currency_col=is_currency_col,
                tol=tol,
            )
            ua_consumed.add(cur_tier1_pos)
            ua_consumed.update(tier2_children)
        tier2_children = []
        in_tier2_roman = False

    def flush_ua() -> None:
        nonlocal ua_pos, tier1_children, last_alpha_tok, cur_tier1_pos, cur_tier1_is_alpha
        flush_tier2()
        if ua_pos is not None and len(tier1_children) >= 2:
            _check_group_sum(
                checks=checks,
                rule_name="vertical_ua_component_sum",
                data_positions=tier1_children,
                summary_pos=ua_pos,
                rows=rows,
                row_idx_by_pos=row_idx_by_pos,
                parsed_by_pos=parsed_by_pos,
                columns=columns,
                skip_col=skip_col,
                is_currency_col=is_currency_col,
                tol=tol,
            )
            ua_consumed.add(ua_pos)
            ua_consumed.update(tier1_children)
        ua_pos = None
        tier1_children = []
        last_alpha_tok = None
        cur_tier1_pos = None
        cur_tier1_is_alpha = False

    for idx, pos in enumerate(non_sec_positions):
        r = rows[pos]
        rtype = r.get("row_type")
        lbl = str(r.get("row_label") or "")
        sector = _tru_sector_token(r, tru_col_idx)
        tok = _extract_ua_comp_token(lbl) if rtype in ("data", "subtotal") else None

        if ua_pos is not None and tok is not None and sector not in ("total", "rural"):
            next_tok = (
                _extract_ua_comp_token(str(rows[non_sec_positions[idx + 1]].get("row_label") or ""))
                if idx + 1 < len(non_sec_positions)
                else None
            )
            if not cur_tier1_is_alpha:
                # Direct Roman `(i), (ii), ...` under a Town-with-Parts parent (no intermediate `(a)` row)
                is_tier2 = False
            elif len(tok) >= 2 and _roman_to_int(tok) is not None:
                is_tier2 = True
            elif tok == "i":
                is_tier2 = (next_tok == "ii") or (
                    last_alpha_tok is not None
                    and last_alpha_tok not in ("g", "h")
                    and next_tok not in ("j", "k")
                )
            elif tok in ("v", "x"):
                is_tier2 = in_tier2_roman
            else:
                is_tier2 = False

            if is_tier2 and cur_tier1_pos is not None:
                tier2_children.append(pos)
                in_tier2_roman = True
            else:
                flush_tier2()
                tier1_children.append(pos)
                cur_tier1_pos = pos
                if not tier1_children[:-1]:
                    # First direct child decides whether tier-1 is alphabetic `(a),(b)` vs direct Roman `(i),(ii)`
                    is_direct_roman = (tok == "i" and next_tok == "ii") or (
                        len(tok) >= 2 and _roman_to_int(tok) is not None
                    )
                    cur_tier1_is_alpha = not is_direct_roman
                if cur_tier1_is_alpha:
                    last_alpha_tok = tok
            continue

        flush_ua()
        if (
            rtype in ("data", "subtotal", "total")
            and tok is None
            and sector not in ("total", "rural")
            and not _is_total_label(r)
        ):
            has_ua_title = bool(_UA_HEADER_RE.search(lbl))
            has_direct_subparts = False
            if not has_ua_title and idx + 2 < len(non_sec_positions):
                nr1 = rows[non_sec_positions[idx + 1]]
                nr2 = rows[non_sec_positions[idx + 2]]
                t1 = _extract_ua_comp_token(str(nr1.get("row_label") or ""))
                t2 = _extract_ua_comp_token(str(nr2.get("row_label") or ""))
                if (
                    nr1.get("row_type") in ("data", "subtotal")
                    and nr2.get("row_type") in ("data", "subtotal")
                    and _tru_sector_token(nr1, tru_col_idx) not in ("total", "rural")
                    and ((t1 == "a" and t2 in ("b", "i")) or (t1 == "i" and t2 == "ii"))
                ):
                    has_direct_subparts = True
            if has_ua_title or has_direct_subparts:
                ua_pos = pos

    flush_ua()
    return ua_consumed


def _run_vertical_checks(
    checks: list[CheckResult],
    rows: list[dict[str, Any]],
    row_idx_by_pos: dict[int, int],
    parsed_by_pos: dict[int, list[ParsedCell]],
    columns: list[dict[str, Any]],
    skip_col: list[bool],
    is_currency_col: list[bool],
    tol: float,
    pct_row_positions: set[int] | None = None,
) -> None:
    """Execute all vertical reconciliation rules (top-down, entity triples, sex-stratified, group/grand totals)."""
    _run_approx_sexual_checks(
        checks, rows, row_idx_by_pos, parsed_by_pos, columns, skip_col, tol
    )

    pct_skip = pct_row_positions or set()
    non_sec_positions = [
        pos
        for pos in range(len(rows))
        if pos in parsed_by_pos and pos not in pct_skip and not _is_approx_sexual_row(rows[pos])
    ]
    if not non_sec_positions:
        return

    tru_col_idx = _find_tru_sector_col_idx(columns)
    ua_consumed = _run_ua_hierarchy_checks(
        checks=checks,
        non_sec_positions=non_sec_positions,
        rows=rows,
        row_idx_by_pos=row_idx_by_pos,
        parsed_by_pos=parsed_by_pos,
        columns=columns,
        skip_col=skip_col,
        is_currency_col=is_currency_col,
        tol=tol,
        tru_col_idx=tru_col_idx,
    )

    # Top-down tables (e.g. 1951 Table B-II / Annexure II where summary row precedes group_path children)
    if _is_top_down_table(rows, tru_col_idx):
        for idx, pos in enumerate(non_sec_positions):
            r = rows[pos]
            sub_lbl = _top_down_header_label(r, tru_col_idx)
            if not sub_lbl:
                continue
            is_explicit_sum = r.get("row_type") in ("subtotal", "total", "grand_total")
            children: list[int] = []
            has_trailing_group_total = False
            for n_pos in non_sec_positions[idx + 1 :]:
                nr = rows[n_pos]
                if nr.get("row_type") in ("subtotal", "total", "grand_total"):
                    n_gps = {_norm_geo(str(g)) for g in (nr.get("group_path") or [])}
                    if sub_lbl in n_gps and _is_total_label(nr):
                        has_trailing_group_total = True
                    break
                nxt_hdr = _top_down_header_label(nr, tru_col_idx)
                if nxt_hdr and nxt_hdr != sub_lbl:
                    break
                if nr.get("row_type") == "data":
                    gps = {_norm_geo(str(g)) for g in (nr.get("group_path") or [])}
                    if sub_lbl in gps and _norm_geo(str(nr.get("row_label") or "")) != sub_lbl:
                        children.append(n_pos)
            if has_trailing_group_total:
                continue
            min_children = 1 if is_explicit_sum else 2
            if len(children) >= min_children and not any(
                _tru_sector_token(rows[c_pos], tru_col_idx) in ("rural", "urban")
                for c_pos in children
            ):
                _check_group_sum(
                    checks=checks,
                    rule_name="vertical_group_subtotal",
                    data_positions=children,
                    summary_pos=pos,
                    rows=rows,
                    row_idx_by_pos=row_idx_by_pos,
                    parsed_by_pos=parsed_by_pos,
                    columns=columns,
                    skip_col=skip_col,
                    is_currency_col=is_currency_col,
                    tol=tol,
                )
        return

    # Bottom-up & PCA stacked T/R/U (`Total = Rural + Urban`) 3-row entity blocks
    consumed: set[int] = set(ua_consumed)
    entity_summary_positions: list[int] = []
    tru_triples: list[tuple[int, int, int, str]] = []
    k = 0
    while k + 2 < len(non_sec_positions):
        p0, p1, p2 = non_sec_positions[k], non_sec_positions[k + 1], non_sec_positions[k + 2]
        r0, r1, r2 = rows[p0], rows[p1], rows[p2]
        rt0, rt1, rt2 = r0.get("row_type"), r1.get("row_type"), r2.get("row_type")
        rt_tru_match = (
            (rt0 == rt1 == rt2 and rt0 in ("data", "subtotal", "total", "grand_total"))
            or (rt0 in ("subtotal", "total", "grand_total") and rt1 == "data" and rt2 == "data")
        )
        if (
            rt_tru_match
            and _tru_sector_token(r0, tru_col_idx) == "total"
            and _tru_sector_token(r1, tru_col_idx) == "rural"
            and _tru_sector_token(r2, tru_col_idx) == "urban"
        ):
            _check_group_sum(
                checks=checks,
                rule_name="vertical_tru_total",
                data_positions=[p1, p2],
                summary_pos=p0,
                rows=rows,
                row_idx_by_pos=row_idx_by_pos,
                parsed_by_pos=parsed_by_pos,
                columns=columns,
                skip_col=skip_col,
                is_currency_col=is_currency_col,
                tol=tol,
            )
            tru_triples.append((p0, p1, p2, str(rt0)))
            consumed.update((p0, p1, p2))
            k += 3
            continue

        if (
            rt0 == "data"
            and rt1 == "data"
            and rt2 in ("subtotal", "total", "grand_total")
            and _is_pure_sex_label(r0, "male")
            and _is_pure_sex_label(r1, "female")
            and _is_total_label(r2)
        ):
            _check_group_sum(
                checks=checks,
                rule_name="vertical_entity_mf_total",
                data_positions=[p0, p1],
                summary_pos=p2,
                rows=rows,
                row_idx_by_pos=row_idx_by_pos,
                parsed_by_pos=parsed_by_pos,
                columns=columns,
                skip_col=skip_col,
                is_currency_col=is_currency_col,
                tol=tol,
            )
            consumed.update((p0, p1, p2))
            entity_summary_positions.append(p2)
            k += 3
        else:
            k += 1

    # Roll up PCA stacked T/R/U data triples into subtotal/total/grand_total T/R/U summary triples
    if tru_triples:
        pending_t: list[int] = []
        pending_r: list[int] = []
        pending_u: list[int] = []
        for p_tot, p_rur, p_urb, rtype in tru_triples:
            if rtype == "data":
                pending_t.append(p_tot)
                pending_r.append(p_rur)
                pending_u.append(p_urb)
            elif rtype in ("subtotal", "total", "grand_total") and pending_t:
                raw_sum_lbl = re.sub(
                    r"\b(?:district|state|union\s+territory|tehsil|taluka?|total|sub-?total|grand\s+total|rural|urban|[tru])\b",
                    "",
                    str(rows[p_tot].get("row_label") or ""),
                    flags=re.IGNORECASE,
                )
                sum_gkey = _group_key(rows[p_tot]) or _norm_geo(raw_sum_lbl)
                if sum_gkey:
                    matched_idx = [
                        i
                        for i, pt in enumerate(pending_t)
                        if _group_key(rows[pt]) == sum_gkey
                    ]
                else:
                    matched_idx = list(range(len(pending_t)))
                if len(matched_idx) >= 2:
                    m_t = [pending_t[i] for i in matched_idx]
                    m_r = [pending_r[i] for i in matched_idx]
                    m_u = [pending_u[i] for i in matched_idx]
                    for d_list, s_pos in ((m_t, p_tot), (m_r, p_rur), (m_u, p_urb)):
                        _check_group_sum(
                            checks=checks,
                            rule_name="vertical_group_subtotal",
                            data_positions=d_list,
                            summary_pos=s_pos,
                            rows=rows,
                            row_idx_by_pos=row_idx_by_pos,
                            parsed_by_pos=parsed_by_pos,
                            columns=columns,
                            skip_col=skip_col,
                            is_currency_col=is_currency_col,
                            tol=tol,
                        )
                pending_t, pending_r, pending_u = [], [], []

    # Walk remaining rows for group subtotals, sex-stratified totals, and grand totals
    summary_types = ("subtotal", "total", "grand_total")
    n_summary_total = sum(
        1 for pos in non_sec_positions if rows[pos].get("row_type") in summary_types
    )
    single_summary_only = (
        n_summary_total == 1
        and rows[
            next(p for p in non_sec_positions if rows[p].get("row_type") in summary_types)
        ].get("row_type")
        in ("total", "grand_total")
    )
    default_rule = "vertical_col_sum" if single_summary_only else "vertical_group_subtotal"

    group_data: list[int] = []
    group_summaries: list[int] = list(entity_summary_positions)
    idx = 0
    while idx < len(non_sec_positions):
        pos = non_sec_positions[idx]
        if pos in consumed:
            idx += 1
            continue
        r = rows[pos]
        r_type = r.get("row_type")
        lbl = str(r.get("row_label") or "")

        if r_type == "data":
            if "total" not in lbl.lower():
                group_data.append(pos)
            idx += 1
            continue

        if r_type not in summary_types:
            idx += 1
            continue

        # Filter group_data to the summary row's own top-level group when multi-summary table
        filtered_data = list(group_data)
        s_gkey = _group_key(r)
        if n_summary_total >= 2 and s_gkey:
            filtered_data = [
                dp for dp in group_data if not _group_key(rows[dp]) or _group_key(rows[dp]) == s_gkey
            ]

        # Check sex-stratified summary pair (Total Males, Total Females, optional Grand Total)
        if idx + 1 < len(non_sec_positions):
            pos_next = non_sec_positions[idx + 1]
            r_next = rows[pos_next]
            if (
                pos_next not in consumed
                and r_next.get("row_type") in ("subtotal", "total")
                and _has_total_and_sex(r, "male")
                and _has_total_and_sex(r_next, "female")
            ):
                males_data = [dp for dp in filtered_data if _has_sex_token(rows[dp], "male")]
                females_data = [dp for dp in filtered_data if _has_sex_token(rows[dp], "female")]
                _check_group_sum(
                    checks,
                    "vertical_group_subtotal",
                    males_data,
                    pos,
                    rows,
                    row_idx_by_pos,
                    parsed_by_pos,
                    columns,
                    skip_col,
                    is_currency_col,
                    tol,
                )
                _check_group_sum(
                    checks,
                    "vertical_group_subtotal",
                    females_data,
                    pos_next,
                    rows,
                    row_idx_by_pos,
                    parsed_by_pos,
                    columns,
                    skip_col,
                    is_currency_col,
                    tol,
                )
                adv = 2
                if idx + 2 < len(non_sec_positions):
                    pos_gt = non_sec_positions[idx + 2]
                    r_gt = rows[pos_gt]
                    if (
                        pos_gt not in consumed
                        and r_gt.get("row_type") in ("grand_total", "total")
                        and not _has_sex_token(r_gt, "male")
                        and not _has_sex_token(r_gt, "female")
                    ):
                        _check_group_sum(
                            checks,
                            "vertical_sex_stratified_total",
                            [pos, pos_next],
                            pos_gt,
                            rows,
                            row_idx_by_pos,
                            parsed_by_pos,
                            columns,
                            skip_col,
                            is_currency_col,
                            tol,
                        )
                        group_summaries.append(pos_gt)
                        adv = 3
                group_data = []
                idx += adv
                continue

        # Check unlabelled alternating 2-row pair brace: Total.. { [Males], [Females ('')] } + Grand Total (e.g. n0051)
        if (
            idx + 2 < len(non_sec_positions)
            and len(filtered_data) >= 4
            and len(filtered_data) % 2 == 0
        ):
            pos_next = non_sec_positions[idx + 1]
            pos_gt = non_sec_positions[idx + 2]
            r_next = rows[pos_next]
            r_gt = rows[pos_gt]
            next_lbl_clean = _strip_label_dots(str(r_next.get("row_label") or "")).strip()
            odd_empty = sum(
                1
                for dp in filtered_data[1::2]
                if not _strip_label_dots(str(rows[dp].get("row_label") or "")).strip()
            )
            if (
                pos_next not in consumed
                and pos_gt not in consumed
                and not _has_total_and_sex(r, "male")
                and not next_lbl_clean
                and r_next.get("row_type") in ("subtotal", "total", "data")
                and _is_grand_total_row(r_gt)
                and odd_empty >= (len(filtered_data) // 2) - 1
            ):
                _check_group_sum(
                    checks,
                    "vertical_group_subtotal",
                    filtered_data[0::2],
                    pos,
                    rows,
                    row_idx_by_pos,
                    parsed_by_pos,
                    columns,
                    skip_col,
                    is_currency_col,
                    tol,
                )
                _check_group_sum(
                    checks,
                    "vertical_group_subtotal",
                    filtered_data[1::2],
                    pos_next,
                    rows,
                    row_idx_by_pos,
                    parsed_by_pos,
                    columns,
                    skip_col,
                    is_currency_col,
                    tol,
                )
                _check_group_sum(
                    checks,
                    "vertical_sex_stratified_total",
                    [pos, pos_next],
                    pos_gt,
                    rows,
                    row_idx_by_pos,
                    parsed_by_pos,
                    columns,
                    skip_col,
                    is_currency_col,
                    tol,
                )
                group_summaries.append(pos_gt)
                group_data = []
                idx += 3
                continue

        # Check table-wide grand total after intermediate group summaries (strictly end-of-table only)
        is_last = idx == len(non_sec_positions) - 1
        prior_gkeys = {_group_key(rows[gs]) for gs in group_summaries if _group_key(rows[gs])}
        if (
            is_last
            and not filtered_data
            and len(group_summaries) >= 2
            and (_is_grand_total_row(r) or r_type == "total")
            and (not s_gkey or s_gkey not in prior_gkeys)
        ):
            _check_group_sum(
                checks,
                "vertical_grand_total",
                group_summaries,
                pos,
                rows,
                row_idx_by_pos,
                parsed_by_pos,
                columns,
                skip_col,
                is_currency_col,
                tol,
            )
            group_data = []
            idx += 1
            continue

        # Check standard group subtotal/total (with optional trailing `not distinguished` row)
        if filtered_data:
            if idx + 1 < len(non_sec_positions) and _is_not_distinguished_row(
                rows[non_sec_positions[idx + 1]]
            ):
                nd_pos = non_sec_positions[idx + 1]
                _check_not_distinguished_split(
                    checks,
                    default_rule,
                    filtered_data,
                    pos,
                    nd_pos,
                    rows,
                    row_idx_by_pos,
                    parsed_by_pos,
                    columns,
                    skip_col,
                    is_currency_col,
                    tol,
                )
                group_summaries.append(pos)
                group_data = []
                idx += 2
                continue

            _check_group_sum(
                checks,
                default_rule,
                filtered_data,
                pos,
                rows,
                row_idx_by_pos,
                parsed_by_pos,
                columns,
                skip_col,
                is_currency_col,
                tol,
            )
            group_summaries.append(pos)
            group_data = []
        idx += 1


def reconcile_table(
    table: dict[str, Any], tol: float = 1e-6, pct_tol: float = 0.30
) -> ReconciliationReport:
    """Run all deterministic mathematical checks on an extracted census table."""
    columns = table.get("columns") or []
    rows = table.get("rows") or []
    n_cols = len(columns)

    table_title_str = str(table.get("table_title") or "")
    table_is_non_additive = is_non_additive_table(table_title_str, columns)
    is_area_aga_col = [is_area_aga_column(col) for col in columns]
    is_currency_col = [is_currency_column(col) for col in columns]
    is_phys_area_col = [is_physical_area_column(col, table_title_str) for col in columns]
    is_int_count_col = [
        False if table_is_non_additive else is_integer_count_column(col) for col in columns
    ]
    is_fractional_col = [
        is_currency_col[i] or is_area_aga_col[i] or is_phys_area_col[i] for i in range(n_cols)
    ]
    skip_col = [
        True if table_is_non_additive else is_non_additive_column(col) for col in columns
    ]
    col_continuity = check_printed_col_continuity(columns)

    width_mismatches: list[int] = []
    illegible_cells: list[tuple[int, int, str]] = []
    blank_coords: set[tuple[int, int]] = set()
    parsed_by_pos: dict[int, list[ParsedCell]] = {}
    row_idx_by_pos: dict[int, int] = {}
    pct_row_positions: set[int] = set()
    in_pct_section = False
    is_pure_count_schema = not any(is_fractional_col) and not any(skip_col)

    for pos, r in enumerate(rows):
        r_idx = int(r.get("row_index", pos))
        row_idx_by_pos[pos] = r_idx
        if r.get("row_type") == "section_header":
            sec_text = f"{r.get('row_label') or ''} {' '.join(str(g) for g in (r.get('group_path') or []))}"
            if _PCT_SECTION_RE.search(sec_text):
                in_pct_section = True
            elif _NEW_TABLE_SECTION_RE.match(sec_text):
                in_pct_section = False
            continue
        cells = r.get("cells") or []
        if len(cells) != n_cols:
            width_mismatches.append(r_idx)
            continue
        p_cells = [
            parse_census_number(
                str(c),
                is_currency=is_currency_col[ci],
                is_area_aga=is_area_aga_col[ci],
                is_integer_count=(is_int_count_col[ci] and not in_pct_section),
            )
            for ci, c in enumerate(cells)
        ]
        parsed_by_pos[pos] = p_cells
        for c_idx, pc in enumerate(p_cells):
            if pc.is_illegible:
                illegible_cells.append((r_idx, c_idx, pc.raw))
            elif pc.is_blank:
                blank_coords.add((r_idx, c_idx))

        row_meta_text = f"{r.get('row_label') or ''} {' '.join(str(g) for g in (r.get('group_path') or []))}"
        if in_pct_section or _PCT_SECTION_RE.search(row_meta_text):
            pct_row_positions.add(pos)
        elif is_pure_count_schema:
            non_nil_raws = [pc.raw for pc in p_cells if not pc.is_nil and not pc.is_illegible and pc.value is not None]
            if len(non_nil_raws) >= 4:
                dec_cnt = sum(1 for raw in non_nil_raws if _DECIMAL_VAL_RE.search(raw))
                if dec_cnt / len(non_nil_raws) >= 0.60:
                    pct_row_positions.add(pos)

    checks: list[CheckResult] = []

    # 1. Horizontal Males + Females == Total
    mf_triples = [] if table_is_non_additive else detect_mf_total_triples(columns)
    for m_i, f_i, t_i in mf_triples:
        for pos, p_cells in parsed_by_pos.items():
            if pos in pct_row_positions:
                continue
            r = rows[pos]
            r_idx = row_idx_by_pos[pos]
            pm, pf, pt = p_cells[m_i], p_cells[f_i], p_cells[t_i]
            if pm.is_illegible or pf.is_illegible or pt.is_illegible:
                checks.append(
                    CheckResult(
                        rule="horizontal_m_plus_f",
                        status="skipped_illegible",
                        row_index=r_idx,
                        row_label=str(r.get("row_label") or ""),
                        col_indices=[m_i, f_i, t_i],
                    )
                )
                continue
            if pm.is_straddled and pf.is_spanned_placeholder and pm.value is not None:
                comp = pm.value
            elif pf.is_straddled and pm.is_spanned_placeholder and pf.value is not None:
                comp = pf.value
            elif pm.value is not None and pf.value is not None:
                comp = pm.value + pf.value
            else:
                continue
            if pt.value is None:
                continue
            if pm.is_blank and pf.is_blank and pt.is_blank:
                continue
            ctol = _col_tol(tol, is_fractional_col, [m_i, f_i, t_i], [pm, pf, pt])
            diff = comp - pt.value
            checks.append(
                CheckResult(
                    rule="horizontal_m_plus_f",
                    status="pass" if abs(diff) <= ctol else "fail",
                    row_index=r_idx,
                    row_label=str(r.get("row_label") or ""),
                    col_indices=[m_i, f_i, t_i],
                    computed=round(comp, 6),
                    printed=round(pt.value, 6),
                    diff=round(diff, 6),
                )
            )

    # 2a. Horizontal hierarchical splits (super_prefix != "") on complete/stitched tables
    is_unstitched_half = table.get("is_facing_spread_half") in ("verso_left", "recto_right")
    split_groups: list[tuple[int, list[int]]] = []
    if not table_is_non_additive:
        if not is_unstitched_half:
            split_groups.extend(detect_split_total_groups(columns))
        # Self-contained literacy breakdown (e.g. Bombay Form No. III) and PCA worker/activity partitions
        seen_split_pairs = {(t, tuple(sorted(p))) for t, p in split_groups}
        seen_split_targets = {t for t, _ in split_groups}
        for tot_i, parts in detect_literacy_breakdown_groups(columns):
            if tot_i not in seen_split_targets:
                split_groups.append((tot_i, parts))
                seen_split_targets.add(tot_i)
                seen_split_pairs.add((tot_i, tuple(sorted(parts))))
        if not is_unstitched_half:
            for tot_i, parts in detect_pca_cross_spread_groups(columns):
                sig = (tot_i, tuple(sorted(parts)))
                if sig not in seen_split_pairs:
                    split_groups.append((tot_i, parts))
                    seen_split_pairs.add(sig)

    for tot_i, part_indices in split_groups:
        for pos, p_cells in parsed_by_pos.items():
            if pos in pct_row_positions:
                continue
            r = rows[pos]
            r_idx = row_idx_by_pos[pos]
            pt = p_cells[tot_i]
            p_parts = [p_cells[j] for j in part_indices]
            if pt.is_illegible or any(p.is_illegible for p in p_parts):
                checks.append(
                    CheckResult(
                        rule="horizontal_split_total",
                        status="skipped_illegible",
                        row_index=r_idx,
                        row_label=str(r.get("row_label") or ""),
                        col_indices=[tot_i, *part_indices],
                    )
                )
                continue
            if pt.value is None or any(p.value is None for p in p_parts):
                continue
            if pt.is_blank and all(p.is_blank for p in p_parts):
                continue
            comp = sum(p.value for p in p_parts)  # type: ignore[misc]
            ctol = _col_tol(tol, is_fractional_col, [tot_i, *part_indices], [pt, *p_parts])
            diff = comp - pt.value
            checks.append(
                CheckResult(
                    rule="horizontal_split_total",
                    status="pass" if abs(diff) <= ctol else "fail",
                    row_index=r_idx,
                    row_label=str(r.get("row_label") or ""),
                    col_indices=[tot_i, *part_indices],
                    computed=round(comp, 6),
                    printed=round(pt.value, 6),
                    diff=round(diff, 6),
                )
            )

    # 2b. Horizontal cross-religion / cross-group sums (only on complete/stitched tables)
    if not table_is_non_additive and not _looks_like_half_table(table, columns):
        for tot_i, part_indices in detect_cross_religion_groups(
            columns,
            table_title=table_title_str,
            footnotes=table.get("footnotes"),
        ):
            for pos, p_cells in parsed_by_pos.items():
                if pos in pct_row_positions:
                    continue
                r = rows[pos]
                r_idx = row_idx_by_pos[pos]
                pt = p_cells[tot_i]
                p_parts = [p_cells[j] for j in part_indices]
                if pt.is_illegible or any(p.is_illegible for p in p_parts):
                    checks.append(
                        CheckResult(
                            rule="horizontal_cross_religion_sum",
                            status="skipped_illegible",
                            row_index=r_idx,
                            row_label=str(r.get("row_label") or ""),
                            col_indices=[tot_i, *part_indices],
                        )
                    )
                    continue
                if pt.value is None or any(p.value is None for p in p_parts):
                    continue
                if pt.is_blank and all(p.is_blank for p in p_parts):
                    continue
                comp = sum(p.value for p in p_parts)  # type: ignore[misc]
                ctol = _col_tol(tol, is_fractional_col, [tot_i, *part_indices], [pt, *p_parts])
                diff = comp - pt.value
                checks.append(
                    CheckResult(
                        rule="horizontal_cross_religion_sum",
                        status="pass" if abs(diff) <= ctol else "fail",
                        row_index=r_idx,
                        row_label=str(r.get("row_label") or ""),
                        col_indices=[tot_i, *part_indices],
                        computed=round(comp, 6),
                        printed=round(pt.value, 6),
                        diff=round(diff, 6),
                    )
                )

    # 3. Horizontal 100% percentage distribution checks
    is_verso_half = table.get("is_facing_spread_half") == "verso_left" or (
        table.get("page_class") == "statistical_table_spread_verso"
    )
    is_recto_half = table.get("is_facing_spread_half") == "recto_right" or (
        table.get("page_class") == "statistical_table_spread_recto"
    )
    for pct_cols in detect_percentage_groups(columns):
        # Skip percentage distributions sliced across the gutter on an unstitched half
        if is_verso_half and pct_cols[-1] == n_cols - 1:
            last_leaf = _leaf_header(columns[pct_cols[-1]])
            has_hyphen_cut = any(
                str(h).rstrip().endswith("-")
                for h in (columns[pct_cols[0]].get("header_path") or [])[:-1]
            )
            is_terminal_age = bool(
                re.search(
                    r"^(?:above|over)\s+\d+(?:\s+years?(?:\s+of\s+age)?)?$|and\s+upwards|\b60\+\b|\btotal\b|\bunknown\b",
                    last_leaf,
                )
            )
            if has_hyphen_cut or not is_terminal_age:
                continue
        if is_recto_half and pct_cols[0] == 0:
            first_leaf = _leaf_header(columns[pct_cols[0]])
            if not re.search(r"(?:not\s+exceeding|under\s+1|up\s+to\s+1|below\s+1)", first_leaf):
                continue
        for pos, p_cells in parsed_by_pos.items():
            r = rows[pos]
            r_idx = row_idx_by_pos[pos]
            grp = [p_cells[c] for c in pct_cols]
            if any(pc.is_illegible for pc in grp):
                checks.append(
                    CheckResult(
                        rule="horizontal_pct_100",
                        status="skipped_illegible",
                        row_index=r_idx,
                        row_label=str(r.get("row_label") or ""),
                        col_indices=pct_cols,
                    )
                )
                continue
            if any(pc.value is None for pc in grp):
                continue
            if all(pc.is_blank for pc in grp):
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
                    row_label=str(r.get("row_label") or ""),
                    col_indices=pct_cols,
                    computed=round(comp, 4),
                    printed=100.0,
                    diff=round(diff, 4),
                )
            )

    # 4 & 5. Vertical checks (entity triples, sex-stratified totals, group subtotals, grand totals)
    _run_vertical_checks(
        checks=checks,
        rows=rows,
        row_idx_by_pos=row_idx_by_pos,
        parsed_by_pos=parsed_by_pos,
        columns=columns,
        skip_col=skip_col,
        is_currency_col=is_fractional_col,
        tol=tol,
        pct_row_positions=pct_row_positions,
    )

    return ReconciliationReport(
        n_columns=n_cols,
        n_rows=len(rows),
        width_mismatches=width_mismatches,
        illegible_cells=illegible_cells,
        checks=checks,
        printed_col_continuity=col_continuity,
        blank_coords=blank_coords,
    )


def _norm_religion(text: str) -> str:
    s = _norm_hdr_token(text)
    if s in ("hindoos", "hindus", "hindoo", "hindu"):
        return "hindus"
    if s in ("mahomedans", "mahommedans", "muhammadans", "muslims", "mussulmans"):
        return "mahomedans"
    if s in ("buddhists", "buddhist", "jains", "buddhists and jains"):
        return "buddhists"
    if s in ("christians", "christian"):
        return "christians"
    if s in ("others", "other"):
        return "others"
    if _is_total_top_token(s):
        return "all_religions"
    return s


def _norm_age_bucket(text: str) -> str:
    s = _norm_hdr_token(text)
    m_rng = _AGE_RANGE_RE.search(s)
    if m_rng:
        return f"({int(m_rng.group(1))},{int(m_rng.group(2))}]"
    m_up = _AGE_UPPER_RE.search(s)
    if m_up:
        return f"(0,{int(m_up.group(1))}]"
    m_lo = _AGE_LOWER_RE.search(s)
    if m_lo:
        return f"({int(m_lo.group(1))},+inf)"
    return s


def _extract_geo_and_sex(row: dict[str, Any]) -> tuple[str, str | None]:
    raw_lbl = _strip_label_dots(str(row.get("row_label") or ""))
    gp = row.get("group_path") or []
    gp_last = _strip_label_dots(str(gp[-1])) if gp else ""
    if _is_pure_sex_label(row, "male"):
        return _norm_geo(gp_last), "males"
    if _is_pure_sex_label(row, "female"):
        return _norm_geo(gp_last), "females"
    if _is_total_label(row):
        return _norm_geo(gp_last), "total"
    # Combined label like '1. Kurveer .. Males ..' or 'Total.. Males ..'
    m_sex = re.search(r"\b(males?|females?)\b", raw_lbl, re.IGNORECASE)
    if m_sex:
        sex_tok = "males" if m_sex.group(1).lower().startswith("male") else "females"
        geo_part = raw_lbl[: m_sex.start()].strip()
        geo_norm = _norm_geo(geo_part) or _norm_geo(gp_last)
        return geo_norm, sex_tok
    return _norm_geo(raw_lbl or gp_last), None


def _table_label(tbl: dict[str, Any], fallback_idx: int) -> str:
    tid = tbl.get("table_id")
    if tid:
        return str(tid)
    scans = tbl.get("source_scan_pages") or []
    if scans:
        return f"scan_n{int(scans[0]):04d}"
    pp = tbl.get("printed_page_number")
    if pp:
        return f"p_{pp}"
    return f"table_{fallback_idx}"


def _classify_cross_table(cols: list[dict[str, Any]]) -> str | None:
    if not cols:
        return None
    joined = " | ".join(" > ".join(str(h) for h in (c.get("header_path") or [])) for c in cols).lower()
    has_pct = "percent" in joined or "per cent" in joined or "%" in joined
    has_lit = "read and write" in joined or "under instruction" in joined
    has_age = "year" in joined or "exceeding" in joined
    if not has_age:
        return None
    if has_lit:
        return "lit_pct" if has_pct else "lit_count"
    if has_pct:
        return "age_pct"
    if any(len(c.get("header_path") or []) == 2 for c in cols):
        return "age_count"
    return None


def _match_geo(target_geo: str, candidate_geos: set[str]) -> str | None:
    if not target_geo:
        return None
    if target_geo in candidate_geos:
        return target_geo
    best_cand: str | None = None
    best_score = 0.0
    for cand in candidate_geos:
        score = SequenceMatcher(None, target_geo, cand).ratio()
        if score >= 0.85 and score > best_score:
            best_score = score
            best_cand = cand
    return best_cand


def reconcile_cross_tables(
    tables: list[dict[str, Any]],
    pct_tol: float = 0.05,
) -> list[dict[str, Any]]:
    """Verify II.A <-> II.B age percentages and III.A <-> III.B literacy percentages across tables."""
    unwrapped = [
        t.get("extraction") if isinstance(t.get("extraction"), dict) else t for t in tables
    ]

    # Indexes:
    # age_count[(geo, sex, rel)][age_bucket] = (ParsedCell, table_label)
    age_count: dict[tuple[str, str, str], dict[str, tuple[ParsedCell, str, int]]] = {}
    age_pct: dict[tuple[str, str, str], list[tuple[str, ParsedCell, str]]] = {}

    # lit_count[(geo, sex, rel, age)] = {"persons": (ParsedCell, lbl), "literate": (ParsedCell, lbl)}
    lit_count: dict[tuple[str, str, str, str], dict[str, tuple[ParsedCell, str]]] = {}
    lit_pct: list[tuple[str, str, str, str, ParsedCell, str]] = []

    for t_idx, tbl in enumerate(unwrapped):
        cols = tbl.get("columns") or []
        rows = tbl.get("rows") or []
        kind = _classify_cross_table(cols)
        if kind is None:
            continue
        t_lbl = _table_label(tbl, t_idx)

        for r in rows:
            if r.get("row_type") == "section_header":
                continue
            cells = r.get("cells") or []
            if len(cells) != len(cols):
                continue
            geo, sex = _extract_geo_and_sex(r)
            if not geo:
                continue

            if kind == "age_count" and sex:
                for ci, col in enumerate(cols):
                    hp = col.get("header_path") or []
                    if len(hp) < 2:
                        continue
                    rel = _norm_religion(hp[0])
                    age = _norm_age_bucket(hp[-1])
                    pc = parse_census_number(
                        str(cells[ci]),
                        is_currency=is_currency_column(col),
                        is_area_aga=is_area_aga_column(col),
                        is_integer_count=is_integer_count_column(col),
                    )
                    age_count.setdefault((geo, sex, rel), {})[age] = (pc, t_lbl, ci)

            elif kind == "age_pct" and sex:
                for ci, col in enumerate(cols):
                    hp = col.get("header_path") or []
                    if len(hp) < 2:
                        continue
                    rel = _norm_religion(hp[0])
                    age = _norm_age_bucket(hp[-1])
                    pc = parse_census_number(str(cells[ci]))
                    age_pct.setdefault((geo, sex, rel), []).append((age, pc, t_lbl))

            elif kind == "lit_count" and sex:
                for ci, col in enumerate(cols):
                    hp = col.get("header_path") or []
                    if len(hp) != 3:
                        continue
                    rel = _norm_religion(hp[0])
                    age = _norm_age_bucket(hp[1])
                    metric = _canonical_leaf_metric(hp[2])
                    if metric not in ("num_persons", "num_literate"):
                        continue
                    pc = parse_census_number(
                        str(cells[ci]),
                        is_currency=is_currency_column(col),
                        is_area_aga=is_area_aga_column(col),
                        is_integer_count=is_integer_count_column(col),
                    )
                    slot = lit_count.setdefault((geo, sex, rel, age), {})
                    slot["persons" if metric == "num_persons" else "literate"] = (pc, t_lbl)

            elif kind == "lit_pct":
                for ci, col in enumerate(cols):
                    hp = col.get("header_path") or []
                    if len(hp) < 4:
                        continue
                    rel = _norm_religion(hp[0])
                    col_sex = _norm_hdr_token(hp[-2])
                    if col_sex in ("male", "males"):
                        col_sex = "males"
                    elif col_sex in ("female", "females"):
                        col_sex = "females"
                    else:
                        continue
                    age = _norm_age_bucket(hp[-1])
                    pc = parse_census_number(str(cells[ci]))
                    lit_pct.append((geo, col_sex, rel, age, pc, t_lbl))

    results: list[dict[str, Any]] = []

    # 1. Verify II.A <-> II.B
    count_geos_by_sr: dict[tuple[str, str], set[str]] = {}
    for g, sx, rl in age_count:
        count_geos_by_sr.setdefault((sx, rl), set()).add(g)

    for (geo, sex, rel), pct_entries in age_pct.items():
        matched_geo = _match_geo(geo, count_geos_by_sr.get((sex, rel), set()))
        if matched_geo is None:
            continue
        cnt_map = age_count[(matched_geo, sex, rel)]
        if len(cnt_map) < 4:
            continue

        # Order count buckets by column index in case an OCR typo altered one age label
        ordered_cnt = sorted(cnt_map.items(), key=lambda kv: kv[1][2])
        cnt_buckets = [b for b, _ in ordered_cnt]
        has_full_span = any(b.startswith("(0,") for b in cnt_buckets) and any(
            b.endswith(",+inf)") for b in cnt_buckets
        )
        pct_vals_present = [p.value for _, p, _ in pct_entries if p.value is not None]
        pct_sum_ok = bool(pct_vals_present) and (95.0 <= sum(pct_vals_present) <= 105.0)
        if not (has_full_span or pct_sum_ok):
            continue
        cnt_cells = [v[0] for _, v in ordered_cnt]
        cnt_tbl = ordered_cnt[0][1][1]
        pct_tbl = pct_entries[0][2]

        if any(pc.is_illegible for pc in cnt_cells) or any(p.is_illegible for _, p, _ in pct_entries):
            results.append(
                {
                    "rule": "cross_table_age_pct",
                    "status": "skipped_illegible",
                    "geography": geo,
                    "sex": sex,
                    "religion": rel,
                    "age_bucket": "*",
                    "count_table": cnt_tbl,
                    "pct_table": pct_tbl,
                    "computed": None,
                    "printed": None,
                    "diff": None,
                    "details": "Illegible cell in II.A/II.B series.",
                }
            )
            continue
        if any(pc.value is None for pc in cnt_cells):
            continue
        denom = sum(pc.value for pc in cnt_cells)  # type: ignore[misc]
        for pos, (age, pc_pct, _) in enumerate(pct_entries):
            if pc_pct.value is None:
                continue
            if age in cnt_map:
                cnt_cell = cnt_map[age][0]
            elif len(pct_entries) == len(ordered_cnt):
                cnt_cell = ordered_cnt[pos][1][0]
            else:
                continue
            if denom == 0.0:
                if abs(pc_pct.value) <= pct_tol:
                    continue
                results.append(
                    {
                        "rule": "cross_table_age_pct",
                        "status": "fail",
                        "geography": geo,
                        "sex": sex,
                        "religion": rel,
                        "age_bucket": age,
                        "count_table": cnt_tbl,
                        "pct_table": pct_tbl,
                        "computed": 0.0,
                        "printed": round(pc_pct.value, 4),
                        "diff": round(-pc_pct.value, 4),
                        "details": "Zero count population with non-zero printed percentage.",
                    }
                )
                continue
            comp_pct = (cnt_cell.value / denom) * 100.0  # type: ignore[operator]
            diff = comp_pct - pc_pct.value
            results.append(
                {
                    "rule": "cross_table_age_pct",
                    "status": "pass" if abs(diff) <= pct_tol else "fail",
                    "geography": geo,
                    "sex": sex,
                    "religion": rel,
                    "age_bucket": age,
                    "count_table": cnt_tbl,
                    "pct_table": pct_tbl,
                    "computed": round(comp_pct, 4),
                    "printed": round(pc_pct.value, 4),
                    "diff": round(diff, 4),
                    "details": "",
                }
            )

    # 2. Verify III.A <-> III.B
    lit_geos_by_sra: dict[tuple[str, str, str], set[str]] = {}
    lit_geos_by_sa: dict[tuple[str, str], set[str]] = {}
    for g, sx, rl, ag in lit_count:
        lit_geos_by_sra.setdefault((sx, rl, ag), set()).add(g)
        lit_geos_by_sa.setdefault((sx, ag), set()).add(g)

    for geo, sex, rel, age, pc_pct, pct_tbl in lit_pct:
        if pc_pct.is_illegible:
            results.append(
                {
                    "rule": "cross_table_literacy_pct",
                    "status": "skipped_illegible",
                    "geography": geo,
                    "sex": sex,
                    "religion": rel,
                    "age_bucket": age,
                    "count_table": "",
                    "pct_table": pct_tbl,
                    "computed": None,
                    "printed": None,
                    "diff": None,
                    "details": "Illegible cell in III.B.",
                }
            )
            continue
        if pc_pct.value is None:
            continue

        if rel == "all_religions":
            matched_geo = _match_geo(geo, lit_geos_by_sa.get((sex, age), set()))
            if matched_geo is None:
                continue
            rel_slots = [
                (rl, lit_count[(matched_geo, sex, rl, age)])
                for g2, sx2, rl, ag2 in list(lit_count)
                if g2 == matched_geo and sx2 == sex and ag2 == age and rl != "all_religions"
            ]
            if len(rel_slots) < 2:
                continue
            if not all("persons" in sl and "literate" in sl for _, sl in rel_slots):
                continue
            p_cells = [sl["persons"][0] for _, sl in rel_slots]
            l_cells = [sl["literate"][0] for _, sl in rel_slots]
            cnt_tbl = rel_slots[0][1]["persons"][1]
            if any(x.is_illegible for x in (*p_cells, *l_cells)):
                results.append(
                    {
                        "rule": "cross_table_literacy_pct",
                        "status": "skipped_illegible",
                        "geography": geo,
                        "sex": sex,
                        "religion": rel,
                        "age_bucket": age,
                        "count_table": cnt_tbl,
                        "pct_table": pct_tbl,
                        "computed": None,
                        "printed": None,
                        "diff": None,
                        "details": "Illegible cell in III.A aggregate.",
                    }
                )
                continue
            if any(x.value is None for x in (*p_cells, *l_cells)):
                continue
            persons = sum(x.value for x in p_cells)  # type: ignore[misc]
            literate = sum(x.value for x in l_cells)  # type: ignore[misc]
        else:
            matched_geo = _match_geo(geo, lit_geos_by_sra.get((sex, rel, age), set()))
            if matched_geo is None:
                continue
            slot = lit_count[(matched_geo, sex, rel, age)]
            if "persons" not in slot or "literate" not in slot:
                continue
            pc_p, cnt_tbl = slot["persons"]
            pc_l, _ = slot["literate"]
            if pc_p.is_illegible or pc_l.is_illegible:
                results.append(
                    {
                        "rule": "cross_table_literacy_pct",
                        "status": "skipped_illegible",
                        "geography": geo,
                        "sex": sex,
                        "religion": rel,
                        "age_bucket": age,
                        "count_table": cnt_tbl,
                        "pct_table": pct_tbl,
                        "computed": None,
                        "printed": None,
                        "diff": None,
                        "details": "Illegible cell in III.A.",
                    }
                )
                continue
            if pc_p.value is None or pc_l.value is None:
                continue
            persons, literate = pc_p.value, pc_l.value

        if persons == 0.0:
            if abs(pc_pct.value) <= pct_tol:
                continue
            results.append(
                {
                    "rule": "cross_table_literacy_pct",
                    "status": "fail",
                    "geography": geo,
                    "sex": sex,
                    "religion": rel,
                    "age_bucket": age,
                    "count_table": cnt_tbl,
                    "pct_table": pct_tbl,
                    "computed": 0.0,
                    "printed": round(pc_pct.value, 4),
                    "diff": round(-pc_pct.value, 4),
                    "details": "Zero denominator population with non-zero literacy percentage.",
                }
            )
            continue

        comp_pct = (literate / persons) * 100.0
        diff = comp_pct - pc_pct.value
        results.append(
            {
                "rule": "cross_table_literacy_pct",
                "status": "pass" if abs(diff) <= pct_tol else "fail",
                "geography": geo,
                "sex": sex,
                "religion": rel,
                "age_bucket": age,
                "count_table": cnt_tbl,
                "pct_table": pct_tbl,
                "computed": round(comp_pct, 4),
                "printed": round(pc_pct.value, 4),
                "diff": round(diff, 4),
                "details": "",
            }
        )

    return results
