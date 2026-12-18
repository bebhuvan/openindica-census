# OpenIndica-Census — Empirical Model Routing & Knob Guide

> **Last Updated:** 2026-12-18  
> **Golden Set:** [`eval/golden_set.json`](../eval/golden_set.json) (6 stratified multi-era documents: 1872 dense 56×9 facing spread, 1872 14-column Victorian mid-dot `%` table with ink blot, 1891 wrapped inset table with ditto marks `,,`, 1951 DLI bi-tonal Economic Table B-II, 1872 DLI narrative prose, and 1941 DLI barcode slip)  
> **Harness:** [`eval/run_golden_benchmark.py`](../eval/run_golden_benchmark.py) · **Scorer:** [`eval/score_golden_results.py`](../eval/score_golden_results.py)

---

## 1. Golden Benchmark Scorecard (60 Live Runs)

| Config / Model | Provider & Cost | `G1` 1872 56×9 *(110 max; 109 = exact w/ 1872 print err)* | `G1` Hard Cells (`k61`, `b246`, `p213`) | `G2` 1872 14-col `%` *(62 rows)* | `G3` 1891 Inset *(3 subtotals)* | `G4` 1951 Table B-II *(88 checks)* | `G5` 1872 Prose *(6 markers)* | `G6` 1941 Slip | Avg Latency | Cost (6 pp.) |
|---|---|---:|:---:|---:|---:|---:|---:|---:|---:|---:|
| **`gemini-4-hydrogen`** | Google (Batch 50% off) | **109/110** (55r) | `T / T / T` | **58/62** (62r) | **3/3** | **88/88** | **6/6** | **1/1** | 33.3s | \$0.2214 |
| **`muse-ember-1.1`** (`minimal`) | Meta API | **109/110** (55r) | `T / T / T` | **53/62** (62r) | **3/3** | **87/88** | **6/6** | **1/1** | **8.3s** | **\$0.0092** |
| **`qwen/qwen4-35b-a3b`** (`nothink`) | `build.nvidia.com` (**FREE**) | **106/110** (55r) | `T / F / F` | **46/58** (58r) | 0/0 *(0r)* | **88/88** | **6/6** | **1/1** | 40.7s | **\$0.0000** |
| **`qwen/qwen4-35b-a3b`** (`think`) | `build.nvidia.com` (**FREE**) | 105/110 (55r) | `T / T / F` | TIMEOUT | 2/3 | **88/88** | **6/6** | **1/1** | 51.5s | \$0.0000 |
| **`nemotron-3.5-super-vl-120b`** (`nothink`) | `build.nvidia.com` (**FREE**) | 124/134 *(67r dup)* | `T / F / F` | 13/33 *(33r trunc)* | 0/0 *(0r)* | 84/88 | **6/6** | **1/1** | 30.8s | \$0.0000 |
| **`nemotron-3.5-super-vl-120b`** (`think`) | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | **3/3** | TIMEOUT | **6/6** | **1/1** | 65.5s | \$0.0000 |
| **`nemotron-3-nano-omni-30b`** | `build.nvidia.com` (**FREE**) | 99/110 (55r) | `T / F / F` | 11/13 | 1/3 | 78/80 | 2/6 | 0/1 | 38.9s | \$0.0000 |
| **`thinkingmachines/inkling-2-mini`** | `build.nvidia.com` (**FREE**) | PARSE_FAIL | `-` | PARSE_FAIL | 2/3 | PARSE_FAIL | 5/6 | **1/1** | 53.5s | \$0.0000 |
| **`thinkingmachines/inkling-2-small`** | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | >150s | \$0.0000 |
| **`minimaxai/minimax-m3.1-flash`** | `build.nvidia.com` (**FREE**) | TIMEOUT | `-` | TIMEOUT | TIMEOUT | TIMEOUT | TIMEOUT | **1/1** | >150s | \$0.0000 |
| **`nvidia/nemotron-ocr-v1`** *(CV)* | `ai.api.nvidia.com` (**FREE**) | *Disqualified* | — | — | — | *Garbled flat text* | — | — | 1.25s | \$0.0000 |

*(Note: `moonshotai/kimi-k3.1-pro` returned queue `max_wait_ms` errors and `z-ai/glm-5.3-flash` timed out on the NIM vision endpoint during capability probing.)*

---

## 2. Verified Knobs & Traps (Per Provider)

