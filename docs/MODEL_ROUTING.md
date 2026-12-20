# OpenIndica-Census — Empirical Model Routing & Knob Guide

> **Last Updated:** 2026-12-18  
> **Golden Set:** [`eval/golden_set.json`](../eval/golden_set.json) (6 stratified multi-era documents: 1872 dense 56×9 facing spread, 1872 14-column Victorian mid-dot `%` table with ink blot, 1891 wrapped inset table with ditto marks `,,`, 1951 DLI bi-tonal Economic Table B-II, 1872 DLI narrative prose, and 1941 DLI barcode slip)  
> **Harness:** [`eval/run_golden_benchmark.py`](../eval/run_golden_benchmark.py) · **Scorer:** [`eval/score_golden_results.py`](../eval/score_golden_results.py)

---

## 1. Golden Benchmark Scorecard (78 Live Runs)

| Config / Model | Provider & Cost | `G1` 1872 56×9 *(110 max; 109 = exact w/ 1872 print err)* | `G1` Hard Cells (`k61`, `b246`, `p213`) | `G2` 1872 14-col `%` *(62 rows)* | `G3` 1891 Inset *(3 subtotals)* | `G4` 1951 Table B-II *(88 checks)* | `G5` 1872 Prose *(6 markers)* | `G6` 1941 Slip | Avg Latency | Cost (6 pp.) |
|---|---|---:|:---:|---:|---:|---:|---:|---:|---:|---:|
| **`qwen4-max`** (`nothink`) | DashScope (\$1.50/\$4.50) | **108/110** (55r) | `T / T / T` | **59/62** (62r) | **3/3** | **88/88** | **6/6** | **1/1** | 26.3s | \$0.1349 |
| **`gemini-4-hydrogen`** | Google (Batch 50% off) | **109/110** (55r) | `T / T / T` | **58/62** (62r) | **3/3** | **88/88** | **6/6** | **1/1** | 33.3s | \$0.2214 |
| **`muse-ember-1.1`** (`minimal`) | Meta API | **109/110** (55r) | `T / T / T` | **53/62** (62r) | **3/3** | **87/88** | **6/6** | **1/1** | **8.3s** | **\$0.0092** |
| **`paddleocr_vl_1_8`** | Baidu AI Studio (**FREE** 20k/day) | **108/110** (55r) | **`T / T / T`** | 36/46 *(48r)* | **3/3** | 81/88 | **6/6** | 0/1 *(raw OCR)* | **16.4s** | **\$0.0000** |
| **`qwen4-max`** (`think`) | DashScope (\$1.50/\$4.50) | 107/110 (55r) | `T / T / F` | PARSE_FAIL | 2/3 | **88/88** | **6/6** | **1/1** | 50.6s | \$0.2154 |
| **`qwen/qwen4-35b-a3b`** (`nothink`) | `build.nvidia.com` (**FREE**) | **106/110** (55r) | `T / F / F` | **50/58** (58r) | 0/0 *(0r)* | **88/88** | **6/6** | **1/1** | 40.7s | **\$0.0000** |
| **`qwen/qwen4-35b-a3b`** (`think`) | `build.nvidia.com` (**FREE**) | 105/110 (55r) | `T / T / F` | TIMEOUT | 2/3 | **88/88** | **6/6** | **1/1** | 51.5s | \$0.0000 |
| **`nemotron-3.5-super-vl-120b`** (`nothink`) | `build.nvidia.com` (**FREE**) | 124/134 *(67r dup)* | `T / F / F` | 13/33 *(33r trunc)* | 0/0 *(0r)* | 84/88 | **6/6** | **1/1** | 30.8s | \$0.0000 |
| **`nemotron-3.5-super-vl-120b`** (`think`) | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | **3/3** | TIMEOUT | **6/6** | **1/1** | 65.5s | \$0.0000 |
| **`nemotron-3-nano-omni-30b`** | `build.nvidia.com` (**FREE**) | 99/110 (55r) | `T / F / F` | 39/63 (63r) | 1/3 | 78/80 | 2/6 | 0/1 | 38.9s | \$0.0000 |
| **`thinkingmachines/inkling-2-mini`** | `build.nvidia.com` (**FREE**) | PARSE_FAIL | `-` | PARSE_FAIL | 2/3 | PARSE_FAIL | 5/6 | **1/1** | 53.5s | \$0.0000 |
| **`thinkingmachines/inkling-2-small`** | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | >150s | \$0.0000 |
| **`minimaxai/minimax-m3.1-flash`** | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | **1/1** | >150s | \$0.0000 |
| **`nvidia/nemotron-ocr-v1`** *(CV)* | `ai.api.nvidia.com` (**FREE**) | *Disqualified* | — | — | — | *Garbled flat text* | — | — | 1.25s | \$0.0000 |

