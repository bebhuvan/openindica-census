# OpenIndica-Census — Engineering Learning Log

> **Last Verified:** 2026-12-23 (Phase A Fresh-Eyes `$0` Audit + Phase B 1951 / 1961 / 1981 All-India Live Samples + 766-Page 1872 Bombay Re-Assembly)

---

## 0. 2026-12-23 — Phase B Multi-Decade Modern Census Live Samples (`1951`, `1961`, `1981` — `61` pp., `$2.6810` total spend) & Structural Hardening
- **Scan Quality Selection Across Repositories:**
  - **1951 (`~/Downloads/52737_1951_APP.pdf`, NADA `28409`):** *Vol. I, Part I-B: Appendices to the Census Report* (`424` pp., 300-PPI 1-bit JBIG2); ran complete *Appendix III, Annexure II* (`pp. 241–264`, `24` pp. = 12 consecutive 17-column facing spreads).
  - **1961 (`data/pdfs/1961_india_union_pca.pdf`, NADA `32530`):** *Vol. I, Part II-A(ii): Union Primary Census Abstracts, India* (`269` pp., **`4872 × 6245` px @ 300 PPI** broadsheet); ran `NOTES` + three 6-page 50-column multi-spread cycles (`pp. 85–103`, `19` pp.). Also downloaded **1971** *Vol. I, Part II-A(ii): Union Primary Census Abstract* (`50751_1971_UNI.pdf`, NADA `32529`, **`3280 × 4320` px @ 400 PPI**).
  - **1981 (`sochara.censusofindia1981.0000ppad` on Internet Archive vs NADA `31455`):** Selected IA's **`3145 × 4456` 360-PPI 24-bit full-color RGB** scan (zero pencil marks, zero JBIG2 glyph swaps) over NADA's `2160 × 3072` 1-bit JBIG2 stencil; ran three 6-page 33-column All-India State/UT cycles (`n0081–n0098`, `18` pp.).
- **First-Principles Multi-Era Root Causes Discovered & Fixed Test-First (`31/31` tests passing):**
  1. **Parent-only summary attributes & top-down `row_type` blocks (`reconcile.py`):** Skipped vertical sum checks when all child cells are blank `""` (`1931 Total number`, `Total Un-classified population`, eliminating `18` bogus `0.0` errata on 1951) and checked top-down `row_type in ("subtotal", "total", "grand_total")` header blocks (`1951` math checks `120 -> 359` passed = **`91.82%`**).
  2. **Non-exhaustive PCA indicator columns & financial columns (`reconcile.py`):** Excluded overlapping PCA indicators (`Scheduled Castes`, `Scheduled Tribes`, `Houseless`, `Institutional`, `Disabled`) and municipal revenue/income columns (`Gross Municipal Income`) from `detect_cross_religion_groups` against `Total Population` (eliminating `549` bogus `SC+ST+Literates != Total Pop` checks on 1961 and `271` false `No. IX` failures on 1872).
  3. **Trailing ` T` / ` R` / ` U` labels & top-down State `T/R/U` headers (`reconcile.py`):** Extended `_tru_sector_token` for `"INDIA T"` / `"1 Srikakulam R"` labels and guarded `tru_triples` rollups by `_group_key` so top-down State headers (`ASSAM T`, `BIHAR T`) never sum the preceding State's districts backwards (`1961` math checks `2,680 -> 4,450` passed = **`98.39%`**).
  4. **Codex overleaf parity, spine-populated `(a)`-row alignment & period-before-comma typos (`stitch.py`, `reconcile.py`, `export.py`):** Forbade odd->even overleaf pairings (`(5)-(6)`) and backward column numbers, aligned 1961 `75 vs 57` `(a)` area spreads 1-to-1 via spine-populated gutter rows (`0` spread warnings; verified `BIHAR` & `14 Hazaribagh` exact against 1961 `CORRIGENDUM`), parsed `38.116,082 -> 38116082.0` while preserving diplomatic `raw_text`, isolated `errata_sig_set` by `col_indices`, pruned stale Stage-1 errata, and anchored `_ensure_crop_thumbnail` to `.paddle.json` `table_blocks` Y-bounds.
