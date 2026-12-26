# Session Handoff — OpenIndica-Census

**Repository:** `openindica-census`  
**Mission & Collaboration Brief:** Read **[`INTENT.md`](../INTENT.md)** and **[`AGENTS.md`](../AGENTS.md)** first (permanent vision, anti-Goodharting engineering laws, and **Data for India (DFI)** collaboration brief).

---

## 1. Current Verified State (2026-12-26 — Full 269-Page 1961 All-India Union PCA Release & Audit)

- **Code, Lint & Test Hygiene (Zero Sprawl):**
  - `uv run ruff check src tests eval scripts` -> **`All checks passed!` (`0` errors)**.
  - `uv run pytest -v` -> **`74 / 74` passed** across 6 modular test suites (`tests/test_reconcile_and_export.py`, `tests/test_pipeline_hardening.py`, `tests/test_wave2_reconcile_stitch.py`, `tests/test_wave2_scale_pipeline.py`, `tests/test_wave2_export_provenance.py`, `tests/test_human_review_guide.py`).
  - Strictly the **7** canonical `.md` files (`README.md`, `INTENT.md`, `AGENTS.md`, `docs/MODEL_ROUTING.md`, `docs/LAYOUT_TAXONOMY.md`, `docs/LEARNING_LOG.md`, `docs/SESSION_HANDOFF.md`).
- **Flagship Full-Volume Delivery (`data/census_1961_india_union_pca_full`, 269 pp., NADA `#32530`):**
  - Extracted and audited all **269 scan pages (`n0001..n0269`)** of *Census of India 1961, Volume I - India, Part II-A (ii): Union Primary Census Abstract* (1963; `300`-PPI `1-bit JBIG2` ORGI scan, `jbig2_detected=True` across all `269` pages) into **38 tables (`106,569` tidy cells, `2,161` geography entities)**, including all four unified **49-column** 3-spread tables:
    1. `t035_n0086` (`pp. 86–225`, `1,402 × 49`, `67,081` cells): Main Union PCA (`44,223 / 44,477` = **`99.43%`**)
    2. `t036_n0228` (`pp. 228–251`, `308 × 49`, `14,210` cells): Appendix — Town Groups & Towns with Parts (`9,605 / 9,630` = **`99.74%`**)
    3. `t037_n0252` (`pp. 252–265`, `181 × 49`, `8,428` cells): Calcutta Industrial Region PCA (`5,042 / 5,052` = **`99.80%`**)
    4. `t038_n0266` (`pp. 266–269`, `36 × 49`, `1,666` cells): Madras Industrial Region PCA (`998 / 1,002` = **`99.60%`**)
  - Overall algebraic reconciliation: **`99.51%` (`59,868 / 60,161`)**; independent `PaddleOCR-VL-1.8` witness agreement: **`98.90%` (`81,402 / 82,304` comparable cells across `269 / 269` pages)**; `$0` 2D orthogonal Paddle heals: **`7`**; focused 3-tier Human Review Queue: **`300` items** (`7 P1_ILLEGIBLE` across `5` scan pages (`n0080`, `n0109`, `n0111`, `n0155`, `n0178`), `71 P2_WITNESS_SPLIT_MATH_FAIL` across `29` scan pages, `222 P3_PRINTED_ERRATUM_CANDIDATE` across `51` scan pages; `200 / 269` pages have `0` issues); `MANIFEST.sha256`: **`876 / 876` PASS**.