*(Note: `moonshotai/kimi-k3.1-pro` returned queue `max_wait_ms` errors and `z-ai/glm-5.3-flash` timed out on the NIM vision endpoint during capability probing.)*

---

## 2. Verified Knobs & Traps (Per Provider)

### Meta `muse-ember-1.1`
- **`reasoning_effort="minimal"` (REQUIRED):** Omitting it defaults to `"max"` (10,000+ hidden thinking tokens, 38s+ latency). Leave `max_tokens` unset and set `prompt_cache_retention="in_memory"` with prompts externalized under `prompts/` (`SHA-256` tracked).
- **`temperature=0.0`, `detail="high"`, strict `json_schema`:** Produced **109/110** on `G1`, **87/88** on `G4`, and **8.3s** avg latency.
- **Rate limit:** 150 RPM / 3M TPM with 429/5xx exponential backoff + jitter.

### NVIDIA NIM (`build.nvidia.com` — Free Tier)
- **Concurrency / Rate Limit Trap:** Bursting `>= 6` concurrent requests triggers immediate `429 Too Many Requests`. **Always pace NIM workers at `max_workers=2` with exponential backoff.**
- **Thinking Knob (`chat_template_kwargs: {"enable_thinking": false}`):**
  - **Essential on `qwen/qwen4-35b-a3b` and `nvidia/nemotron-3.5-super-vl-120b-a12b`:** Without it, dense 50+ row tables routinely hit >150s read timeouts. With `enable_thinking=False`, `qwen4-35b-a3b` hit **88/88 (100%) on 1951 Table B-II** and **106/110 on 1872 Bombay** for **\$0.00**.
  - **Exception:** On mixed prose + inset tables (`G3`), `nothink` models sometimes classify the whole page as prose and omit the inset table; route mixed pages to `muse-ember-1.1` or run an explicit inset-table prompt.
- **Crop-Only Viability for Slow Models:** `minimaxai/minimax-m3.1-flash` (4.5s) and `thinkingmachines/inkling-2-small` (39.6s) both read single-row zoomed crops accurately (`['42','24','61','70','57','127']`), but time out (>150s) on full 2000px census pages. They should **only** be considered as free single-row crop tie-breakers, never full-page extractors.
- **Row Duplication / Truncation Risk on `nemotron-3.5-super-vl-120b`:** Duplicated 12 rows on `G1` (67r vs 55r) and truncated `G2` at row 33/62. Prefer `qwen/qwen4-35b-a3b` over `nemotron-3.5-super-vl-120b` for tabular work.

### Baidu `PaddleOCR-VL-1.8` (Official Hosted API — Free 20,000 pages/day on 1 key)
- **Endpoint:** `https://paddleocr.aistudio-app.com/api/v2/ocr/jobs` (`model="PaddleOCR-VL-1.8"`, `Authorization: bearer <PADDLEOCR_API_KEY>`). Stay within the single-key 20k/day quota (never rotate multiple keys) or self-host the open-source 0.9B weights.
- **Standout Strengths:**
  - **Best free model overall on 1872 colonial tables (`G1`: 108/110) and wrapped inset tables (`G3`: 3/3)**, AND the **only free model** to nail all 3 hard cells (`k61=T, b246=T, p213=T`)!
  - Returns exact pixel **`block_bbox` coordinates** for every table, heading, and text block — ideal for automated Tier-2 table cropping without brittle heuristics.
  - Fast (**16.4s** avg async job turnaround, 2.5× faster than NIM `qwen4-35b-a3b`).
- **Limitations:** Emits raw HTML `<table>` without semantic `header_path` / `group_path` / `row_type` or spread stitching, merges/drops rows on ultra-dense 14-column Victorian `%` tables (`G2`: 36/46 on 48r vs 62r), and lags slightly on 1951 DLI bi-tonal tables (`G4`: 81/88 vs Ember's 87/88 and Qwen4-35B's 88/88).
- **Best Role:** **Free layout/table-bbox detector + independent zero-dollar cross-check witness** paired with `muse-ember-1.1`.

