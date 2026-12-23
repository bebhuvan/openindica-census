# OpenIndica-Census — Empirical Model Routing & Knob Guide

> **Last Updated:** 2026-12-23 *(Phase A audit: `G2 band2x` overlap caveat added)*  
> **Golden Set:** [`eval/golden_set.json`](../eval/golden_set.json) (6 stratified multi-era documents: 1872 dense 56×9 facing spread, 1872 14-column Victorian mid-dot `%` table with ink blot, 1891 wrapped inset table with ditto marks `,,`, 1951 DLI bi-tonal Economic Table B-II, 1872 DLI narrative prose, and 1941 DLI barcode slip)  
> **Harness & Scorer:** [`eval/benchmark.py`](../eval/benchmark.py) (`probe`, `run`, `score`)

---

## 1. Golden Benchmark Scorecard (140+ Controlled Live Runs Across 24 Configs)

| Config / Model | Provider & Cost | `G1` 1872 56×9 *(110 max; 109 = exact w/ 1872 print err)* | `G1` Hard Cells (`k61`, `b246`, `p213`) | `G2` 1872 14-col `%` *(62 rows; 74r = pre-fix +12-row seam dup)* | `G3` 1891 Inset *(3 subtotals)* | `G4` 1951 Table B-II *(88 checks)* | `G5` 1872 Prose *(6 markers)* | `G6` 1941 Slip | Avg Latency | Cost (6 pp.) |
|---|---|---:|:---:|---:|---:|---:|---:|---:|---:|---:|
| **`muse-ember-1.1`** (`minimal`, 1×) | Meta API (\$0.07/\$0.35) | **109/110** (55r) | **`T / T / T`** | 53/62 (85.5%) | **3/3** | 87/88 | **6/6** | **1/1** | **8.3s** | **\$0.0092** |
| **`muse-ember-1.1`** (`minimal`, `band2x`) | Meta API (\$0.07/\$0.35) | 107/110 (55r) | `T / T / F` | 67/74* *(+9 exact dup)* | **3/3** | 87/88 | **6/6** | **1/1** | 21.3s | **\$0.0129** |
| **`qwen4-max`** (`nothink`, 1×) | DashScope (\$1.50/\$4.50) | **108/110** (55r) | **`T / T / T`** | **59/62 (95.2%)** | **3/3** | **88/88** | **6/6** | **1/1** | 26.3s | \$0.1349 |
| **`qwen4-max`** (`nothink`, `band2x` + `hires`) | DashScope (\$1.50/\$4.50) | 105/108 (55r) | `T / T / F` | 68/74* *(+11 exact dup)* | **3/3** | **88/88** | **6/6** | **1/1** | 42.9s | \$0.2136 |
| **`gemini-4-hydrogen`** (`low`) | Google (Batch 50% off) | **109/110** (55r) | **`T / T / T`** | **58/62 (93.5%)** | **3/3** | **88/88** | **6/6** | **1/1** | 33.3s | \$0.2214 |
| **`gemini-helium`** (`minimal`, live) | Google (\$1.50/\$7.50 live) | **109/110** (55r) | **`T / T / T`** | 52/62 (83.9%) | **3/3** | **88/88** | **6/6** | **1/1** | 21.6s | \$0.2290 |
| **`gemini-helium`** (`low`, live) | Google (\$1.50/\$7.50 live) | **109/110** (55r) | **`T / T / T`** | 53/62 (85.5%) | **3/3** | **88/88** | **6/6** | **1/1** | 23.9s | \$0.2530 |
| **`gemini-3.8-flash`** (`low`, `0` thoughts) | Google (\$0.75/\$3.75 live; \$0.375/\$1.875 Batch) | **109/110** (55r) | **`T / T / T`** | 50/62 (80.6%) | **3/3** | **88/88** | **6/6** | **1/1** | 28.0s | **\$0.0985** |
| **`gemini-3.5-flash-lite`** (`low`, `0` thoughts) | Google (\$0.30/\$2.50 live) | **108/110** (55r) | **`T / T / T`** | 48/62 (77.4%) | **3/3** | 86/88 | **6/6** | **1/1** | 17.0s | \$0.0778 |
| **`qwen3.8-flash`** (`nothink` + `hires`, 1×) | DashScope (\$0.16/\$0.47) | **108/110** (55r) | **`T / T / T`** | PARSE_FAIL | 2/3 | 86/88 | **6/6** | **1/1** | 33.0s | **\$0.0128** |
| **`qwen3.8-flash`** (`nothink` + `hires`, `band2x`) | DashScope (\$0.16/\$0.47) | PARSE_FAIL *(band 1)* | `-` | 64/74* *(+9 exact dup)* | **3/3** | **88/88** | **6/6** | **1/1** | 60.3s | **\$0.0225** |
| **`paddleocr_vl_1_8`** | Baidu AI Studio (**FREE** 20k/day) | **108/110** (55r) | **`T / T / T`** | 36/46 *(48r)* | **3/3** | 81/88 | **6/6** | 0/1 *(raw OCR)* | **16.4s** | **\$0.0000** |
| **`deepseek-flash`** (`thinking=disabled`, `band2x`) | DeepSeek (\$0.30/\$1.20) | 106/110 (55r) | `T / F / T` | 37/74* *(74r, digit errs)* | 1/3 | 83/88 | **6/6** | **1/1** | 50.5s | \$0.0301 |
| **`deepseek-flash`** (`thinking=disabled`, 1×) | DeepSeek (\$0.30/\$1.20) | 102/110 (55r) | `F / F / F` | 18/62 *(+6 copied rows)* | **3/3** | 75/88 | **6/6** | **1/1** | 32.5s | \$0.0216 |
| **`qwen4-max`** (`think`) | DashScope (\$1.50/\$4.50) | 107/110 (55r) | `T / T / F` | PARSE_FAIL | 2/3 | **88/88** | **6/6** | **1/1** | 50.6s | \$0.2154 |
| **`qwen/qwen4-35b-a3b`** (`nothink`) | `build.nvidia.com` (**FREE**) | **106/110** (55r) | `T / F / F` | **50/58** (58r) | 0/0 *(0r)* | **88/88** | **6/6** | **1/1** | 40.7s | **\$0.0000** |
| **`qwen/qwen4-35b-a3b`** (`think`) | `build.nvidia.com` (**FREE**) | 105/110 (55r) | `T / T / F` | TIMEOUT | 2/3 | **88/88** | **6/6** | **1/1** | 51.5s | \$0.0000 |
| **`nemotron-3.5-super-vl-120b`** (`nothink`) | `build.nvidia.com` (**FREE**) | 124/134 *(67r dup)* | `T / F / F` | 13/33 *(33r trunc)* | 0/0 *(0r)* | 84/88 | **6/6** | **1/1** | 30.8s | \$0.0000 |
| **`nemotron-3.5-super-vl-120b`** (`think`) | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | **3/3** | TIMEOUT | **6/6** | **1/1** | 65.5s | \$0.0000 |
| **`nemotron-3-nano-omni-30b`** | `build.nvidia.com` (**FREE**) | 99/110 (55r) | `T / F / F` | 39/63 (63r) | 1/3 | 78/80 | 2/6 | 0/1 | 38.9s | \$0.0000 |
| **`thinkingmachines/inkling-2-mini`** | `build.nvidia.com` (**FREE**) | PARSE_FAIL *(31k r_chr)* | `-` | PARSE_FAIL | 2/3 | PARSE_FAIL | 5/6 | **1/1** | 53.5s | \$0.0000 |
| **`thinkingmachines/inkling-2-small`** | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | >150s | \$0.0000 |
| **`minimaxai/minimax-m3.1-flash`** | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | **1/1** | >150s | \$0.0000 |
| **`nvidia/nemotron-ocr-v1`** *(CV)* | `ai.api.nvidia.com` (**FREE**) | *Disqualified* | — | — | — | *Garbled flat text* | — | — | 1.25s | \$0.0000 |