- **Key Architectural Capabilities Verified End-to-End:**
  - **First-Class Post-Extraction Human Reviewer Package (`export.py`, `narrative.py`, `paddle_corpus.py`, `provenance.py`):** Every volume export automatically classifies actionable items into **`P1_ILLEGIBLE`** (physical scan damage / `[illegible]`, scanning 100% of tidy cells including non-additive columns), **`P2_WITNESS_SPLIT_MATH_FAIL`** (failed equations where primary VLM and `PaddleOCR-VL-1.8` split on >= 1 participating horizontal or vertical addend cell — sorted by closeness to `|Δ|` with multi-spread zoom crops), and **`P3_PRINTED_ERRATUM_CANDIDATE`** (failed equations where witnesses agree on digits or single-witness, flagging footnote inclusions vs. `confirmed_historical_erratum`), emitting `release/HUMAN_REVIEW_GUIDE.md` (with `> 400`-item colonial scale guard), backward-compatible 24-column `release/verification_queue.csv`, `Reviewer_Checklist` worksheet in `release/volume_tables.xlsx`, and collapsible `Human Review Checklist` triage card in `release/volume_reader.html`.
  - **N-Spread Horizontal Chaining & Per-Slot Cell Provenance (`stitch.py`, `paddle_corpus.py`, `export.py`, `pipeline.py`):** `stitch_horizontal_spread_chain` joins 2- and 3-spread decennial tables (`1961` 49-col, `1971` 52-col, `1981 PCA` 31-col, `1981 DCHB` 18-col, `1991 Religion` 27–28-col) while tracking `(spread_slot, spread_half, source_col_index)` + `row["spread_sources"]` via `resolve_cell_provenance` / `group_columns_by_page_half` (`100%` of statistical table scan pages covered in `census_cells` and `paddle_witness_comparison`).
  - **Zero-Drift `90°`/`270°` Broadsheet Pre-Rotation & Vertical Continuation Guard (`ia_client.py`, `pdf_client.py`, `stitch.py`, `pipeline.py`):** `detect_broadsheet_rotation_cw` (`tesseract --psm 0` + inner-cropped `--psm 6 tsv`; `36/36` across 5 eras, `0%` false rotation) orients pixel-baked sideways broadsheets at canonical `_w2000` ingest, locks `_w3000` to identical `applied_rotation_deg` via `scans/nXXXX.orient.json` (`useDocOrientationClassify=False` preserved), and prevents horizontal pairing / `guided_recto` truncation on headerless vertical continuations.
  - **Right-Label-Aware Paddle Witness, Pre-Crop `$0` 2D Healing & Cost Gates (`paddle_client.py`, `tiling.py`, `pipeline.py`):** `_choose_label_split` strips right-hand `(T/R/U, Unit Name)` stubs (`1971` recto witness match `87.37%` @ `92.10%` agreement, `10` `$0` 2D heals); `_verify_errata_with_zoomed_crops` runs `$0` 2D Paddle healing first, enforces anti-transplant & anti-`[illegible]` crop guards, trips a `$0` circuit-breaker on `>= 50%` one-sided systematic multi-column failures, and gates `jbig2_detected=True` Stage-B Flash crops to tight `<= 4`-cell items.
  - **Crash-Safe Atomic Checkpointing, Missingness Booleans & Scale Export (`ia_client.py`, `pdf_client.py`, `llm_clients.py`, `reconcile.py`, `export.py`, `provenance.py`):** Same-directory temp+`os.replace` writes, corrupt-JSON/JPEG self-healing resume + missing `.paddle.json` backfill, `0`-based IA `scandata` leaves (`0..N-1`), 60s-safe HTTP 429 backoff + shared thread-safe clients, canonical 0-based `col_index`, structural blank `""` (`value_numeric=None, is_nil=False`, `0` blank `verified_exact`) + `is_unavailable`/`is_not_applicable` across Parquet/DuckDB/SQLite/Stata, sex-brace & outer-collectorate ditto expansion, single-pass tidy/Parquet streaming SQLite build, `500`-sheet Excel cap, and automatic stale-artifact / orphan-crop purge.

---

## 2. Verified 9-Release Corpus Metrics (`sha256sum -c --quiet MANIFEST.sha256`: **9 / 9 PASS**)

Cumulative Wave 1–3 live API spend across the 4 `data/swarm_*` runs: **`$3.3044`**; full 269-page 1961 Union PCA live spend: **`$21.4530`** (`$1.37` Stage-1 VLM + `$20.08` Stage-B blind JBIG2 crop checks; `$0.00` Stage-2 structural refresh).

