# Project Intent — OpenIndica-Census & Data for India Collaboration

*Durable mission, archival philosophy, domain challenges, and collaboration brief for building a scholarly-grade historical Indian Census digitization and validation system. Read this first before designing features, prompts, schemas, or fixes.*

---

## 1. Why This Exists (Core Mission)

The Census of India (conducted decennially from **1871–72** onward across colonial provinces, princely states, and post-independence states, union territories, districts, tehsils/talukas, towns, and villages) is one of the richest quantitative and social archives in human history. Yet most pre-1991 volumes remain trapped inside massive, degraded, multi-hundred-page scan PDFs and microfilms.

Our mission in **OpenIndica-Census** is to build a **thoughtful, intelligently architected, battle-tested digitization and mathematical validation system** that converts historical Indian Census publications across **every era and complexity level (1871–72 through 1981+)** into a **verified, provenance-linked, multi-format open corpus** that academics, economists, demographers, historians, policy researchers, and journalists can trust without reservation.

Because census data is **numerical data at massive scale**, "mostly right OCR" is useless: a single dropped digit, shifted column, silently modernized place name, or broken multi-page table stitch corrupts downstream research. Every design choice in this repository optimizes for **archival fidelity, deterministic mathematical truth, explicit uncertainty flagging, and cost-effective scale**.

---

## 2. Collaboration Context: Data for India (DFI)

This pipeline is being built in active collaboration with the **Data for India (DFI)** team to power comparable long-run historical Census datasets and stress-test outputs on real research workflows.

### 2.1 What DFI Has Already Built
- DFI's pre-1991 Census work has focused on digitising, cleaning, and harmonising the **Primary Census Abstract (PCA)** for **1971 and 1981** (state-level compilation largely complete, except Assam in 1981, where the census could not be held).
- Core target series: comparable time series for **population, literacy, Scheduled Caste (SC), and Scheduled Tribe (ST)** populations disaggregated by **Sector (`Total / Rural / Urban`) × Gender (`Persons / Males / Females`)** combinations, extending further to workers and industrial categories.

