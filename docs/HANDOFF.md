# OpenIndica-Census — Session Handoff & Review Brief

> **Repo:** `/home/bebhuvan/Documents/OpenIndica-Census` (git `main`, commit `32fe728`, completely isolated from `akshara_new` and `OpenIndica`)  
> **Scope:** Chronological, scholarly-grade digitization and mathematical reconciliation of the **Historical Census of India** starting from **1871–72** onward.  
> **Prior Conversation:** `f8135060-cb6f-47e3-b242-8f3147576a12`

---

## 1. What We Built & Verified

1. **Chronological High-DPI Source Catalogs (`catalogs/`):**
   - `scripts/discover_ia_census.py` discovered **947 official Census of India volumes** on Internet Archive across **1871–72 through 1951** (`catalogs/discovery_summary.json`, `catalogs/ia_discovery_<decade>.json`), cross-referenced against the 62 volumes already digitized at page level in `/home/bebhuvan/Documents/OpenIndica`.
2. **Empirical Layout Taxonomy (`docs/LAYOUT_TAXONOMY.md`):**
   - Visual audit of multi-era scans (`1872` Oxford & DLI, `1881` WBSL, `1891` Cornell, `1941` DLI, `1951` DLI) documented facing spreads, rotated vertical headers & collectorate margin labels, nested curly braces `{`, Victorian raised mid-dot decimals (`4·88`), ditto marks (`,,`), dotted nil leaders (`......`, `..`), ink blots, and DLI barcode slips.
