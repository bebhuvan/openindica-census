# OpenIndica-Census

A standalone, scholarly-grade digitization and mathematical reconciliation pipeline for the **Historical Census of India** (chronologically from **1871–72** onward), built as an independent project under **Project Open Indica**.

> **Isolation:** Completely separate from `akshara_new` and `OpenIndica` (prose/gazetteer pipeline). All schemas, prompts, validators, catalogs, and benchmarks for dense statistical/tabular archival volumes live here.

## Design Invariants

1. **100% Archival Fidelity (Diplomatic Layer):** Never silently modernize spelling, "fix" original 19th-century printer's errors, or drop footnotes, headnotes, or marginalia.
2. **Mathematical Ground Truth:** Every statistical table is deterministically audited for row sums, column sums, subtotals, grand totals, and demographic identities (`Persons = Males + Females`, `Total = Rural + Urban`, decadal variation).
3. **3-Way Cell Verdicts:** Every discrepancy is resolved into one of:
   - `verified_exact` — matches arithmetic & scan.
   - `extraction_error_healed` — caught by validator and fixed via Tier-2 crop/upscale or model escalation (logged explicitly).
   - `source_print_error` — confirmed against the original scan and recorded in `errata_ledger.csv` without altering the diplomatic value.
4. **One-Click Visual Provenance:** Every table, row, and cell links back to the exact upstream scan (`archive.org/details/<ia_id>/page/n<N>` or mirrored official PDF page) with SHA-256 hashes.
5. **Research-Ready Multi-Format Releases:** Diplomatic CSV, Tidy CSV, Parquet, DuckDB/SQLite, Frictionless `datapackage.json`, `tables_manifest.json`, `errata_ledger.csv`, `QA_REPORT.json`, and `MANIFEST.sha256`.

## Repository Layout

```text
OpenIndica-Census/
├── catalogs/               # Chronological master catalogs of high-DPI official scans (1871-72+)
├── docs/                   # Architecture, layout taxonomy, and empirical experiment reports
├── prompts/                # Versioned, SHA-256-tracked extraction prompts
├── schemas/                # Strict JSON schemas for page classification and table extraction
├── src/openindica_census/  # Core pipeline (discovery, routing, extraction, stitching, reconciliation, export)
├── eval/                   # Stratified multi-era canary benchmarks & empirical experiments
├── scripts/                # Discovery & one-off audit utilities
├── tests/                  # Deterministic unit tests for math reconciliation, stitching & parsers
└── data/                   # Gitignored runtime dir (raw scans, canary images, intermediate JSONL, exports)
```

## Quickstart

```bash
cd ~/Documents/OpenIndica-Census
cp .env.example .env   # Add META_API_KEY (and GEMINI_API_KEY for Tier-2 escalation)
uv sync --extra dev
uv run pytest
```