- **Verified Phase B Live Results (`61` pp., `$2.680957` total spend, `0` SHA-256 mismatches across `116 + 121 + 140` release files):**
  - **1951 (`24` pp., `$0.278118` = `$11.59/1k`):** `1` unified `309×16` table (`4,896` cells), **`359 / 391` (`91.82%`)** math pass, `0` `[illegible]`, **`96.97%`** Paddle agreement (`2,563` agree / `80` disagree), `100%` `censusindia.gov.in` URLs.
  - **1961 (`19` pp., `$2.367482` total — `~$0.055` Stage-1 Ember + `$2.31` pre-fix `SC+ST+Literates` errata zoom calls now eliminated):** `9/9` paired spreads (`4/9` `100%` pass, `8,841` cells), **`4,450 / 4,523` (`98.39%`)** math pass, `0` `[illegible]`, **`98.17%`** Paddle agreement (`3,055` agree / `57` disagree), `3` `indicator_definitions.jsonl` entries (`p. 85 NOTES`).
  - **1981 (`18` pp. 360-PPI RGB, `$0.035357` = `$1.96/1k`):** `9/9` paired spreads (`6/9` `100%` pass, `2,271` cells), **`1,354 / 1,358` (`99.71%`)** math pass (`4` honest discrepancies: `INDIA` J&K occupied-area footnote `90,839 km²` + `'55.157'` & `'2,907.911'` printed period-for-comma typos), `1` `[illegible]` (`211,07[illegible]`), **`99.81%`** Paddle agreement (`533` agree / `1` disagree on that single `[illegible]` cell).

## 0a. 2026-12-23 — Phase A Fresh-Eyes `$0` Audit & Root-Cause Fixes (`$0.00` spent)
- **Verified Fixes Across 11 Files (`uv run pytest`: `29/29 passed`, `ruff`: clean, `MANIFEST.sha256`: `10,919/10,919 OK`):**
  - **Page-local crop coordinates & recto provenance (`export.py`):** Stitched `row_index`/`total_rows` shifted thumbnails on continuation pages (`n0013_fail_r100.jpg` previously showed `SHOLAPUR` rows 70–79); switching to `source_row_index` / `recto_source_row_index` and `page_row_count_by_scan` centered `crops/n0013_fail_r43.jpg` directly on Dharwar's `Total...` (`4564.96 | 988,037`). Recto-only cells/checks now map `scan_page` and `source_page_url` to `recto_source_scan_page`.
  - **No hardcoded `archive.org` URLs for local PDFs (`export.py`, `narrative.py`, `paddle_corpus.py`, `pipeline.py`):** Threaded `source_url_by_scan` / `item_url` through manifests, tidy cells, reader HTML, Markdown, indicator definitions, geography crosswalk, errata, and witness tables.
  - **2D Paddle heal audit trail (`paddle_corpus.py`, `pipeline.py`, `export.py`):** Preserved `pre_heal_cells`, stamped `crop_provenance_ref`, passed `is_currency`/`is_area_aga` into `parse_census_number`, and exported `release/paddle_ocr/healed_cells_ledger.csv` (`48` rows; loaded as `paddle_healed_cells` in DuckDB & SQLite).
  - **Witness comparison honesty (`paddle_client.py`, `paddle_corpus.py`):** Reserved `"0"` strictly for explicit nil tokens (not `""`), blocked `""`-vs-nil false `numeric_match`, and gated comparable rows at `row_match_score >= 0.55`. Re-assembly on 766 pp.: `191,033` agreeing / `19,267` disagreements / `430,347` unmatched (**`90.84%`** comparable agreement vs `86.72%` noisy baseline; `-13,589` low-score/blank-vs-nil disagreements).
  - **Cross-table & reconciliation precision (`reconcile.py`, `stitch.py`, `provenance.py`, `eval/benchmark.py`):** Required full age span `(0,`..`,+inf)` or `95%–105%` printed-% sum in `reconcile_cross_tables` (`cross_table_age_pct` fails **`9,174 -> 7,464`**, `-1,710` partial-denominator false fails, passes `7,834 -> 7,820`); extended `NON_ADDITIVE_HEADER_RE` (`Location Code`, `Sl./Sr. No.`, `Serial`, `Code`), `A_G_A_RE` unicode fractions (`¼`/`½`/`¾`), mixed-`row_type` stacked `T/R/U`, `can_continue_vertically` (stopped bare `return has_contd` forcing incompatible `18-col` `n0750` into `21-col` `No. IX` tables: `328 -> 334` tables, **`85.96% -> 86.22%`**, **`87,743` pass / `14,028` fail**, **`12` passing tables**, up from `9`), `.d`/`.e` docs in `ddi_codebook.xml` & `release/README.md`, `backup_escalated_pages` counting `flash`/`qwen-flash` + separate `tier2_qwen_flash` raw payload tag, and `stitch.py` `_row_similarity` sex-prefix fix (scoring `0.889–0.968` on all cached `G2 band2x` seam dups while keeping `deepseek_flash_nothink` copied rows at `0.0`).
