# OpenIndica-Census

A standalone, scholarly-grade archival digitization, multi-witness verification, and mathematical reconciliation pipeline for the **Historical Census of India** (chronologically from **1871–72** through **1991+**), built under **Project Open Indica** in collaboration with **Data for India (DFI)**.

> **Project Isolation:** Completely independent from `OpenIndica` and `akshara_new` (prose/gazetteer pipelines). All tabular extraction prompts, strict JSON schemas, multi-spread stitchers, algebraic solvers, historical unit parsers, catalogs, and benchmarks live here.
>
> **Start Here:**
> - **[`INTENT.md`](INTENT.md)** — Durable mission, **Data for India (DFI)** collaboration brief, 3-layer archival fidelity invariants, and anti-Goodharting philosophy.
> - **[`AGENTS.md`](AGENTS.md)** — Engineering rules, `$0` Stage-2 cost discipline, model-routing knobs, and zero-sprawl conventions.
> - **[`docs/MODEL_ROUTING.md`](docs/MODEL_ROUTING.md)** & **[`docs/LAYOUT_TAXONOMY.md`](docs/LAYOUT_TAXONOMY.md)** — 140+ knob-controlled golden benchmark runs across 24 VLM/OCR configurations and multi-era typographic challenges.

---

## Architecture & Two-Stage Pipeline

Historical Census tables are dense quantitative records where a single dropped digit, misaligned facing-page gutter, or silently modernized toponym corrupts downstream research. **OpenIndica-Census** pairs tiered Vision-Language Models + an independent `PaddleOCR-VL-1.8` secondary witness with deterministic Python stitchers and algebraic solvers — strictly separating paid visual perception (**Stage 1**) from `$0` deterministic assembly, mathematical auditing, and human-review packaging (**Stage 2**).

```mermaid
flowchart TD
    A["Archival Scans & PDFs<br/>(Internet Archive JP2/JPEG + Census Digital Library PDFs)"] --> B["Ingest & Zero-Drift Orientation<br/>(ia_client.py / pdf_client.py: JBIG2 detection + 90°/270° broadsheet pre-rotation)"]
    B --> C1["Stage 1 Primary VLM<br/>(muse-ember-1.1 + 2D col-row tiling + _w3000 gutter/row crops + Tier-2 fallback)"]
    B --> C2["Stage 1 Parallel Witness<br/>(PaddleOCR-VL-1.8 full-document layout bboxes & HTML/Markdown tables)"]
    C1 --> D["Immutable Stage-1 Cache<br/>(pages/nXXXX.json, pages/paddle/nXXXX.paddle.json, stage1/raw/, stage1/crops/)"]
    C2 --> D
    D --> E["Stage 2 ($0 Offline Assembly — oicensus assemble-volume)<br/>1. Schema validation & N-spread horizontal chaining + vertical continuation stitching<br/>2. Anti-Goodhart 2D orthogonal PaddleOCR witness cell healing<br/>3. Multi-era algebraic reconciliation (P=M+F, T=R+U, U.A., workers, 100%, Rs.a.p., A.G.A.)<br/>4. Prioritized Human Reviewer Package (P1 / P2 / P3) + 5-Layer Provenance Export"]
    E --> F1["Primary Scholarly Release (release/)<br/>Diplomatic & Tidy CSV/Parquet, DuckDB, SQLite FTS5, Stata .dta, Excel, HTML/MD"]
    E --> F2["Human Review Package (release/)<br/>HUMAN_REVIEW_GUIDE.md, verification_queue.csv, Reviewer_Checklist, crops/"]
    E --> F3["Segregated Secondary Corpus (release/paddle_ocr/)<br/>pages.jsonl, full_document.md, tables_html/, tables_csv/, witness_comparison.parquet"]
```

---

## Multi-Era Verified Benchmark (`1872–1991`)

All 8 multi-era releases below are deterministically reproducible offline via `$0` Stage-2 assembly (`uv run oicensus assemble-volume <doc_id> -o data/<dir>`) and pass `sha256sum -c --quiet MANIFEST.sha256`:

