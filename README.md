# OpenIndica-Census

A standalone, scholarly-grade digitization and mathematical reconciliation pipeline for the **Historical Census of India** (chronologically from **1871–72** onward), built as an independent project under **Project Open Indica**.

> **Isolation:** Completely separate from `akshara_new` and `OpenIndica` (prose/gazetteer pipeline). All schemas, prompts, validators, catalogs, and benchmarks for dense statistical/tabular archival volumes live here.

## Design Invariants

1. **Two-Stage Cost & Provenance Separation:**
   - **Stage 1 (`extract-volume`)**: Immutable raw API payloads (`stage1/raw/`), zoomed proof crops (`stage1/crops/`), PaddleOCR-VL-1.8 layout sidecars (`pages/paddle/`), per-page checkpoints (`pages/nXXXX.json`), SHA-256 prompt/schema/image provenance, `_w3000` gutter recovery, 2D col-row tiling, and two-stage zoomed errata corroboration.
   - **Stage 2 (`assemble-volume` / `--stage2-only`)**: Purely deterministic, `$0` API cost offline assembly — schema validation/coercion, facing-spread pairing, vertical continuation stitching, intra-table & cross-table (`II.A <-> II.B`, `III.A <-> III.B`) reconciliation, printed page continuity checks, and full release export.
2. **100% Archival Fidelity (Diplomatic Layer):** Never silently modernize spelling, "fix" original 19th-century printer's errors, or drop footnotes, headnotes, prose commentary, or marginalia.
3. **Mathematical Ground Truth:** Every statistical table is deterministically audited for row/column sums, `Rs. a. p.` currency arithmetic (`1 Rs = 16 a = 192 p`), multi-block subtotals/grand totals, `Males + Females == Total`, percentage sums (`100.00 ± 0.10`), cross-religion identities, split-total livelihood groups, and cross-table rate checks.
4. **6-Way Cell Provenance Status:**
   - `verified_exact` — matches arithmetic & scan directly.
   - `verified_after_rescan` — OCR slip healed via zoomed crop/tiling/escalation (`crop_provenance_ref` tracked).
   - `source_print_error` — corroborated by independent zoomed 2× witnesses and logged in `errata_ledger.csv` with crop proof.
   - `discrepancy_unverified` — unresolved check failure flagged for scholarly inspection in `verification_report.html`.
   - `illegible` — ink blot, spine-bound edge, or physical tear (`[illegible]`).
   - `unchecked` — table contains no summable internal/cross-column arithmetic identities (`pass_rate: null`).
5. **Research-Ready Multi-Format Releases (`release/`):** Per-table Diplomatic & Tidy CSV/Parquet, volume-wide `volume_tidy.parquet`, `volume.duckdb`, `volume.sqlite` (+ FTS5 `pages_fts` & `paddle_ocr`), `volume_tidy.dta` (Stata extended missing codes `.a` nil, `.b` illegible, `.c` straddled), `volume_tables.xlsx`, `pages.jsonl`, `paddle_ocr.jsonl`, `volume_narrative.md`, `volume_full.md`, `volume_reader.html`, `README.md`, `geography_entities.csv`, `errata_ledger.csv`, `verification_report.html` + `crops/`, Frictionless `datapackage.json`, `croissant.json`, `ddi_codebook.xml`, `CITATION.cff`, `citation.bib`, `QA_REPORT.json`, and `MANIFEST.sha256`.

## Repository Layout

```text
OpenIndica-Census/
├── catalogs/               # Chronological master catalogs of high-DPI official scans (1871-72+)
├── docs/                   # Architecture, model routing, layout taxonomy, and learning log
├── prompts/                # Versioned, SHA-256-tracked extraction prompts
├── schemas/                # Strict JSON schemas for page classification and table extraction
├── src/openindica_census/  # Core pipeline (ia_client, paddle_client, llm_clients, tiling, stitch, reconcile, provenance, narrative, export, pipeline, cli)
├── eval/                   # Stratified multi-era canary benchmarks & empirical experiments
├── scripts/                # Discovery & canary fetch utilities
├── tests/                  # Deterministic unit tests for math, currency, tiling, stitching & export
└── data/                   # Gitignored runtime dir (scans, pages, stage1 logs/crops, releases)
```

## Quickstart

```bash
cd ~/Documents/OpenIndica-Census
cp .env.example .env   # Add META_API_KEY, DASHSCOPE_API_KEY, PADDLEOCR_API_KEY (and GEMINI_API_KEY)
uv sync --extra dev
uv run pytest && uv run ruff check src tests eval scripts

# Full volume run (Stage 1 + Stage 2; --backup supports helium, hydrogen [default], qwen, or none)
uv run oicensus run-volume variouscensusin05unkngoog --start 318 --end 337 --backup helium -o data/out_dir -w 4

# Re-run Stage 2 only ($0 API cost) from cached pages/ checkpoints
uv run oicensus assemble-volume variouscensusin05unkngoog -o data/out_dir
```
