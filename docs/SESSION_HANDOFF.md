# Session Handoff — OpenIndica-Census

**Repository:** `/home/bebhuvan/Documents/OpenIndica-Census`  
**Mission & Collaboration Brief:** Read **[`INTENT.md`](../INTENT.md)** and **[`AGENTS.md`](../AGENTS.md)** first (permanent vision, anti-Goodharting engineering laws, and **Data for India (DFI)** collaboration brief).

---

## 1. Current Verified State (2026-12-23 — Post Phase A Audit & Phase B 1951/1961/1981 Live Samples)
- **Code & Test Hygiene (Zero Sprawl):**
  - `uv run ruff check src tests eval scripts` clean (`0` errors); `uv run pytest` passes **`31/31` tests** (5 Phase A/B multi-era regression tests added in `tests/test_pipeline_hardening.py`).
  - Canonical 7-doc structure (`README.md`, `INTENT.md`, `AGENTS.md`, `docs/MODEL_ROUTING.md`, `docs/LAYOUT_TAXONOMY.md`, `docs/LEARNING_LOG.md`, `docs/SESSION_HANDOFF.md`) and single unified benchmark CLI (`eval/benchmark.py`).
- **Re-assembled 766-Page 1872 Bombay Census Part III Data Store (`data/bombay_1872_part3/release/`):**
  - **766/766 pages** processed with `muse-ember-1.1` (`$7.155071` Stage-1 spend, `$9.34/1k pp.`; `backup_escalated_pages = 0`, `errata_ledger.csv = 0` rows; `$0.00` Stage-2 re-assembly).
  - **339 assembled tables** (`14` pass, `269` fail, `56` unchecked — up from `9` pass at `8e77991` baseline after fixing `can_continue_vertically`, codex overleaf/backward-column pairing, and `No. IX` `Gross Municipal Income` exclusion).
  - **Overall math pass rate:** **`86.44%`** (`87,689` passed / `13,757` failed — up from `85.96%` / `14,326` at `8e77991`, `-569` false failures; `48` anti-Goodhart 2D orthogonal `PaddleOCR-VL-1.8` witness heals exported in `paddle_ocr/healed_cells_ledger.csv` and `paddle_healed_cells` in DuckDB/SQLite).
  - **Cross-table checks (`23,005` total):** `cross_table_age_pct` `7,965` pass / `7,607` fail / `67` skipped; `cross_table_literacy_pct` `5,724` pass / `1,610` fail / `32` skipped.
  - **Segregated Secondary Verification Corpus (`release/paddle_ocr/`):** `pages.jsonl` (`766` pp.), `full_document.md`, `925` HTML & CSV table blocks, `paddle_tables.parquet` (`408,806` cells), `healed_cells_ledger.csv` (`48` rows), and `witness_comparison.parquet`/`.csv` (`640,499` cells: `191,078` agreeing, `19,312` disagreements, `430,109` unmatched, **`90.82%`** comparable agreement at `row_match_score >= 0.55`).
  - **Integrity:** `MANIFEST.sha256` verified **`11,734 / 11,734` files OK**.
- **Phase B Modern / Post-Independence All-India Live Sample Releases (`61` pages across `1951`, `1961`, `1981`, `$2.6810` total spend):**
  - **1951 All-India (`data/phase_b_1951_app_241_264/release/`, `24` pp., NADA `28409`, 300-PPI JBIG2, `$0.278118` = `$11.59/1k`):** `1` unified `309×16` table (`4,896` cells, 12 facing spreads stitched vertically), **`359 / 391` (`91.82%`)** math pass, `0` `[illegible]`, **`96.97%`** Paddle agreement (`2,563` agree / `80` dis), `116/116` `MANIFEST.sha256` OK.
  - **1961 All-India Union PCA (`data/phase_b_1961_union_pca_085_103/release/`, `19` pp., NADA `32530`, `4872×6245` broadsheet, `$2.367482` — `~$0.055` Stage-1 Ember + `$2.31` pre-fix `SC+ST+Literates` errata crops now eliminated):** `9/9` paired spreads (`4/9` `100%` pass, `8,841` cells, `n0098–99` `75 vs 57` `(a)`-area rows aligned 1-to-1 via spine-populated gutter invariant), **`4,450 / 4,523` (`98.39%`)** math pass, `0` `[illegible]`, **`98.17%`** Paddle agreement (`3,055` agree / `57` dis), `121/121` `MANIFEST.sha256` OK.
  - **1981 All-India PCA (`data/phase_b_1981_india_pca_081_098/release/`, `18` pp., IA `sochara.censusofindia1981.0000ppad`, `3145×4456` 360-PPI 24-bit RGB, `$0.035357` = `$1.96/1k`):** `9/9` paired spreads (`6/9` `100%` pass, `2,271` cells covering `INDIA` + all 21 States + UTs), **`1,354 / 1,358` (`99.71%`)** math pass, `1` `[illegible]`, **`99.81%`** Paddle agreement (`533` agree / `1` dis), `140/140` `MANIFEST.sha256` OK.
  - **Additional High-Res Master Ready Locally:** `data/pdfs/1971_india_union_pca_50751.pdf` (*1971 All-India Vol. I, Part II-A(ii): Union Primary Census Abstract*, NADA `32529`, `388` pp., **`3280 × 4320` @ 400 PPI**).
- **Known Honest Limitations:**
  - Pixel-baked 90° rotated broadsheets (`1872` `n0751`, `n0752`) remain unrotated because `useDocOrientationClassify=False` preserves `_w2000 -> _w3000` bbox alignment.
  - `""` is still treated as `0.0` in `reconcile.py` for single-row structural blanks (all-blank child columns under non-zero summary headers are now skipped); Parquet/DuckDB/SQLite lack explicit `is_unavailable`/`is_not_applicable` booleans (only `.dta` separates `.d`/`.e`); recto-only crop highlights still pass stitched `col_index`/`n_cols` to `_ensure_crop_thumbnail`.
  - On 1961 pages with 4-line `(a)` area layouts (like `n0098`), Ember occasionally places `(b)` area/house figures one row below the `T` population line while keeping population aligned across spreads (`36` honestly queued `vertical_tru_total` discrepancies on `t007_n0098`).

## 2. Next Scaling Steps
1. Run a controlled 18-page sample on the downloaded **400-PPI 1971 All-India Union PCA** (`data/pdfs/1971_india_union_pca_50751.pdf`, `--source-url "https://censusindia.gov.in/nada/index.php/catalog/32529"`, e.g. `--start 53 --end 70 --backup flash`) and/or **300-PPI RGB 1981 Kerala District Census Handbook** (`censusindia04indi` on IA) before scaling to full decennial Union PCA volumes (`~$2–$12` per full All-India volume).