| Era & Publication | Source Type | Pages *(Table Scans)* | Stitched Tables | Math Checks (`Passed / Total`) | Math Pass `%` | `$0` 2D Heals | `PaddleOCR` Agree `%` | Review Queue (`P1 / P2 / P3`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **1872** Bombay Presidency Part III | Internet Archive | 766 *(730)* | 331 | `85,496 / 98,862` | **86.48%** | 53 | **91.21%** | `2,252 / 2,790 / 10,576` |
| **1951** India Vol. I Part I-B Appendices | 1-bit JBIG2 PDF | 24 *(24)* | 1 *(16-col)* | `232 / 238` | **97.48%** | 0 | **97.04%** | `0 / 2 / 4` |
| **1961** All-India Union PCA (`pp. 85–103`) | 300-PPI Grayscale PDF | 19 *(18)* | 1 *(49-col, 3-spread)* | `5,893 / 5,922` | **99.51%** | 0 | **98.88%** | `0 / 0 / 29` |
| **1971** All-India Union PCA (`pp. 51–69`) | 400-PPI Grayscale PDF | 19 *(16)* | 2 *(incl. 52-col, 3-spread)* | `3,193 / 3,415` | **93.50%** | 10 | **92.66%** | `0 / 157 / 65` |
| **1971** Introductory Broadsheet (`90°` Rotated) | 400-PPI Sideways PDF | 2 *(2)* | 1 *(9×92)* | `523 / 540` | **96.85%** | 0 | **99.38%** | `0 / 0 / 17` |
| **1981** All-India PCA (`n0081–n0098`) | 360-PPI 24-bit RGB IA | 18 *(18)* | 1 *(31-col, 3-spread)* | `1,869 / 1,870` | **99.95%** | 0 | **99.94%** | `1 / 0 / 1` |
| **1981** Kerala District Census Handbook | 300-PPI RGB IA | 12 *(11)* | 3 *(incl. 18-col, 3-spread)* | `75 / 76` | **98.68%** | 0 | **81.56%** | `0 / 0 / 1` |
| **1991** India Paper 1 — Religion | 1-bit JBIG2 PDF | 14 *(10)* | 3 *(27- & 28-col, 2-spread)* | `1,017 / 1,023` | **99.41%** | 0 | **100.00%** | `0 / 0 / 6` |

---

## Quickstart & CLI Reference

### 1. Installation & Test Suite

```bash
git clone https://github.com/bebhuvan/openindica-census.git
cd openindica-census
cp .env.example .env   # Configure META_API_KEY, PADDLEOCR_API_KEY, GEMINI_API_KEY, DASHSCOPE_API_KEY
uv sync --extra dev

# Run deterministic unit/integration tests and strict linter ($0 API spend)
uv run ruff check src tests eval scripts
uv run pytest -v
```

### 2. Core Pipeline Commands (`oicensus`)

```bash
# Full end-to-end Internet Archive volume slice (Stage 1 extraction + Stage 2 assembly)
# --backup supports: flash, qwen-flash, helium, hydrogen (default), qwen, or none
uv run oicensus run-volume variouscensusin05unkngoog --start 318 --end 337 --backup flash -o data/out_dir -w 4

# Full end-to-end Local PDF run (e.g., Census of India Digital Library PDF, with automatic 1-bit JBIG2 detection)
uv run oicensus run-volume census_1961_pca --pdf /path/to/1961_pca.pdf --start 85 --end 103 \
  --source-url "https://censusindia.gov.in/nada/index.php/catalog/32530" --backup flash -o data/pca_1961 -w 4

# Stage 2 ONLY ($0.00 offline re-assembly, stitching, reconciliation, human-review guide & multi-format export)
uv run oicensus assemble-volume variouscensusin05unkngoog -o data/out_dir

# Verify cryptographic integrity of every file in a volume release
(cd data/out_dir/release && sha256sum -c --quiet MANIFEST.sha256)

# Standalone single-table reconciliation or bundle export
uv run oicensus reconcile path/to/extracted_page.json
uv run oicensus export path/to/extracted_page.json -o data/table_bundle --table-id t001 --source-url "https://..."
```

---

## Release Bundle Anatomy (`data/<volume>/release/`)

Every volume ships as a self-contained, cryptographically hashed archival package organized for four distinct audiences:

### 1. Post-Extraction Human Review & Quality Verification Package
- **`HUMAN_REVIEW_GUIDE.md`** — Researcher-ready post-extraction verification checklist featuring an Executive Triage Summary, a **15-Second Human Reviewer Protocol**, a Page Hotspot Summary Table, and page-by-page `[ ]` Markdown checkboxes grouped by physical `scan_page` across 3 actionable Priority Tiers:
  - **`P1_ILLEGIBLE`** — Physical scan damage, ink blots, or tight binding gutters (`[illegible]`), paired with zoomed `crops/*.jpg` and any independent `PaddleOCR` reading.
  - **`P2_WITNESS_SPLIT_MATH_FAIL`** — Highest-ROI human fixes: failed algebraic equations where primary VLM (`muse-ember-1.1`) and independent `PaddleOCR-VL-1.8` disagree on one or more participating cells — pinpointing the exact suspect cell(s), inline `VLM` vs. `Paddle` readings, multi-spread physical `scan_page` coordinates, and signed residual `Δ = Extracted LHS − Computed RHS`.
  - **`P3_PRINTED_ERRATUM_CANDIDATE`** — Failed equations where both witnesses agree on the printed digits (or single-witness), guiding reviewers to check bottom-of-page `*`/`†` footnotes or confirm genuine historical typesetter errata (`confirmed_historical_erratum`) without mutating diplomatic figures.
- **`verification_queue.csv`** — Uncapped machine- and spreadsheet-ready queue preserving all 13 core diagnostic columns plus `priority_tier`, `printed_page`, `group_path`, `col_header`, `delta`, `participating_scan_pages`, `paddle_disagreements`, `what_to_verify`, and blank `reviewer_decision` / `reviewer_corrected_value` / `reviewer_notes` sign-off columns.
- **`volume_tables.xlsx`** — Multi-sheet styled Excel workbook containing `Overview_QA`, **`Reviewer_Checklist`** (pre-filtered & color-coded for Google Sheets / Excel sign-off), `Errata_Ledger`, `Geography_Crosswalk`, and up to 500 per-table tabs with color-coded cell QA fills.
- **`errata_ledger.csv`**, **`verification_report.html`**, & **`crops/*.jpg`** — Corroborated historical printing errors and visual HTML audit dashboard with page-local zoomed crops.

### 2. Layer A — Diplomatic / Archival Reading Editions (100% Verbatim)
- **`csv_diplomatic/*.csv`** — 1:1 tabular CSVs preserving original orthography (*Kurrachee*, *Broach*, *Nipáli*), Victorian mid-dots (`4·88`), ditto marks (`,,`, `do.`), nil leaders (`..`, `—`), `Rs. a. p.` triples, and corroborated print errors verbatim.
- **`volume_reader.html`** — Self-contained HTML reading edition combining front-matter, narrative prose, scrollable multi-level tables, footnotes, 1-click scan links, and an interactive **`Human Review Checklist`** triage card.
- **`volume_full.md`** & **`volume_narrative.md`** — Complete single-file UTF-8 Markdown edition (prose + inline tables) and slim narrative/table-index companion.

### 3. Layer B — Validated Tidy Quantitative Data Stores
- **`volume_tidy.parquet`**, **`parquet/*.parquet`**, & **`csv_tidy/*.tidy.csv`** — Long-format cell tables with hierarchical `group_path`, state-machine ditto expansion (`row_label_tidy`), parsed numeric values, explicit 4-way missingness booleans (`is_nil`, `is_illegible`, `is_unavailable`, `is_not_applicable`, plus `is_straddled`), 6-way `verification_status`, and cell-level `scan_page` / `source_page_url` provenance across N-spread chains.
- **`volume.duckdb`** & **`volume.sqlite`** — Zero-setup relational databases containing `census_cells`, `tables_manifest`, `errata_ledger`, `geography_entities`, `pages` (with SQLite FTS5 `pages_fts`), `paddle_ocr`, `paddle_tables`, `paddle_witness_comparison`, and `paddle_healed_cells`.
- **`volume_tidy.dta`** — Stata 15 dataset with variable/value labels and extended missing codes (`.a` nil/leader, `.b` `[illegible]`, `.c` straddled/spanned, `.d` unavailable `N.A.`, `.e` not applicable).

### 4. Layer C — Geography Crosswalk, Indicator Definitions, Standards & Segregated `paddle_ocr/`
- **`geography_entities.csv`** & **`indicator_definitions.jsonl`** — Deduplicated administrative hierarchy hooks (`entity_id`, province/state, division, district/collectorate, taluka/tehsil/town, `wikidata_qid`, `lgd_code`) and extracted flyleaf prefaces, methodological notes, and table footnotes.
- **5-Layer Archival Provenance & Metadata Standards:** `volume_metadata.json` (Dublin Core + custodial rights), `pages.jsonl` (SHA-256 image/prompt/schema/model audit trail), Frictionless `datapackage.json`, MLCommons `croissant.json`, DDI-Codebook 2.5 `ddi_codebook.xml`, `CITATION.cff`, `citation.bib`, `QA_REPORT.json`, `README.md`, and `MANIFEST.sha256`.
- **`paddle_ocr/` (Segregated Independent Secondary Corpus):** Standalone `pages.jsonl`, `full_document.md`, `tables_html/*.html`, `tables_csv/*.csv`, `paddle_tables.parquet`, cell-by-cell `witness_comparison.parquet`/`.csv`, and `healed_cells_ledger.csv`.

---

## Repository Organization

```text
OpenIndica-Census/
├── INTENT.md                         # Mission, Data for India (DFI) brief & archival invariants
├── AGENTS.md                         # Working rules, model knobs, cost gates & zero-sprawl policy
├── README.md                         # Public overview, architecture, benchmarks & quickstart
├── pyproject.toml / uv.lock          # Python >=3.11 package & deterministic dependency lockfile
├── .env.example                      # API key template (META, PADDLEOCR, GEMINI, DASHSCOPE)
├── src/openindica_census/            # Core pipeline package
│   ├── cli.py                        # `oicensus` Typer CLI (run-volume, extract-volume, assemble-volume, reconcile, export)
│   ├── pipeline.py                   # Stage-1 orchestration, blind crop adjudicator, JBIG2/cost circuit-breakers & Stage-2 driver
│   ├── ia_client.py                  # Internet Archive JP2/JPEG fetcher, 0-based scandata & zero-drift broadsheet pre-rotation
│   ├── pdf_client.py                 # Local PDF renderer (`pdftoppm`), NADA metadata parser & `/JBIG2Decode` stream detector
│   ├── llm_clients.py                # Thread-safe VLM clients (Muse Ember 1.1, Gemini Hydrogen/Helium/Flash, Qwen4-Max/3.8-Flash)
│   ├── paddle_client.py              # Hosted PaddleOCR-VL-1.8 client & right-stub-aware HTML table schema parser
│   ├── paddle_corpus.py              # Segregated `release/paddle_ocr/` exporter, row aligner & $0 2D orthogonal witness healer
│   ├── prompts.py                    # Prompt/schema SHA-256 loader & deterministic structural coercion
│   ├── tiling.py                     # Superheader-snapped 2D column-row tiler & Paddle Y-anchored row-band cropper
│   ├── stitch.py                     # Facing-spread pairer, N-spread horizontal chainer, vertical stitcher & cell provenance resolver
│   ├── reconcile.py                  # Historical number/currency/A.G.A. parser, ditto state machine & multi-era algebraic solver
│   ├── narrative.py                  # Full/narrative Markdown & interactive HTML reader (+ Human Review Checklist)
│   ├── provenance.py                 # 5-layer provenance, Frictionless, Croissant 1.0, DDI 2.5, CFF/BibTeX & SHA-256 manifest
│   └── export.py                     # Multi-format exporter (CSV, Parquet, DuckDB, SQLite FTS5, Stata, Excel, HUMAN_REVIEW_GUIDE.md)
├── prompts/                          # Versioned, SHA-256-tracked VLM system, extraction, guided-recto, tile & crop prompts
├── schemas/                          # Strict JSON Schema (`census_table_v1.json`) for page classification & tabular extraction
├── catalogs/                         # Chronological Internet Archive Census discovery catalogs (`1871-72` through `1951`)
├── docs/                             # Canonical engineering documentation
│   ├── MODEL_ROUTING.md              # 140+ controlled golden benchmark runs & mandatory non-thinking provider knobs
│   ├── LAYOUT_TAXONOMY.md            # Empirical multi-era layout & typographic defect taxonomy
│   ├── LEARNING_LOG.md               # Chronological root-cause fixes & live multi-decade validation log
│   └── SESSION_HANDOFF.md            # Current verified repository state & ranked full-volume run roadmap
├── eval/                             # Unified knob-controlled golden benchmark (`benchmark.py`, `golden_set.json`)
├── scripts/                          # Internet Archive chronological discovery & canary scan utilities
├── tests/                            # 68 deterministic unit & end-to-end regression tests across 6 modular suites
└── data/                             # Gitignored runtime workspace (raw scans, Stage-1 caches, and multi-format releases)
```

---

## Anti-Goodharting & Archival Fidelity Principles

1. **Never Silently Alter Historical Print Errors:** When a 19th- or 20th-century compositor printed `61` where the constituent rows sum to `66`, the Diplomatic layer preserves `61` verbatim, while `errata_ledger.csv` / `HUMAN_REVIEW_GUIDE.md` document both values with zoomed scan proof.
2. **Never Reward-Hack `math_pass_rate`:** Tolerances are never widened to hide discrepancies, checks are never silenced, and VLM crop verification prompts (`prompts/census_crop_verify_v1.txt`) are **100% blind** — expected or computed totals are never leaked into VLM prompts.
3. **Strict Semantic Missingness:** Physical scan damage (`[illegible]`, Stata `.b`), nil/zero leaders (`..` / `Nil`, `.a`), straddled/unsexed cells (`.c`), unavailable data (`N.A.`, `.d`), not-applicable cells (`N.App.`, `.e`), and structural blanks (`""`) are tracked distinctly across Parquet, DuckDB, SQLite, and Stata.
4. **6-Way Cell `verification_status`:** Every cell is explicitly classified as `verified_exact`, `extraction_error_healed` (with `pre_heal_cells` & `crop_provenance_ref`), `confirmed_source_print_error`, `flagged_discrepancy`, `illegible`, or `unchecked`.
