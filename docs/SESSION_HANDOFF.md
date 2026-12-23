# Session Handoff — OpenIndica-Census

**Repository:** `/home/bebhuvan/Documents/OpenIndica-Census`  
**Mission & Collaboration Brief:** Read **[`INTENT.md`](../INTENT.md)** and **[`AGENTS.md`](../AGENTS.md)** first (permanent vision, anti-Goodharting engineering laws, and **Data for India (DFI)** collaboration brief).

---

## 1. Current Verified State (2026-12-23 — Post Phase A `$0` Audit)
- **Code & Test Hygiene (Zero Sprawl):**
  - `uv run ruff check src tests eval scripts` clean (`0` errors); `uv run pytest` passes **`29/29` tests** (3 Phase A regression tests added in `tests/test_pipeline_hardening.py`).
  - Canonical 7-doc structure (`README.md`, `INTENT.md`, `AGENTS.md`, `docs/MODEL_ROUTING.md`, `docs/LAYOUT_TAXONOMY.md`, `docs/LEARNING_LOG.md`, `docs/SESSION_HANDOFF.md`) and single unified benchmark CLI (`eval/benchmark.py`).
- **Re-assembled 766-Page 1872 Bombay Census Part III Data Store (`data/bombay_1872_part3/release/`):**
  - **766/766 pages** processed with `muse-ember-1.1` only (`$7.155071` Stage-1 spend, `$9.34/1k pp.`; `backup_escalated_pages = 0`, `errata_ledger.csv = 0` rows; `$0.00` Stage-2 re-assembly).
  - **334 assembled tables** (`12` pass, `267` fail, `55` unchecked — fixed `can_continue_vertically` bare `return has_contd` that had falsely merged incompatible `18-col`/`21-col` `No. IX` / `KATTYAWAR` pages like `n0750`).
  - **Overall math pass rate:** **`86.22%`** (`87,743` passed / `14,028` failed — up from `85.96%` / `14,326` pre-Phase-A; `48` anti-Goodhart 2D orthogonal `PaddleOCR-VL-1.8` witness heals exported in `paddle_ocr/healed_cells_ledger.csv` and `paddle_healed_cells` in DuckDB/SQLite).
  - **Cross-table checks (`22,672` total):** `cross_table_age_pct` `7,820` pass / `7,464` fail / `67` skipped (`-1,710` partial-denominator false fails vs `9,174` pre-Phase-A); `cross_table_literacy_pct` `5,665` pass / `1,624` fail / `32` skipped.
  - **Segregated Secondary Verification Corpus (`release/paddle_ocr/`):** `pages.jsonl` (`766` pp.), `full_document.md`, `925` HTML & CSV table blocks, `paddle_tables.parquet` (`408,806` cells), `healed_cells_ledger.csv` (`48` rows), and `witness_comparison.parquet`/`.csv` (`640,647` cells: `191,033` agreeing, `19,267` disagreements, `430,347` unmatched, **`90.84%`** comparable agreement at `row_match_score >= 0.55` with blank-vs-nil excluded).
  - **Actionable Human Verification & Integrity:** Uncapped `verification_queue.csv` (`16,256` items, `0` missing crops, page-local crop coordinates verified visually on `crops/n0013_fail_r43.jpg` and `crops/n0576_fail_r117.jpg`), `indicator_definitions.jsonl`, and `MANIFEST.sha256` verified **`10,919 / 10,919` files OK**.
  - **Known Honest Limitations:** Pixel-baked 90° rotated broadsheets (`n0751`, `n0752`) remain unrotated because `useDocOrientationClassify=False` preserves `_w2000 -> _w3000` bbox alignment; `""` is still treated as `0.0` in `reconcile.py` for genuine 1872 blanks; Parquet/DuckDB/SQLite lack explicit `is_unavailable`/`is_not_applicable` booleans (only `.dta` separates `.d`/`.e`); recto-only crop highlights still pass stitched `col_index`/`n_cols` to `_ensure_crop_thumbnail`.
- **Multi-Era & DFI Post-Independence Readiness (`1951–1981+` PCAs & DCHBs):**
  - JBIG2-aware local PDF ingestion (`src/openindica_census/pdf_client.py`, `--pdf` on `extract-volume` & `run-volume`, verified on Census of India Digital Library `~/Downloads/52737_1951_APP.pdf`, `424` pp., `14.6 MB`, `rot=0`, `100%` 1-bit JBIG2 — `pdftoppm` emits JBIG2 unknown-segment stderr warnings, inspect rendered digits closely!). No 1961/1971/1981 PCA/DCHB PDFs exist locally.
  - `(Persons, Males, Females)` (`P = M + F`) + stacked `Total = Rural + Urban` (`T/R/U`, incl. mixed `row_type`) + headerless multi-page vertical continuation propagation + non-additive `Location Code`/`Sl. No.`/`Serial`/`Code` guards + 4-way missingness (`.a`–`.e`, documented in `ddi_codebook.xml` & `release/README.md`).
- **Model Routing (`--backup flash|qwen-flash|helium|hydrogen|qwen|none`, `$0.9813` 12-config knob audit):**
  - Tier-0 parallel secondary corpus & 2D witness: `PaddleOCR-VL-1.8` (`$0`).
  - Tier-1 bulk workhorse: `muse-ember-1.1` (`minimal`, `1x` + `2x` band-split / 2D tiling, `$0.0092–$0.0129` / 6 golden pp.). Note `G2 band2x` caveat in `docs/MODEL_ROUTING.md` (cached 74-row JSONs pre-date the `stitch.py` fix).
  - Tier-2 surgical escalation & Stage-B errata witness: `gemini-3.8-flash` (`--backup flash`, `0` thoughts, `109/110` G1, `88/88` G4, half Hydrogen's cost), `qwen3.8-flash` (`--backup qwen-flash`, `vl_high_resolution_images=True`, `$0.0128–$0.0225` / 6 pp.), `gemini-helium` (`--backup helium`), `gemini-4-hydrogen` (`--backup hydrogen`), or `qwen4-max` (`--backup qwen`, `59/62` G2).
  - Fairly retired for dense tables after verifying `thinking={"type":"disabled"}` (`0` thoughts, `0` truncations): `deepseek-flash` (`G2: 29–50%`, `G4: 85–94%`).

## 2. Mandate for Next Step: Phase B — Modern / Post-Independence Census Samples
1. **Phase A (`$0`) complete** — uncommitted edits across 11 files ready for review/commit decision.
2. **Phase B (Awaiting Bhuvan's slice + USD budget approval):**
   - Only modern Census PDF currently on disk: `~/Downloads/52737_1951_APP.pdf` (*Census of India 1951, Vol. I, Part I-B: Appendices to the Census Report*, 424 pp.). No 1961/1971/1981 PCA/DCHB PDFs on disk.
   - Proposed 15–30 page runs (`muse-ember-1.1` + `PaddleOCR-VL-1.8` + `--backup flash`, estimated `~$0.30–$1.20`) awaiting confirmation before launch, followed by visual audit of data store & `release/paddle_ocr/` against source PDF pages.