- **Remaining Honest Limitations:** Pixel-baked 90° counterclockwise broadsheets (`n0751`, `n0752` — `useDocOrientationClassify` stays `False` to preserve `_w2000 -> _w3000` bbox alignment); `""` still treated as `0.0` in `reconcile.py` for genuine 1872 structural blanks; `volume_tidy.parquet`/DuckDB/SQLite omit explicit `is_unavailable`/`is_not_applicable` booleans (only `.dta` encodes `.d`/`.e`); recto-only crop highlights still pass stitched `col_index`/`n_cols` to `_ensure_crop_thumbnail`.

## 0b. 2026-12-23 — Data Store Hardening, Segregated `paddle_ocr/`, Multi-Era PCA Rules & Fair Knob Audit (`$0.9813` total spend)
- **Stage-2 Forensic Root Causes Fixed (`$0.00`, 766-page `data/bombay_1872_part3/`):**
  - Inspected scans `n0031–32`, `n0033`, `n0035`, `n0037`, `n0040`, `n0051`, `n0087–88`, `n0135–136` and fixed: (1) spine-straddling superheaders (`Buddhist.`, `Others.`) across facing spreads + alternating-sex multi-spread verso pairing (`341 -> 328` tables); (2) unlabelled 2-row `Total.. { [Males], [Females] } -> Grand Total` collectorate blocks (`n0051`, fixing `85%` false fail rate on `vertical_grand_total`); (3) distinct `100%` religion vs. sex sub-partitions under flat `Percentage` headers (`n0032`, fixing `200%` false failures); (4) `"X on total ... population"` rate columns (`n0040`); (5) anti-Goodhart **2D orthogonal `PaddleOCR-VL-1.8` witness healing** (`48` cells healed across 766 pp.; `7/7` visually scan-checked = `100%` precision, `0` false positives). Result: **`82.36% -> 85.96%` math pass rate (`87,729` pass / `14,326` fail, `-3,845` failures)**, `11,201/11,201` `MANIFEST.sha256` OK.
- **Segregated Parallel `release/paddle_ocr/` Corpus & DFI Multi-Era Readiness (`$0.00`):**
  - Isolated all secondary PaddleOCR outputs into `release/paddle_ocr/` (`pages.jsonl`, `full_document.md`, `925` `tables_html/` & `tables_csv/`, `paddle_tables.parquet` with `408,806` cells, `witness_comparison.parquet`/`.csv` comparing `640,647` cells at `86.72%` comparable agreement) + DuckDB/SQLite views, uncapped `verification_queue.csv` (`16,554` actionable items), `indicator_definitions.jsonl` (`387` entries), `(Persons, Males, Females)` + stacked `Total = Rural + Urban` + 4-way missingness (`.a`–`.e`) + headerless vertical continuations, and JBIG2-aware `LocalPDFClient` (`--pdf`).