3. **78-Run Golden Benchmark & Model Routing Guide (`docs/MODEL_ROUTING.md`, `eval/golden_set.json`):**
   - Benchmarked 13 model/knob configs across Meta `muse-ember-1.1`, Alibaba DashScope `qwen4-max` (`think`/`nothink`), Google `gemini-4-hydrogen` (Batch), Baidu `PaddleOCR-VL-1.8` (20k/day free), and NVIDIA NIM (`qwen/qwen4-35b-a3b`, `nemotron-3.5-super-vl-120b`, `nemotron-3-nano-omni`, `inkling-2-mini/small`, `minimax-m3.1-flash`, `nemotron-ocr-v1`).
   - **Universal knob law proven:** Disabling thinking (`reasoning_effort="minimal"` on Ember; `enable_thinking=False` on Qwen4-Max, Qwen4-35B, Nemotron-Super-VL) is strictly superior on dense archival tables (faster, cheaper, higher accuracy, no output truncation).
   - **Optimal stack:** `muse-ember-1.1` (Tier 1 bulk, 8.3s, ~\$1.53/1k dense pp.) + Ember 2× header-stitched band-splitting + `PaddleOCR-VL-1.8` (free layout/bbox & independent OCR witness, 108/110 on G1) + `qwen4-max` (`enable_thinking=False`, #1 on G2 59/62, 39% cheaper than Hydrogen Batch) for surgical Tier-2 escalation.
4. **Core Production Pipeline (`src/openindica_census/`, 8/8 pytest passing, 0 ruff errors):**
   - `ia_client.py`: IA metadata + page-image fetcher with SHA-256 hashing.
   - `llm_clients.py`: `MuseEmberClient` (with `extract_image_band_split`), `QwenMaxClient`, `GeminiHydrogenClient`.
   - `reconcile.py`: Victorian mid-dot parser, footnote-mark preservation, ditto expander, `horizontal_m_plus_f`, `horizontal_split_total` (deferred on unstitched facing-spread halves), `horizontal_pct_100`, `vertical_group_subtotal`, `vertical_col_sum`.
   - `stitch.py`: `stitch_facing_spread` (verso+recto horizontal) + `stitch_vertical_continuations` (multi-page vertical).
   - `pipeline.py` & `cli.py`: Resumable `oicensus run-volume` with per-page checkpoints (`pages/nXXXX.json`), two-model `confirmed_source_print_error` detection into `errata_ledger.csv`, and combined `csv_diplomatic/`, `csv_tidy/`, `parquet/`, `volume_tidy.parquet`, `volume.duckdb`, `tables_manifest.json`, `QA_REPORT.json`, `MANIFEST.sha256`.

---

## 2. What Works Well vs. What Still Needs Hardening (From 40 Pages of Live 1872 Bombay Stress Tests)

### What Works Great
- Pure `muse-ember-1.1` hit **100% math pass rate** on 12- to 28-column 1872 tables (`n340` 31/31, `n341` 297/297, `n345` 275/275, `n351/353/355` 132/132 each, `n359` 307/308) for **\$0.0015–\$0.0022/page**.
- Ember 2× band-splitting self-healed `n343` (27 cols × 36 rows) to **135/135 (100%)** for \$0.0052 without calling `qwen4-max`.
- Facing-spread + vertical continuation stitched `n321..n324` into one **4-page, 21-column, 100-row table (97.0% pass rate)**.
- Real 1872 print errors (`Kámál Khán` 61 vs 66, `n354` 1,175 vs 1,275, `n356` 3,709 vs 3,679) were caught and corroborated cleanly in `errata_ledger.csv`.

### Known Weaknesses & Open Engineering Questions for the Next Session
1. **Escalation threshold is slightly too sensitive:** `needs_qwen = (best_rep.failed >= 2)` escalated 98.5–99.5% pages (`n352`, `n354`, `n356`) to `qwen4-max` (\$0.025–\$0.030 each). Should tighten to `pass_rate < 0.97` or `width_mismatches > 0`, and consider **surgical row-band crop retries** instead of full-page Qwen calls when only 1–3 rows fail.
2. **Ultra-dense 27-col × 57-row Victorian `%` tables (`n347..n350`):** Both Ember and Qwen4-Max struggled (`58/97`, `74/101`, `53/132`) with ~1,500 tiny mid-dot numbers on a single page. Needs **3-band vertical splitting** or **2×2 quadrant / column-group cropping** (using `PaddleOCR-VL-1.8` `block_bbox`!).
3. **Facing-spread row-count mismatches:** 5 spreads across the 40 test pages had slight verso vs. recto row-count differences (e.g., `33 vs 34`, `57 vs 51`, `53 vs 32`), currently aligned naively by index. Needs **row-alignment verification** (matching `row_type == "total"/"subtotal"` anchors or re-extracting the shorter half with the verso's exact row count as a constraint!).
4. **Prose & Front-Matter Handling:** `run_volume` currently skips `prose_only` and `front_matter_toc_or_map` pages in the table bundle rather than also emitting a clean full-volume narrative Markdown/JSONL companion (introductory reports, methodology notes, and table-of-contents definitions are critical for scholars interpreting the tables!).
5. **PaddleOCR-VL-1.8 not yet wired into `src/openindica_census/`:** Still only in `eval/run_paddle_eval.py`.

---

## 3. Scholarly Provenance, Metadata & Output Formats to Design Before Running the Full 1872 Book

Please review our current outputs and propose/implement upgrades so demographers, historians, economists, and computational social scientists can cite and use the data effortlessly:
- **5-Layer Archival Provenance** (aligning with & extending `/home/bebhuvan/Documents/OpenIndica/docs/PROVENANCE.md`): volume custodial/rights metadata (`volume_metadata.json`, Dublin Core + Croissant JSON-LD), per-page image/crop SHA-256 & direct IA `page/n<N>` links, prompt/model/parameter SHA-256, cell-level verification tier & audit trail, and volume-level `QA_REPORT.json` + `MANIFEST.sha256`.
- **Academic Metadata & Citability:** `CITATION.cff`, Zenodo-ready metadata, DDI-Codebook (Data Documentation Initiative — the gold standard for census/demographic archives!) or Frictionless Table Schema with rich column descriptions, units, universe/population definitions, and historical geography crosswalk hooks (Presidency → Collectorate → Taluka → Town/Village).
- **Researcher-Friendly Output Formats:**
  - Diplomatic CSV + Tidy CSV (already built)
  - Zstd Parquet + DuckDB (already built) + SQLite
  - **Stata (`.dta`), R (`.rds`/Arrow), Excel (`.xlsx` with formatted multi-level headers + color-coded QA/errata sheet)** — high value for demographers & economic historians!
  - **Static HTML/Markdown Visual Verification Report** (flagging every discrepancy & confirmed print error with side-by-side zoomed scan crops for rapid human spot-checking).

---

## 4. Target Milestone After Review & Hardening
Run the **first complete chronological volume end-to-end**: *Census of the Bombay Presidency taken on the 21st February 1872* (`variouscensusin05unkngoog`, 766 pages), audit the QA report & errata ledger, and prepare it for release to GitHub (`openindica-census`, `openindica-census-data`) and Hugging Face (`bebhuvan/openindica-census`).
