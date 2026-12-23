# Session Handoff — OpenIndica-Census

**Repository:** `/home/bebhuvan/Documents/OpenIndica-Census`  
**Mission & Collaboration Brief:** Read **[`INTENT.md`](../INTENT.md)** and **[`AGENTS.md`](../AGENTS.md)** first (permanent vision, anti-Goodharting engineering laws, and **Data for India (DFI)** collaboration brief).

---

## 1. Current Verified State (2026-12-23)
- **Code & Test Hygiene (Zero Sprawl):**
  - `uv run ruff check src tests eval scripts` clean (`0` errors); `uv run pytest` passes **`26/26` tests**.
  - Canonical 7-doc structure (`README.md`, `INTENT.md`, `AGENTS.md`, `docs/MODEL_ROUTING.md`, `docs/LAYOUT_TAXONOMY.md`, `docs/LEARNING_LOG.md`, `docs/SESSION_HANDOFF.md`) and single unified benchmark CLI (`eval/benchmark.py`).
- **Re-assembled 766-Page 1872 Bombay Census Part III Data Store (`data/bombay_1872_part3/release/`):**
  - **766/766 pages** processed (`$7.1551` Stage-1 spend; `$0.00` Stage-2 re-assembly).
  - **328 assembled tables** (13 additional alternating-sex facing spreads paired cleanly; spine-straddling superheaders repaired).
  - **Overall math pass rate:** **`85.96%`** (`87,729` passed / `14,326` failed — up from `82.36%` / `18,171` failed; `-3,845` failures eliminated via first-principles structural fixes + `48` anti-Goodhart 2D orthogonal `PaddleOCR-VL-1.8` witness heals, `7/7` scan-verified at `100%` precision).
  - **Segregated Secondary Verification Corpus (`release/paddle_ocr/`):** `pages.jsonl` (`766` pp.), `full_document.md`, `925` HTML & CSV table blocks (`tables_html/`, `tables_csv/`), `paddle_tables.parquet` (`408,806` cells), and `witness_comparison.parquet`/`.csv` (`640,647` cells cross-compared, `86.72%` comparable agreement; loaded into `volume.duckdb` & `volume.sqlite`).
  - **Actionable Human Verification & Definitions:** Uncapped `verification_queue.csv` (`16,554` items with concrete `verification_instruction`), `verification_report.html`, and `indicator_definitions.jsonl` (`387` prose/flyleaf/footnote entries).
  - **Integrity:** `MANIFEST.sha256` verified **`11,201 / 11,201` files OK** (`0` mismatches).
- **Multi-Era & DFI Post-Independence Readiness (`1951–1981+` PCAs & DCHBs):**
  - JBIG2-aware local PDF ingestion (`src/openindica_census/pdf_client.py`, `--pdf` on `extract-volume` & `run-volume`, verified on Census of India Digital Library `52737_1951_APP.pdf`).
  - `(Persons, Males, Females)` (`P = M + F`) + stacked `Total = Rural + Urban` (`T/R/U`) reconciliation + headerless multi-page vertical continuation propagation + 4-way missingness (`.a` nil, `.b` illegible, `.c` straddled, `.d` unavailable `N.A.`, `.e` not applicable).
- **Model Routing (`--backup flash|qwen-flash|helium|hydrogen|qwen|none`, `$0.9813` 12-config knob audit):**
  - Tier-0 parallel secondary corpus & 2D witness: `PaddleOCR-VL-1.8` (`$0`).
  - Tier-1 bulk workhorse: `muse-ember-1.1` (`minimal`, `1x` + `2x` band-split / 2D tiling, `$0.0092–$0.0129` / 6 golden pp.).
  - Tier-2 surgical escalation & Stage-B errata witness: `gemini-3.8-flash` (`--backup flash`, `0` thoughts, `109/110` G1, `88/88` G4, half Hydrogen's cost), `qwen3.8-flash` (`--backup qwen-flash`, `vl_high_resolution_images=True`, `$0.0128–$0.0225` / 6 pp.), `gemini-helium` (`--backup helium`), `gemini-4-hydrogen` (`--backup hydrogen`), or `qwen4-max` (`--backup qwen`, `59/62` G2).
  - Fairly retired for dense tables after verifying `thinking={"type":"disabled"}` (`0` thoughts, `0` truncations): `deepseek-flash` (`G2: 29–50%`, `G4: 85–94%`).

## 2. Mandate for the Incoming Session: Fresh-Eyes Audit From Scratch → Modern Census Samples

> **Anti-Confirmation-Bias Rule for the incoming agent:** Do **not** take Section 1's claims at face value. Audit the repository, code, tests, and `data/bombay_1872_part3/release/` data store **from scratch with skeptical fresh eyes** against actual scans before running new paid extractions.

1. **Phase A (`$0`) — Independent Fresh-Eyes Audit From Scratch:**
   - Read [`INTENT.md`](../INTENT.md), [`AGENTS.md`](../AGENTS.md), and every module under `src/openindica_census/`, `prompts/`, `schemas/`, `tests/`, and `eval/benchmark.py`.
   - Independently audit `data/bombay_1872_part3/release/` (`volume.duckdb`, `volume.sqlite`, `volume_tidy.parquet`, `volume_tidy.dta`, `volume_full.md`, `volume_reader.html`, `verification_queue.csv`, `verification_report.html`, `indicator_definitions.jsonl`, and segregated `release/paddle_ocr/`) against actual page scans in `data/bombay_1872_part3/scans/`.
   - Specifically hunt for silent failure modes, Goodharting risks, schema/provenance gaps, rotated-page (`90°` landscape broadsheet) blind spots in `pdf_client.py` / `paddle_client.py`, non-additive `Location Code` columns, or row-alignment drift on label-less spreads. Fix any confirmed root causes test-first (`$0`).
2. **Phase B (Capped Live Runs) — Modern / Post-Independence Census Samples (`1951–1981` PCAs & DCHBs):**
   - Run controlled 15–30 page live samples on modern post-independence Census PDFs (e.g., **1961 Primary Census Abstract**, **1971 / 1981 PCA** cross-checked against Data for India's compiled state totals, **District Census Handbooks**, and/or local post-independence PDFs such as `~/Downloads/52737_1951_APP.pdf`) via `uv run oicensus run-volume <doc_id> --pdf <path.pdf> --start <S> --end <E> --backup flash -o data/<out_dir> -w 4`.
   - Visually verify extracted cells, `Persons = Males + Females`, `Total = Rural + Urban`, multi-page continuations, JBIG2 warnings, and segregated `release/paddle_ocr/` outputs against the source PDF pages before scaling to full volumes.