- **12-Config Knob-Controlled Golden Benchmark (`eval/benchmark.py`, `$0.9813` <= `$5.00` cap):**
  - Verified `"thinking": {"type": "disabled"}` on `deepseek-flash` (`0` thoughts, `0` truncations, `3.0s` crop; full-page/band2x `G2=29–50%`, `G4=85–94%` — fairly retired behind Ember); verified DashScope `qwen3.8-flash` (`vl_high_resolution_images=True, enable_thinking=False`: `G1=108/110 [T/T/T]` at `$0.0046`, `band2x` `G4=88/88`, `G2=64/74`) and `gemini-3.8-flash` (`low`, `0` thoughts: `G1=109/110 [T/T/T]`, `G4=88/88`, `G2=50/62` at half Hydrogen's cost); wired `--backup flash` and `--backup qwen-flash`.

---

## 1. Verified Root Causes Fixed Across the Pipeline

1. **Invalid Qwen `page_class: "table"` (`15/40` baseline pages)**
   - **Root Cause:** `USER_PROMPT_QWEN` omitted the 7-value `page_class` enum and Qwen outputs were accepted without schema validation.
   - **Fix:** Externalized prompts to SHA-256-tracked templates under `prompts/` (`census_user_json_v2.txt` with explicit enum) + `validate_and_coerce_extraction` logging every coercion without mutating Stage 1 raw payloads. Result: **`0/51` invalid `page_class`** on Gate.

2. **`_w2000` vs `_w3000` Coordinate Space Mismatch & Cropping Clips (`n0010`, `n0341–n0350`)**
   - **Root Cause:** `PaddleOCR-VL-1.8` ran on `_w2000` (`~2315×3735`) scans while zoomed recovery crops opened `_w3000` (`~4630×7470`) and applied unscaled pixel `block_bbox` coords, cropping to the top-left quarter. Additionally, `make_col_row_tiles` clipped non-inset outer margins to tight Paddle bounds and split `Others.` mid-word on `n0342`, while `merge_band_tables` concatenated mismatched lower-band widths (`26` vs `27` cols on `n0348`) without column projection.
   - **Fix:** Recorded `image_size` on `PaddlePageResult`, added `_resolve_paddle_scale` (auto-scaling sibling `_w2000 -> _w3000` boxes), kept `x_left=0..w` for full-page `make_col_row_tiles`, snapped `_choose_column_split_xs` onto heavy full-height superheader rules, added `_remap_band_rows_to_columns` in `merge_band_tables`, and dropped superfluous `1.5×` inflation on native `_w3000` crops.

3. **Unpaired Facing Spreads (`7/17` baseline spreads) & Guided Retry Regressions (`n0324`)**
   - **Root Cause:** VLMs tagged several recto halves as `"none"` or mis-tagged `"verso_left"` (`n0342`, `n0330`), preventing pairing; conversely, `tier1e_verso_guided_recto` replaced valid `99%` Qwen extractions when guided band merges emitted blank trailing rows (`n0324`).
   - **Fix:** Updated `can_pair_facing_spread` (`stitch.py`) with structural invariants (`r_empty_lbl >= 0.85` facing populated verso, or continuous `printed_col_num` + structural cues), added DP anchor alignment, and guarded `_retry_mismatched_spreads` on empty rows, width mismatches, and pass-rate degradation. Result: **`100%` facing-spread pairing** across `318–337` and `340–359`.

4. **Row-Shift Corruption in Zoomed Crops (`n0352 r24`) & False Print Errors (`n0347`, `n0351`)**
   - **Root Cause:** `_match_crop_row_to_table_row` blindly trusted `expected_pos` when `row_label` was empty/generic (`""`, `Males`, `Females`, `Total`), shifting neighbor rows; Stage 2/1 errata verification checked full-page correlated errors or single spread halves (`n0351` logged false errata caused by `n0352`), and called `qwen4-max` unconditionally on `216` checks (`$3.00` on `20` pages).
   - **Fix:** Replaced blind positional lookup with `col_map`-aware numeric cell-signature matching, implemented a cached **two-stage zoomed crop ladder** (`$0.001` Ember first → `qwen4-max` witness only when **all** participating spread halves confirm original anomalies without healing), and guarded `detect_cross_religion_groups` against partial subset religion sums.

5. **Deterministic Arithmetic Coverage Gaps (`Rs. a. p.`, Multi-Block Totals, Cross-Tables, Unchecked)**
   - **Root Cause:** Space-stripping corrupted `Rs. a. p.` currency (`12,487 12 6` -> `124,871,26`), empty `super_prefix` in `detect_split_total_groups` caused `86` false errata on `n0318`, multi-block `row_type="total"` accumulated prior blocks, straddled `[unsexed]`/`[spanned]` cells were stuffed into `Males`, and `checks == 0` returned `0.0` instead of `None`.
   - **Fix:** Added rational `Rs. a. p.` parsing (`currency_unit="Rs.a.p."`), `detect_split_total_groups` non-empty prefix guard, `Total`/`Subtotal`/`Grand Total` block resets, `Total Males`/`Total Females`/`Grand Total` & `Approximate Sexual` rules, `vertical_entity_mf_total` `[Males, Females, Total]` checks, `reconcile_cross_tables` (`II.A <-> II.B`, `III.A <-> III.B`), and `check_printed_page_continuity`.

---

## 2. Pre-Flight Verification Gate Results (`variouscensusin05unkngoog`, 1872 Bombay)

| Slice | Stage / Run | Pages | Invalid `page_class` | Assembled Tables | Math Checks Passed / Failed | Math Pass Rate | `[illegible]` Cells | Confirmed Print Errors | Cross-Table Checks (`II.A↔II.B`, `III.A↔III.B`) | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| **`1–11`** *(Front matter, TOC, Errata, Fold-out summary)* | **Gate After** | 11 | **0 / 11** | 2 | **83 / 1** | **98.81%** | 2 | 0 | — | **$0.0508** (`$4.62/1k`) |
| **`318–337`** *(Religion, `Rs.a.p.`, Cattle/Sheep spreads)* | Baseline Before | 20 | 9 / 20 | 10 | 1,505 / 164 | 90.17% | 16 *(s2)* | 366 *(bogus)* | — | `$0.6097` |
| **`318–337`** | **Gate After** | 20 | **0 / 20** | **4** *(100% paired)* | **2,145 / 109** | **95.16%** | 15 | **19** *(all w/ crops)* | — | **$0.6430** (`$32.15/1k`) |
| **`340–359`** *(Ultra-dense 27-col age & literacy % spreads)* | Baseline Before | 20 | 6 / 20 | 17 *(7/17 unpaired)* | 2,633 / 340 | 88.56% | 144 *(s2)* | 6 | — | `$0.4282` |
| **`340–359`** | **Gate After** | 20 | **0 / 20** | **9** *(100% paired)* | **4,483 / 183** | **96.08%** | **65** | **16** *(all w/ crops)* | **3,207 pass** / 43 skip / 736 fail | **$1.1231** (`$56.16/1k`) |

### Release Verification Checklist (Gate Bundles)
- **All release bundles (`gate_1872_bombay_001_011`, `318_337`, `340_359`)** emitted and verified: `volume_metadata.json`, `pages.jsonl`, `volume_narrative.md`, per-table CSV/Parquet, unified `volume_tidy.parquet`, `volume.duckdb`, `volume.sqlite` (FTS5 `pages_fts`), Stata `volume_tidy.dta` (extended missing codes `.a`/`.b`/`.c`), multi-sheet `volume_tables.xlsx`, `datapackage.json`, `croissant.json`, `ddi_codebook.xml`, `CITATION.cff`, `geography_entities.csv`, 16-col `errata_ledger.csv` (0 missing crop thumbnails), `verification_report.html`, and **`MANIFEST.sha256` (`0` SHA-256 mismatches across 33 + 148 + 399 = 580 release files)**.
- **Full 766-Page Cost Projection (`variouscensusin05unkngoog`):**
  - Blended 51-page Gate rate (`$1.8169 / 51 = $0.0356/p`) projects **`~$27.29`**.
  - Composition-weighted projection (~15 front/end pages at `$0.005/p`, ~550 standard census tables at `$0.032/p`, ~200 ultra-dense 27-col `%`/age tables at `$0.056/p`) projects **`~$28.88` (expected `$27–$32`; worst-case all-dense upper bound `~$43.00`)**.

---

## 5. Tier-2 Backup Switch (`gemini-4-hydrogen` Default, `--backup hydrogen|qwen|none`)

- **Why switch from `qwen4-max` to `gemini-4-hydrogen`:**
  - Across the 51-page Gate, `muse-ember-1.1` (546 calls across Tier 1 + all crops/tiles) cost only **`$0.4925` (`$9.66/1k` pages)**, whereas `qwen4-max` (75 calls) accounted for `68%–75%` of total spend (`$1.1797`) and **truncated into invalid JSON (`NONE`) on 4/12 full-page escalations** (`n0326`, `n0328`, `n0348`, `n0350`), while `n0344`/`n0346` escalated purely due to physically spine-trimmed `illegible_cells >= 5`.
- **Empirical `thinkingConfig` Probe & Live Spot-Verification (`n0326`, `n0348`, `n0350`, + crop):**
  - `thinkingLevel="minimal"` returns HTTP 400 on `gemini-4-hydrogen`; **`thinkingLevel="low"`** cuts `thoughtsTokenCount` **5.6×** (`466` vs `2,600` default) and latency **2.9×** (`4.0s` vs `11.7s`).
  - On the 3 hardest Gate pages where `qwen4-max` returned `PARSE_FAIL`:
    - `n0326` (15-col): Ember `43/60 (71.7%)` → Hydrogen `48/60 (80.0%, +8.3 pp)`, `0 wm`, `$0.1076` (live).
    - `n0348` (27-col): Ember 2D-tiled `106/141 (75.2%, 62r)` vs Hydrogen `83/101 (82.2%, 51r)`, `0 wm`, `$0.1889` (`_is_better_table` protects full row count).
    - `n0350` (27-col): Ember `77/127 (60.6%, 1 wm)` → Hydrogen `85/130 (65.4%, +4.8 pp, 0 wm, 0 ill)`, `$0.0930` (live).
    - Zoomed errata crop (`n0318_fail_r29.jpg`): `parsed=True`, `STOP`, `13.1s`, `$0.0304` (live).
- **Tightened Escalation Policy (`pipeline.py`, `cli.py`):**
  - Default `--backup hydrogen` (alternatives: `--backup qwen`, `--backup none`).
  - Full-page Tier-2 escalation triggers **only** on `pass_rate < 0.85` or `width_mismatches > 3` (dropping `illegible_cells >= 5`), cutting full-page escalations on the 51-page Gate in half (`12/51 -> 6/51`).
  - `GeminiHydrogenClient` now defaults to `thinking_level="low"` and reports true live `:generateContent` pricing (`$1.50/$7.50` per 1M tokens).

---

## 6. Multi-Era Structural Parsers (Layer 1, `$0`) & Blind Stitched-Table Crop Adjudicator (Layer 3)

- **Layer 1 (`$0` Multi-Era Structural Fixes across 1872 / 1951 / 1961 / 1981):**
  - **Parenthesized inline cell footnotes & stray 1-bit JBIG2 dot-specks (`reconcile.py`):** Leading `(a) 1,232,561` / `(b) 5,554` markers (1961 Surveyor General vs State Survey area lines) now extract `footnote_marker="(a)"/"(b)"` while parsing the numeric value; leading dot-specks before space/comma-grouped integers (`. 2,938`) parse cleanly without disturbing decimals (`.5` stays `0.5`).
  - **Column-type-gated period-for-comma thousands (`reconcile.py`, `export.py`, `paddle_corpus.py`):** Printing/OCR period-for-comma thousands typos (`55.157`, `2,907.911` on 1961/1981 discrete person/house columns) convert to integers **only** when `is_integer_count_column(col)` is positive and not fractional/area/rate/`000's`, preserving decimal areas (`3,208,825.0`, `52,564.2`).
  - **`cells[0]` `T/R/U` sector column & 4-row staggered `(a)/(b)` area realignment (`reconcile.py`, `prompts.py`):** `_tru_sector_token` now inspects the `Total Rural Urban` sector column (`cells[tru_col_idx]`) when `row_label` omits `T/R/U`, and `validate_and_coerce_extraction` realigns 4-row staggered `(a)`/`(b)` area blocks (`1961` `n0098`, shifting `row_type` from the auxiliary `(a)` line onto the `T` row).
  - **Spine-split rate headers & tall-broadsheet crop centering (`reconcile.py`, `export.py`):** Added `number per` and `10,000 of (general|total|classified|livelihood)` to `NON_ADDITIVE_HEADER_RE` so spine-split 1951 `per 10,000` rate columns are not summed vertically, and reduced `_ensure_crop_thumbnail` `hdr_box_h` to `0.14` so 57-row 1961 broadsheet crops center accurately.
- **Layer 3 (100% Blind Stitched-Table + Cross-Family Crop Adjudicator, `pipeline.py`):**
  - **Root Causes Fixed:** (1) `_verify_errata_with_zoomed_crops` previously validated candidate heals on the isolated single-page `page_ext` (`reconcile_table(page_ext)`), rejecting `100%` of vertical heals on label-less recto spread halves (`0 >= 0`); (2) Stage B (`gemini-3.8-flash` / `hydrogen` / `qwen`) discarded its own blind `pending_i` diff edits (`agreed_i, _, _ = ...`) when Ember repeated a 1-digit bias on Stage A; (3) `_map_crop_cols_to_table` used `min(hint_cols) - 1` instead of `crop_row_band`'s `min(col_indices) - 2` on 15+ column tables.
  - **Anti-Goodharting Invariants:** Zero expected/computed numbers are ever sent in VLM prompts (`census_crop_verify_v1`). Candidate edits from Stage A or Stage B commit **iff** they strictly reduce `reconcile_table` failures on the assembled stitched table without regressing single-page checks or row widths, preserving pre-heal diplomatic strings in `pre_heal_cells`. `confirmed_source_print_error` requires 100% participating-row coverage, dual-family agreement, and **zero** 2D equal-magnitude orthogonal single-cell failure ambiguity (`_check_has_orthogonal_cell_ambiguity`, preventing broken 1-bit JBIG2 glyphs like `1961` `5 Krishna` `25,628 -> 25,528` from being mislabeled as printer errors).
- **Verified Post-Layer-1+3 Multi-Era Results (`+$0.2714` total Layer-3 spend across 61 pages):**
  - **1981 All-India PCA (`18` pp., 360-PPI RGB):** **`1,420 / 1,421` (`99.93%`)** (`8/9` spreads `100%` pass; sole discrepancy is `INDIA * ‡ ††` `-90,839.0 km²` J&K footnote exclusion), `$0.0406` (`$2.25/1k`).
  - **1961 All-India Union PCA (`19` pp., 300-PPI broadsheet):** **`4,979 / 4,992` (`99.74%`)** (up from `98.39%` / `73` fails → `13` fails; `15` cells healed, Paddle agreement `98.17% -> 98.67%`).
  - **1951 All-India Vol. I Part I-B (`24` pp., 300-PPI 1-bit JBIG2):** **`243 / 250` (`97.20%`)** (up from `91.82%` / `32` fails → `7` fails: `2` corroborated print errors + `5` queued discrepancies; `27` cells healed, Paddle agreement `96.97% -> 97.46%`), `$0.4235` (`$17.65/1k`).
  - **1872 Bombay Part III (`766` pp., `$0` Stage-2 refresh):** **`87,689 / 101,402` (`86.48%`)** (`-613` false failures vs `8e77991` baseline, `11,734/11,734` `MANIFEST.sha256` OK).