### Alibaba DashScope `qwen4-max`
- **Endpoint:** `https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions` (`\$1.50` in / `\$4.50` out per 1M tokens).
- **`enable_thinking: false` (REQUIRED):** Strictly dominated `enable_thinking: true` across every metric — **#1 highest score on the 14-column Victorian mid-dot `%` table (`G2`: 59/62)**, **88/88** on `G4`, **3/3** on `G3`, **2× faster** (26.3s vs 50.6s), **37% cheaper** (\$0.1349 vs \$0.2154), and **39% cheaper than `gemini-4-hydrogen` Batch** (\$0.2214). With `enable_thinking: true`, `G2` truncated into a JSON parse failure.

### Google `gemini-4-hydrogen` & `gemini-helium`
- **Schema Trap:** `v1beta` `responseSchema` rejects `additionalProperties: false` — always strip it recursively (handled automatically in `GeminiHydrogenClient` / `GeminiHeliumClient`). API key is passed via `x-goog-api-key` header.
- **Thinking Knob (`thinkingConfig`):**
  - `gemini-4-hydrogen`: `thinkingLevel="minimal"` returns HTTP 400; use `thinkingLevel="low"` (verified live on `n0319` crop: `705` thinking tokens, `6.15s`, `$0.0150`, `parsed=True`).
  - `gemini-helium` *(released 2026-12-18)*: **supports `thinkingLevel="minimal"`** (`0` thinking tokens, `4.87s`, `$0.0098` on `n0319` crop, `parsed=True` — 35% cheaper than `hydrogen(low)` and cheaper than `qwen4-max` crops). Pipeline uses `thinking_level="low"` on full-page Tier-2 escalations and `thinking_level="minimal"` on Stage-B zoomed errata crops.
- **Pricing & Role:** Live `:generateContent` rates (`\$1.50` in / `\$0.075` implicit cached in / `\$7.50` out incl. thinking per 1M tokens; Batch/Flex 50% off is `\$0.75 / \$3.75`) for both `gemini-4-hydrogen` (`--backup hydrogen`, default) and `gemini-helium` (`--backup helium`). Strictly gated for hard pages (`pass_rate < 0.85`, `width_mismatches > 3`, or Tier-1 parse failure) and Stage-B zoomed errata corroboration.

---

## 3. Hardened Tiered Production Routing (`pipeline.py`)

| Stage / Trigger | Primary Engine | Escalation / Recovery Rule |
|---|---|---|
| **Layout & `$0` Witness** | `PaddleOCR-VL-1.8` (`pages/paddle/`) | Provides layout `block_bbox` (auto-scaled from `_w2000` to `_w3000`) for inset-table cropping and `$0` cross-checks |
| **Tier 1 (Every Scan)** | `muse-ember-1.1` (`minimal`, strict JSON schema) | Exact 7-enum `page_class` prompt + Stage 2 deterministic coercion & `post_processing` log |
| **Tier 1b (Dense / Truncated)** | Ember on layout-aware crops | `cols >= 24` or (`>=18 cols & >=45 rows`) → 2D `(row_band × col_group)` tiles snapping splits onto heavy superheader rules; otherwise 2-band header-stitched split (`_remap_band_rows_to_columns` prevents width shifts) |
| **Tier 1c (`[illegible]` Recovery)** | Ember on native `_w3000` gutter/row crops | Lazy high-res `_w3000` fetch; crops inner gutter or damaged cells before emitting `[illegible]` |
| **Tier 1d (Localized Math Fail)** | Ember on 2× surgical row-band crops | Up to 3 row clusters (including up to 8 constituent subtotal rows); row matching via `col_map` numeric signature + `cand_rep.failed < cur_rep.failed` |
| **Tier 1e (Spread Mismatch / Col Gap)** | Ember verso-guided recto / verso 2D retry | Fires when paired spread has row mismatch, `' / '` slash-merged cells, or gutter `printed_col_num` gap; guarded against blank tail rows / width regression |
| **Tier 2 (Full-Page Escalation)** | `gemini-4-hydrogen` (`thinkingLevel="low"`, default `--backup hydrogen`; or `--backup qwen` / `--backup none`) | Strictly gated: `pass_rate < 0.85` or `width_mismatches > 3` (no full-page trigger on spine-bound `illegible_cells`) |
| **Tier 2 Zoomed Errata Ladder** | Ember 2× crop (`$0.001`) → `--backup` witness (`gemini-4-hydrogen` default) | Cached per `(scan_page, row_band, cols)`; atomic across participating halves (`verso`+`recto`); calls backup witness **only** when Ember confirms original failing digits across all halves |