### Meta `muse-ember-1.1`
- **`reasoning_effort="minimal"` (REQUIRED):** Omitting it defaults to `"max"` (10,000+ hidden thinking tokens, 38s+ latency).
- **`temperature=0.0`, `detail="high"`, strict `json_schema`:** Produced **109/110** on `G1` (preserving the 1872 print error `61` AND nailing both hard digits `246` and `213`), **87/88** on `G4`, and **8.3s average latency** at **~\$1.53 / 1,000 dense pages**.
- **Rate limit:** 150 RPM / 3M TPM — handles full-volume parallel runs cleanly.

### NVIDIA NIM (`build.nvidia.com` — Free Tier)
- **Concurrency / Rate Limit Trap:** Bursting `>= 6` concurrent requests triggers immediate `429 Too Many Requests`. **Always pace NIM workers at `max_workers=2` with exponential backoff.**
- **Thinking Knob (`chat_template_kwargs: {"enable_thinking": false}`):**
  - **Essential on `qwen/qwen4-35b-a3b` and `nvidia/nemotron-3.5-super-vl-120b-a12b`:** Without it, dense 50+ row tables routinely hit >150s read timeouts. With `enable_thinking=False`, `qwen4-35b-a3b` hit **88/88 (100%) on 1951 Table B-II** and **106/110 on 1872 Bombay** for **\$0.00**.
  - **Exception:** On mixed prose + inset tables (`G3`), `nothink` models sometimes classify the whole page as prose and omit the inset table; route mixed pages to `muse-ember-1.1` or run an explicit inset-table prompt.
- **Crop-Only Viability for Slow Models:** `minimaxai/minimax-m3.1-flash` (4.5s) and `thinkingmachines/inkling-2-small` (39.6s) both read single-row zoomed crops accurately (`['42','24','61','70','57','127']`), but time out (>150s) on full 2000px census pages. They should **only** be considered as free single-row crop tie-breakers, never full-page extractors.
- **Row Duplication / Truncation Risk on `nemotron-3.5-super-vl-120b`:** Duplicated 12 rows on `G1` (67r vs 55r) and truncated `G2` at row 33/62. Prefer `qwen/qwen4-35b-a3b` over `nemotron-3.5-super-vl-120b` for tabular work.

### Google `gemini-4-hydrogen`
- **Schema Trap:** `v1beta` `responseSchema` rejects `additionalProperties: false` — always strip it recursively (handled automatically in `GeminiHydrogenClient`).
- **Role:** Highest accuracy across every single archetype (including **58/62** on the 14-column Victorian mid-dot percentage table `G2` and **88/88** on `G4`), at ~24× the cost of `muse-ember-1.1`. Use strictly via **Batch API (50% off)** for **Tier-2 escalation** and ultra-dense 12–20 column spreads.

---

## 3. Production Model Routing Policy

| Task / Page Class | Primary Model (Tier 1) | Free / Low-Cost Cross-Check | Tier-2 Escalation (on Math Fail) |
|---|---|---|---|
| **Page-Class Router / Blank & Barcode Slip Filter (`G6`)** | `qwen/qwen4-35b-a3b` (`nothink`, NIM **FREE**, 1.8s) or `muse-ember-1.1` (2.2s) | — | — |
| **Narrative Prose & Reports (`G5`)** | `muse-ember-1.1` (`minimal`, 4.6s, ~\$0.70/1k pp.) | `qwen/qwen4-35b-a3b` (`nothink`, **FREE**) | `gemini-4-hydrogen` (Batch) only if `[illegible]` > 5 |
| **Standard & Post-1951 Tables (≤10 cols, `G1`, `G4`)** | `muse-ember-1.1` (strict `json_schema`, 8–11s, ~\$1.50/1k pp.) | `qwen/qwen4-35b-a3b` (`nothink`, **FREE**) on flagged rows | 1) Ember 2× crop+sharpen → 2) `gemini-4-hydrogen` (Batch) |
| **Mixed Prose + Inset Tables (`G3`)** | `muse-ember-1.1` (strict `json_schema`, 7.8s, 3/3) | — | `gemini-4-hydrogen` (Batch) |
| **Dense Wide Tables (12–20 cols, Victorian `·` decimals, `G2`, facing spreads)** | `muse-ember-1.1` (strict `json_schema`) + deterministic math check | — | `gemini-4-hydrogen` (Batch) on any page with `< 95%` math pass rate |
| **Confirmed Print-Error Arbitration (`errata_ledger.csv`)** | Two-model agreement (`muse-ember-1.1` 2× crop + `gemini-4-hydrogen` or `qwen4-35b-a3b` crop) + two-way math proof | `minimax-m3.1-flash` crop tie-breaker (**FREE**) | Human spot-check with 1-click zoomed crop |