### 2.2 Authoritative Upstream Sources Identified by DFI
1. **Census of India Digital Library** (`censusindia.gov.in`) — primary official repository of historical Census PDFs (especially post-independence 1951–1981 volumes), complementing Internet Archive / DLI / holding-library scans (`1871–1951`).
2. **1961 – Final Population Totals** — contains the **1961 Union Primary Census Abstract** (DFI's recommended immediate starting point to extend their 1971/1981 series backward).
3. **1971 – Primary Census Abstract** & **1981 – Primary Census Abstract** — state- and district-level demographic and economic indicators (also valuable as a cross-validation benchmark against DFI's compiled state-level figures).
4. **District Census Handbooks (DCHBs)** — historical administrative composition plus tehsil/taluka-, town-, and village-level figures required whenever districts split across state boundaries.
5. **Census Administrative Atlases** — historical administrative maps and boundary shifts.
6. **India Code & Official Gazettes** (*Gazette of India* and State Gazettes) — primary legislation and notifications governing territorial transfers (e.g., *Punjab Reorganisation Act, 1966*).
7. **Census A-02: Decadal Variation in Population since 1901** — retrospective population totals adjusted to 2011 boundaries (a key external validation benchmark).

### 2.3 The Three Core Challenges Beyond Raw OCR (From DFI's Brief)

1. **Harmonising State, District, and Sub-District Boundaries Across Time**
   - Administrative boundaries shifted dramatically across Censuses (e.g., Bihar → Bihar + Jharkhand; Madhya Pradesh → MP + Chhattisgarh; Uttar Pradesh → UP + Uttarakhand; Andhra Pradesh → AP + Telangana; Punjab 1961 → Punjab + Haryana + Chandigarh + parts of Himachal Pradesh; repeated Northeast reorganisations out of Assam).
   - Whole-district transfers can be reconstructed from district-level tables, **but divided districts require tehsil- or village-level extraction from District Census Handbooks** (for example, under the *Punjab Reorganisation Act, 1966*, **Jind and Narwana tehsils** of erstwhile **Sangrur district** moved to Haryana while the rest remained in Punjab — requiring tehsil-level reassignment across population, literacy, workers, SC/ST, and all other indicators).
   - **Public-good goal:** Build a **source-backed historical geographical concordance** linking states/provinces, districts/collectorates, tehsils/talukas, towns, and villages across successive Censuses — recording splits, mergers, renamings, and transfers alongside their legislative/gazette/atlas sources, while never altering the original historical text.

2. **Changes in Definitions and Classifications Across Census Years**
   - Identically named columns often measure different concepts across decades:
     - **Workers:** Shifts in economic activity definitions; introduction of *Main* vs. *Marginal* workers in 1981 (vs. 1961/1971 industrial categories I–IX, or 1951 self-supporting / earning dependants / non-earning dependants).
     - **Literacy:** Shifting age cutoffs (e.g., `0–4` vs. `0–6` excluded) and rate denominators.
     - **Scheduled Castes & Scheduled Tribes:** Changes in notified lists and geographical scheduling.
     - **Rural & Urban Population:** Reclassification of settlements and municipal boundary expansions.
     - **Industrial Categories & Households:** Re-grouping of economic activities and changing household/institutional enumeration rules.
     - **Geographical Area:** Unit shifts across `Sq. Miles`, `km²`, and colonial `A. G. A.` (Acres–Guntas–Annas).
   - **Implication:** Numerical tables **cannot** be divorced from prose. The pipeline must extract and link **flyleaf notes, methodological prefaces, indicator definitions, headnotes, and cell/table footnotes** alongside every table so scholars have a **historical dictionary of Census indicators with comparability notes**.

3. **Standardisation, Multi-Page Stitching, and Mathematical Validation**
   - Tables span multiple pages — **facing verso/recto horizontal spreads** and **multi-page vertical continuations, often without repeated column headings**.
   - Deeply nested multi-level and merged/straddled column headers.
   - Historical spelling variations and alternative names of geographical units (which must be preserved verbatim, never silently modernized by an LLM).
   - Strict semantic distinction between **true zero (`0` / `—` / `Nil`)**, **missing / unavailable (`N.A.`)**, **not applicable / structural blank**, **straddled / unsexed cells**, and **physically illegible scan damage (`[illegible]`)**.
   - Deterministic verification of published totals against constituent figures (`Male + Female == Total`, `Rural + Urban == Total`, category splits, `Tehsils -> District -> State -> Union` rollups, percentage/rate cross-checks) with cell-level links back to source publication, table, page, and scan crop.

---

## 3. Non-Negotiable Architectural Invariants

Inherited from Project Akshara (~200 digitized archival books), Paper Lanterns, and OpenIndica, adapted specifically for quantitative census corpora:

1. **100% Archival Fidelity in the Diplomatic Layer (Never Modernize, Never Silently Repair):**
   - Preserve exact historical place names (*Kurrachee*, *Broach*, *Poona*, *Nipáli*), archaic spellings, diacritics, Victorian mid-dots (`4·88`), ditto marks (`,,`, `do.`), nil leaders (`..`, `—`), currency/area notation (`Rs. a. p.`, `A. G. A.`), prose, headnotes, marginalia, and footnotes **verbatim**.
   - **Never silently overwrite a historical printer's error.** If the 1872 or 1961 typesetter printed `61` where the arithmetic sum is `66`, the Diplomatic layer keeps `61`, `errata_ledger.csv` records both `61` and `66` with zoomed multi-witness crop proof, and downstream tidy/analytical layers expose explicit provenance flags so researchers can choose wisely.
   - **Strict Layer Separation:**
     - *Layer A — Archival / Diplomatic:* Complete verbatim book (`volume_full.md`, `volume_reader.html`, `pages.jsonl`, `csv_diplomatic/*.csv`).
     - *Layer B — Validated Tidy Analytical Corpus:* Ditto-expanded, unit-parsed, mathematically audited cells (`volume_tidy.parquet`, `csv_tidy/*.tidy.csv`, `volume.duckdb`, `volume.sqlite`, `volume_tidy.dta`, `volume_tables.xlsx`).
     - *Layer C — Harmonized Cross-Era & Geographical Concordance Layer:* Canonical geographic crosswalks, boundary-reconstructed aggregations (e.g., 1961 districts/tehsils mapped to post-1966 or 2011 state boundaries), and cross-decade indicator comparability dictionaries — sitting *on top* of Layers A & B without mutating them.

2. **Parallel Segregated `PaddleOCR` Verification Corpus (`release/paddle_ocr/`):**
   - Every document is also extracted end-to-end with `PaddleOCR-VL-1.8` as an **independent secondary corpus for verification**.
   - Its outputs MUST be **cleanly segregated in their own dedicated `release/paddle_ocr/` directory** (never mixed loosely with primary VLM tables) and emitted in **multiple standalone formats**:
     - `pages.jsonl` (per-page layout `block_bbox`, `image_sha256`, `printed_page`, `markdown_text`, raw blocks)
     - `full_document.md` (complete standalone Markdown reading edition from PaddleOCR)
     - `tables_html/`, `tables_csv/`, and `paddle_tables.parquet` (all PaddleOCR-extracted tables in HTML, CSV, and Parquet)
     - `witness_comparison.parquet` / `.csv` (structured cell-level agreement & disagreement ledger comparing primary extraction vs. PaddleOCR witness).

3. **Hybrid Intelligence Over Fragile Regex-Only Heuristics:**
   - Across 110+ years of Indian Census printing (1872 Victorian broadsheets → 1901–1931 Imperial Tables → 1951 bi-tonal DLI scans → 1961–1981 dense PCAs and DCHBs), brittle regexes and fixed layout assumptions inevitably break.
   - Conversely, unguarded LLMs hallucinate digits, drop rows, or normalize historical names.
   - **Our architecture pairs both:** Vision-Language Models + independent layout/OCR witnesses handle visual perception and structural reading, while **deterministic Python solvers and algebraic validators** act as an uncompromising mathematical referee that triggers targeted re-reads whenever equations fail.

4. **Cost-Disciplined Tiered Model Routing & Fair Knob Audits:**
   - Census corpora span hundreds of thousands of pages; digitizing every page with a frontier model is wasteful when cheap models read 85–98% of cells cleanly.
   - **Tier 0 / `$0` Parallel Corpus, Witness & Layout:** `PaddleOCR-VL-1.8` (full parallel extraction stored in `release/paddle_ocr/` + pixel `block_bbox` table detection + independent digit witness).
   - **Tier 1 Bulk Workhorse:** Low-cost, fast VLMs — currently Meta `muse-ember-1.1` (`reasoning_effort="minimal"`, `temperature=0.0`, strict JSON schema, ~$0.0015–$0.009/page) enhanced with header-stitched band-splitting, 2D superheader-snapped column-row tiling, and `_w3000` gutter/row crops; complemented where proven by free/cheap VLMs.
   - **Tier 2 Surgical Escalation & Independent Witness:** Higher-capability models (`gemini-helium`, `gemini-4-hydrogen`, `qwen4-max` with `enable_thinking=False`, or other benchmarked models) — invoked **strictly** on localized failing crops, hard dense pages failing Tier-1 math thresholds, or Stage-B zoomed errata corroboration.
   - **Fair Knob-Controlled Evaluation (Never Prematurely Disqualify a Model):** Before writing off any candidate model (e.g., `deepseek-flash`, Qwen Flash/Max variants, NIM `minimax-m3.1-flash`, `inkling-2`, `qwen4-35b-a3b`, `glm`, Gemini Flash/Helium, Claude Sonnet), verify its **provider-specific knobs** under controlled parity:
     1. *Actual thinking/reasoning disablement* (verify `reasoning_tokens == 0` / `reasoning_chars == 0`; don't assume a Qwen `chat_template_kwargs` flag turns off reasoning on non-Qwen endpoints).
     2. *Output token ceiling & band-splitting parity* (a 27-column × 60-row JSON table exceeds `12k` tokens un-split; compare models under equal band/tile budgets).
     3. *Image resolution, format, and size limits* (WebP vs. JPEG, pixel caps, header-stitched bands).

5. **Multi-Pass Verification & Zero Silent Failures:**
   - Every statistical table undergoes multi-pass validation:
     1. Schema & structural coercion audit (row width, printed column continuity, printed page continuity, facing-spread & vertical continuation alignment).
     2. Intra-table horizontal & vertical mathematical reconciliation (`M + F == Total` / `P == M + F`, `Total == Rural + Urban`, category/religion/literacy/worker splits, `100%` distributions, `Rs. a. p.`, `A. G. A.`, hierarchical `Village/Tehsil -> District -> State -> Union` subtotals and grand totals).
     3. `$0` witness cross-check & zoomed high-res crop healing on failing equations.
     4. Cross-table & external benchmark reconciliation (e.g., `Counts <-> Percentages`, `District Tables <-> Union/State PCA`, `Census A-02` decadal totals).
   - Every cell receives an explicit verification status (`verified_exact`, `extraction_error_healed`, `confirmed_source_print_error`, `flagged_discrepancy`, `illegible`, or `unchecked`). Nothing is ever silently passed when unverified.

6. **Actionable Human Verification Packet & Cleanly Organized Data Store:**
   - When degraded scans, spine gutters, ink blots, or genuine historical typos prevent 100% automated closure, the pipeline produces a **human-actionable verification report** (`verification_report.html` + `errata_ledger.csv` + zoomed `crops/`): telling a human reviewer *exactly* which cell/row to inspect, *why* it was flagged (gutter clip, spread row-count mismatch, suspected source typo, unresolved sum delta), what the printed vs. expected value is, and providing a zoomed crop + 1-click source page link.
   - Every volume ships as a complete, self-contained scholarly bundle:
     - **Full Document as-is:** `volume_full.md` (complete Markdown edition with prose + inline tables + footnotes), `volume_narrative.md`, and `volume_reader.html`.
     - **Tabular & Quantitative Formats:** `csv_diplomatic/*.csv`, `csv_tidy/*.tidy.csv`, `parquet/*.parquet`, `volume_tidy.parquet`, `volume.duckdb`, `volume.sqlite` (with FTS5), Stata `volume_tidy.dta` (extended missing codes), and styled `volume_tables.xlsx`.
     - ** Provenance, Definitions & Concordance:** `volume_metadata.json`, `pages.jsonl`, `paddle_ocr.jsonl`, `geography_entities.csv` (+ concordance hooks), indicator definitions/notes, Frictionless `datapackage.json`, MLCommons `croissant.json`, `ddi_codebook.xml`, `CITATION.cff`, `citation.bib`, `QA_REPORT.json`, and `MANIFEST.sha256`.

---

## 4. Engineering Method: Anti-Goodharting, Evidence-First, Zero Sprawl

1. **No Goodharting, No Reward Hacking, No Hill-Climbing, No Gimmicks:**
   - **When in doubt, always do the hard thing. When in doubt, always do the right thing.**
   - Never inflate `math_pass_rate` by silencing checks, widening tolerances, dropping difficult rows, or blindly forcing numbers to balance. An honest `flagged_discrepancy` backed by a scan crop is infinitely more valuable to Data for India researchers than a fabricated `100%` pass rate.
   - Never apply single-page regex patches or ad-hoc heuristics to make one benchmark page pass ("hill-climbing"). Fix structural root causes simply and generally, and verify against actual page scans on both tuning and held-out pages.
2. **Evidence-First, Test-First, Then Applied:**
   - Inspect actual page scans, high-DPI crops, and raw extractions first. Write a clear, deterministic failing/regression test for the root cause, implement the simplest robust fix, and verify against the real corpus.
3. **Two-Stage Cost Separation (`Stage 1` vs. `$0 Stage 2`):**
   - Never burn API credits iterating on stitching, unit parsing, reconciliation rules, or data store exports. `Stage 1` caches immutable raw VLM payloads, crops, and PaddleOCR sidecars; `Stage 2` (`oicensus assemble-volume` / `--stage2-only`) is 100% deterministic, offline, and `$0`.
4. **Simplicity, Robustness, and Zero Sprawl:**
   - Prefer simple, composable data structures and clean architecture over clever, brittle heuristics.
   - **Zero document sprawl:** Keep documentation limited to the canonical files (`README.md`, `INTENT.md`, `AGENTS.md`, `docs/MODEL_ROUTING.md`, `docs/LAYOUT_TAXONOMY.md`, `docs/LEARNING_LOG.md`, `docs/SESSION_HANDOFF.md`). Log all experiments concisely in `docs/LEARNING_LOG.md` rather than spawning one-off `.md` reports.
   - **Zero test & script sprawl:** Maintain a cohesive, well-structured `tests/` suite and a single unified evaluation harness under `eval/` — never litter the repo with throwaway debug scripts.
   - **Zero folder sprawl:** Keep inputs, Stage-1 caches, primary data-store outputs, segregated `paddle_ocr/` secondary outputs, verification packets, and metadata cleanly organized and predictable across every volume.