*(\*`G2 band2x` caveat from 2026-12-23 Phase A audit: the cached `74`-row `band2x` JSONs pre-date the `stitch.py` `_row_similarity` fix and retain a 12-row band-seam overlap where `Females..` met `2. Sangli .. Females.` — `9–11` rows have byte-identical `cells[:9]` across the seam, so `67/74`, `68/74`, and `64/74` are NOT 62-unique-row scores. Verified `$0` that the fixed `_row_similarity` now matches all duplicated seam pairs at `0.889–0.968` while still rejecting `deepseek_flash_nothink`'s 6 distinct-row copied values at `0.0`. `claude-haiku-5-5` and `claude-sonnet-5-5` use `anthropic-version: "2026-10-21"` + `output_config={"effort": "low"}` without `temperature`; skipped live scoring on 2026-12-23 due to zero account credit balance.)*

---

## 2. Verified Knobs & Traps (Per Provider)

### Meta `muse-ember-1.1`
- **`reasoning_effort="minimal"` (REQUIRED):** Omitting it defaults to `"max"` (10,000+ hidden thinking tokens, 38s+ latency). Leave `max_tokens` unset and set `prompt_cache_retention="in_memory"` with prompts externalized under `prompts/` (`SHA-256` tracked).
- **`temperature=0.0`, `detail="high"`, strict `json_schema`:** Produced **109/110** on `G1` (`1x`), **67/74 (90.5%)** on `G2` (`band2x`), **87/88** on `G4`, and **8.3s** avg latency.

### Baidu `PaddleOCR-VL-1.8` (Official Hosted API — Free 20,000 pages/day on 1 key)
- **Endpoint:** `https://paddleocr.aistudio-app.com/api/v2/ocr/jobs` (`model="PaddleOCR-VL-1.8"`, `Authorization: bearer <PADDLEOCR_API_KEY>`). Stay within the single-key 20k/day quota.
- **Role:** Runs in parallel on every page as (1) a **cleanly segregated secondary verification corpus (`release/paddle_ocr/`)** exported in JSONL, Markdown, HTML, CSV, Parquet, and cell-level `witness_comparison`, (2) pixel `block_bbox` layout detector, and (3) **anti-Goodhart 2D orthogonal equation cell healer**.

### Alibaba DashScope `qwen4-max` & `qwen3.8-flash`
- **Endpoint:** `https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions` (`qwen4-max`: `\$1.50/\$4.50`; `qwen3.8-flash`: `\$0.16/\$0.47` per 1M tokens).
- **`enable_thinking: false` + `vl_high_resolution_images: true` + `max_tokens: 16384` (REQUIRED):**
  - `qwen4-max` (`--backup qwen`): **#1 single-call score on 14-column Victorian `%` microtype (`G2`: 59/62 = 95.2%)**, **88/88** on `G4`, **3/3** on `G3`; with `band2x`, `0` truncations (`68/74` on `G2`).
  - `qwen3.8-flash` (`--backup qwen-flash`): hits **108/110 `[T/T/T]` on `G1`** (`\$0.0046`), **88/88 on `G4`** (`band2x`), and **64/74 (86.5%) on `G2`** (`band2x`) — an ultra-cheap (`~\$2–\$4/1k` pages) cross-family witness.

### DeepSeek `deepseek-flash`
- **True Knob Verified:** Must pass `"thinking": {"type": "disabled"}` (`api.deepseek.com/v1/chat/completions`); without it, `deepseek-flash` burns 900+ reasoning tokens even on 1-row crops and truncates dense pages.
- **Controlled Verdict:** With `thinking=disabled` (`0` reasoning tokens, `0` truncations), `deepseek-flash` (`1x` and `band2x`) scored `102–106/110` on `G1`, only `29%–50%` on `G2`, and `75–83/88` on `G4` at `3.3×` Ember's cost and `6×` Ember's latency — fairly retired behind `muse-ember-1.1` and `qwen3.8-flash` for dense tabular microtype.

### Google `gemini-4-hydrogen`, `gemini-helium` & `gemini-3.8-flash`
- **Schema Trap:** `v1beta` `responseSchema` rejects `additionalProperties: false` — stripped automatically in `GeminiHydrogenClient` / `GeminiHeliumClient` / `GeminiFlashClient`.
- **Thinking Knob (`thinkingConfig`):**
  - `gemini-4-hydrogen` (`--backup hydrogen`): `thinkingLevel="low"` (`109/110` on `G1`, `58/62` on `G2`, `88/88` on `G4`).
  - `gemini-helium` (`--backup helium`): supports `thinkingLevel="minimal"` (`109/110` on `G1`, `88/88` on `G4`, `0` thinking tokens on 4/6 pages) and `thinkingLevel="low"`.
  - `gemini-3.8-flash` (`--backup flash`): `thinkingLevel="low"` emits **`0` thinking tokens** across all 6 golden pages, hitting **`109/110 [T/T/T]` on `G1`**, **`88/88` on `G4`**, **`3/3` on `G3`**, and **`50/62` on `G2`** at **half the price** of Hydrogen/Helium (`\$0.75/\$3.75` live, `\$0.375/\$1.875` Batch).

---

## 3. Hardened Tiered Production Routing (`pipeline.py`)

| Stage / Trigger | Primary Engine | Escalation / Recovery Rule |
|---|---|---|
| **Parallel Corpus & `$0` 2D Witness** | `PaddleOCR-VL-1.8` (`pages/paddle/` → `release/paddle_ocr/`) | Segregated multi-format corpus + `block_bbox` scaling (`_w2000` → `_w3000`) + anti-Goodhart 2D orthogonal equation witness healing |
| **Tier 1 (Every Scan)** | `muse-ember-1.1` (`minimal`, strict JSON schema) | Exact 7-enum `page_class` prompt + Stage 2 deterministic coercion & `post_processing` log |
| **Tier 1b (Dense / Truncated)** | Ember on layout-aware crops | `cols >= 24` or (`>=18 cols & >=45 rows`) → 2D `(row_band × col_group)` tiles snapping splits onto heavy superheader rules; otherwise 2-band header-stitched split |
| **Tier 1c (`[illegible]` Recovery)** | Ember on native `_w3000` gutter/row crops | Lazy high-res `_w3000` fetch (or local PDF `pdftoppm` render); crops inner gutter or damaged cells before emitting `[illegible]` |
| **Tier 1d (Localized Math Fail)** | Ember on 2× surgical row-band crops | Up to 3 row clusters; row matching via `col_map` numeric signature + `cand_rep.failed < cur_rep.failed` |
| **Tier 1e (Spread Mismatch / Col Gap)** | Ember verso-guided recto / verso 2D retry | Fires when paired spread has row mismatch, `' / '` slash-merged cells, or gutter `printed_col_num` gap |
| **Tier 2 (Full-Page Escalation)** | `--backup flash\|qwen-flash\|helium\|hydrogen\|qwen\|none` | Strictly gated: `pass_rate < 0.85` or `width_mismatches > 3` or Tier-1 parse failure |
| **Tier 2 Zoomed Errata Ladder** | Ember 2× crop (`\$0.001`) → `--backup` witness | Cached per `(scan_page, row_band, cols)`; atomic across participating halves; calls backup witness **only** when Ember confirms original failing digits across all halves |