| Release Directory | Era & Source | Table Scans *(Pages)* | Stitched Tables | Math Checks (`Passed / Total`) | Math Pass `%` | `$0` 2D Heals | Paddle Comparable Agree `%` | Review Queue (`P1 / P2 / P3`) | Geography Entities | `MANIFEST.sha256` Files |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `data/census_1961_india_union_pca_full` | **1961 Full Union PCA (`269`-pp. JBIG2 PDF)** | 228 *(269)* | **38 *(4×49-col)*** | `59,868 / 60,161` | **99.51%** | 7 | **98.90%** | `7 / 71 / 222` | 2,161 | **876** |
| `data/bombay_1872_part3` | 1872 Bombay Part III (`IA`) | 730 *(766)* | 331 | `85,496 / 98,862` | **86.48%** | 53 | **91.21%** | `2,252 / 2,790 / 10,576` | 6,335 | **8,833** |
| `data/phase_b_1951_app_241_264` | 1951 Vol. I Part I-B (`JBIG2 PDF`) | 24 *(24)* | 1 | `232 / 238` | **97.48%** | 0 | **97.04%** | `0 / 2 / 4` | 40 | **103** |
| `data/phase_b_1961_union_pca_085_103` | 1961 Union PCA Slice (`300-PPI PDF`) | 18 *(19)* | 1 *(49-col)* | `5,893 / 5,922` | **99.51%** | 0 | **98.88%** | `0 / 0 / 29` | 90 | **93** |
| `data/swarm_1971_union_pca` | 1971 Union PCA (`400-PPI PDF`) | 16 *(19)* | 2 *(incl. 52-col)* | `3,193 / 3,415` | **93.50%** | 10 | **92.66%** | `0 / 157 / 65` | 72 | **206** |
| `data/swarm_rotated_1971_broadsheet` | 1971 Intro Broadsheet (`90° CW`) | 2 *(2)* | 1 *(9×92)* | `523 / 540` | **96.85%** | 0 | **99.38%** | `0 / 0 / 17` | 30 | **48** |
| `data/phase_b_1981_india_pca_081_098` | 1981 India PCA (`360-PPI RGB IA`) | 18 *(18)* | 1 *(31-col)* | `1,869 / 1,870` | **99.95%** | 0 | **99.94%** | `1 / 0 / 1` | 25 | **78** |
| `data/swarm_diverse_1981_kerala_dchb` | 1981 Kerala DCHB (`300-PPI RGB IA`) | 11 *(12)* | 3 *(incl. 18-col)* | `75 / 76` | **98.68%** | 0 | **81.56%** | `0 / 0 / 1` | 53 | **75** |
| `data/swarm_diverse_1991_india_religion` | 1991 Paper 1 Religion (`JBIG2 PDF`) | 10 *(14)* | 3 *(27- & 28-col)* | `1,017 / 1,023` | **99.41%** | 0 | **100.00%** | `0 / 0 / 6` | 27 | **62** |

---

## 3. Ranked Next Full-Volume Run Recommendation

1. **`#1` — 1981 All-India Primary Census Abstract (`sochara.censusofindia1981.0000ppad` on IA, `788` leaves `0..787`, 360-PPI 24-bit RGB `3145×4456`):**
   - **Why next:** Highest scan fidelity (`99.95%` math pass / `99.94%` Paddle agreement on 3-spread `31`-col tables; 0-based IA `scandata` leaves `0..787` supported natively), estimated full-volume cost **`~$2.20–$4.00`** (`~90–120 min`). Prefer the IA RGB master over the low-res 1-bit JBIG2 NADA `26745` PDF.
2. **`#2` — 1971 All-India Union Primary Census Abstract (`data/pdfs/1971_india_union_pca_50751.pdf`, NADA `32529`, `388` pp., 400-PPI 8-bit grayscale JPEG `3280×4320`):**
   - **Why second:** Local 400-PPI grayscale master covering both pixel-baked `90° CCW` introductory broadsheets (`pp. 32–49`, verified at `96.85%` math pass / `99.38%` Paddle agreement) and 3-spread `52`-col district/UA tables (`93.50%` math pass / `92.66%` Paddle agreement), estimated full-volume cost **`~$4.50–$7.50`** (`--backup flash -w 4`, `~60–85 min`).
