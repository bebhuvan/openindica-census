# Session Handoff — OpenIndica-Census

**Repository:** `/home/bebhuvan/Documents/OpenIndica-Census`  
**Mission & Collaboration Brief:** Read **[`INTENT.md`](../INTENT.md)** and **[`AGENTS.md`](../AGENTS.md)** first (permanent vision, anti-Goodharting engineering laws, and **Data for India (DFI)** collaboration brief).

---

## 1. Current Verified State (2026-12-23 — Post Phase A Audit, Phase B Samples, Layer 1+3 & Verifier Audit)
- **Code & Test Hygiene (Zero Sprawl):**
  - `uv run ruff check src tests eval scripts` clean (`0` errors); `uv run pytest` passes **`34/34` tests** (8 Phase A/B + Layer 1/3 + Verifier-Audit multi-era regression tests in `tests/test_pipeline_hardening.py`).
  - Canonical 7-doc structure (`README.md`, `INTENT.md`, `AGENTS.md`, `docs/MODEL_ROUTING.md`, `docs/LAYOUT_TAXONOMY.md`, `docs/LEARNING_LOG.md`, `docs/SESSION_HANDOFF.md`) and single unified benchmark CLI (`eval/benchmark.py`).
- **Re-assembled 766-Page 1872 Bombay Census Part III Data Store (`data/bombay_1872_part3/release/`):**
  - **766/766 pages** processed with `muse-ember-1.1` (`$7.155071` Stage-1 spend, `$9.34/1k pp.`; `backup_escalated_pages = 0`, `errata_ledger.csv = 0` rows; `$0.00` Stage-2 re-assembly).
  - **339 assembled tables** (`14` pass, `269` fail, `56` unchecked — up from `9` pass at `8e77991` baseline).
  - **Overall math pass rate:** **`86.48%`** (`87,689` passed / `13,713` failed — up from `85.96%` / `14,326` at `8e77991`, `-613` false failures eliminated at `$0`; `48` anti-Goodhart 2D orthogonal `PaddleOCR-VL-1.8` witness heals exported in `paddle_ocr/healed_cells_ledger.csv` and `paddle_healed_cells` in DuckDB/SQLite).
  - **Cross-table checks (`22,996` total):** `cross_table_age_pct` `7,965` pass / `7,607` fail / `67` skipped; `cross_table_literacy_pct` `5,715` pass / `1,610` fail / `32` skipped.
  - **Segregated Secondary Verification Corpus (`release/paddle_ocr/`):** `pages.jsonl` (`766` pp.), `full_document.md`, `925` HTML & CSV table blocks, `paddle_tables.parquet` (`408,806` cells), `healed_cells_ledger.csv` (`48` rows), and `witness_comparison.parquet`/`.csv` (`640,499` cells: `191,079` agreeing, `19,311` disagreements, `430,109` unmatched, **`90.82%`** comparable agreement at `row_match_score >= 0.55`).
  - **Integrity:** `MANIFEST.sha256` verified **`12,866 / 12,866` files OK**.
- **Modern / Post-Independence All-India Live Sample Releases (`61` pages across `1951`, `1961`, `1981`, `$2.9825` cumulative spend = `$2.6810` Phase B + `$0.3015` Layer-3 blind crop adjudication):**
  - **1951 All-India (`data/phase_b_1951_app_241_264/release/`, `24` pp., NADA `28409`, 300-PPI 1-bit JBIG2, `$0.453660` = `$18.90/1k`):** `1` unified `309×16` table (`4,896` cells, 12 facing spreads stitched vertically, all `34/34` State/Zone blocks checked), **`229 / 235` (`97.45%`)** math pass (up from `91.82%`; `30` cells healed with `30/30` `pre_heal_cells` including `Travancore-Cochin` `9,280,425`, `0` false JBIG2 print errors, `6` queued items in `verification_queue.csv` including `Sikkim` printed `302` vs `392`), `0` `[illegible]`, **`97.49%`** Paddle agreement (`2,568` agree / `66` dis), `102/102` `MANIFEST.sha256` OK.
  - **1961 All-India Union PCA (`data/phase_b_1961_union_pca_085_103/release/`, `19` pp., NADA `32530`, `4872×6245` broadsheet, `$2.488221` — `~$0.055` Stage-1 + `$0.1207` Layer-3 crops + `$2.31` historical pre-fix `SC+ST+Literates` crops now eliminated):** `9/9` paired spreads (`5/9` `100%` pass, `8,841` cells, `n0098–99` 4-row `(a)/(b)` area blocks realigned to `0` failures and all 12 `(a)` Surveyor General figures on `n0092` preserved verbatim), **`4,973 / 4,992` (`99.62%`)** math pass (up from `98.39%` / `73` fails → `19` queued discrepancies, `2` cells healed with `2/2` `pre_heal_cells`), `0` `[illegible]`, **`98.67%`** Paddle agreement (`3,050` agree / `41` dis), `111/111` `MANIFEST.sha256` OK.
  - **1981 All-India PCA (`data/phase_b_1981_india_pca_081_098/release/`, `18` pp., IA `sochara.censusofindia1981.0000ppad`, `3145×4456` 360-PPI 24-bit RGB, `$0.040580` = `$2.25/1k`):** `9/9` paired spreads (`8/9` `100%` pass, `2,271` cells covering `INDIA` + all 21 States + UTs), **`1,420 / 1,421` (`99.93%`)** math pass (sole discrepancy is `INDIA * ‡ ††` `-90,839.0 km²` Pakistan/China-occupied J&K footnote exclusion), `1` `[illegible]` (`crops/n0086_gutter_full_r18.jpg` centered on `5 Himachal Pradesh` `211,071`), **`99.81%`** Paddle agreement (`533` agree / `1` dis), `137/137` `MANIFEST.sha256` OK.
  - **Additional High-Res Master Ready Locally:** `data/pdfs/1971_india_union_pca_50751.pdf` (*1971 All-India Vol. I, Part II-A(ii): Union Primary Census Abstract*, NADA `32529`, `388` pp., **`3280 × 4320` @ 400 PPI**).
- **Known Honest Limitations:**
  - Pixel-baked 90° rotated broadsheets (`1872` `n0751`, `n0752`) remain unrotated because `useDocOrientationClassify=False` preserves `_w2000 -> _w3000` bbox alignment.
  - `""` is still treated as `0.0` in `reconcile.py` for single-row structural blanks (parent-only summary columns with blank/nil children are skipped); Parquet/DuckDB/SQLite lack explicit `is_unavailable`/`is_not_applicable` booleans (only `.dta` separates `.d`/`.e`).
  - On 1961 pages where full-page extraction compressed 4 stacked `(a)/(b)` area lines into 3 `T/R/U` rows (`n0092`), `(a)` Surveyor General figures are preserved verbatim on row `T` while those `12` `Area in Sq. miles` checks remain honestly queued in `verification_queue.csv` alongside `1 Patna`'s vertical printer transposition (`1,127 <-> 1,921`).

## 2. Next Scaling Steps
1. Run a controlled 18-page sample on the downloaded **400-PPI 1971 All-India Union PCA** (`data/pdfs/1971_india_union_pca_50751.pdf`, `--source-url "https://censusindia.gov.in/nada/index.php/catalog/32529"`, e.g. `--start 53 --end 70 --backup flash`) and/or **300-PPI RGB 1981 Kerala District Census Handbook** (`censusindia04indi` on IA) before scaling to full decennial Union PCA volumes (`~$2–$12` per full All-India volume).
