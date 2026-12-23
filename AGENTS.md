# AGENTS.md — OpenIndica-Census

Welcome! Read these files **before** making architectural decisions, editing prompts/schemas/code, or running paid API calls:

1. **[`INTENT.md`](INTENT.md)** — **Project mission, Data for India (DFI) collaboration brief, non-negotiable archival invariants, and multi-pass verification philosophy** *(read this first so Bhuvan never has to re-explain the vision)*.
2. **[`docs/SESSION_HANDOFF.md`](docs/SESSION_HANDOFF.md)** — Latest verified repository & run state, open priorities, and active numbers.
3. **[`docs/MODEL_ROUTING.md`](docs/MODEL_ROUTING.md)** — Empirical 78-run golden benchmark results, cost/latency tables, and mandatory provider knob settings.
4. **[`docs/LAYOUT_TAXONOMY.md`](docs/LAYOUT_TAXONOMY.md)** & **[`docs/LEARNING_LOG.md`](docs/LEARNING_LOG.md)** — Multi-era layout challenges and verified root-cause fixes.

## Non-Negotiable Working Rules

1. **Cost Discipline & Paid API Gate:**
   - Stage 2 (`uv run oicensus assemble-volume ...` or `--stage2-only`) costs **`$0`**. Always test stitching, reconciliation, geography, and export changes offline in Stage 2 first.
   - Before launching large paid Stage-1 volume extractions, confirm scope and estimated USD cost with Bhuvan.
   - Respect empirically proven model knobs: `muse-ember-1.1` requires `reasoning_effort="minimal"`, `qwen4-max` requires `enable_thinking=False`, `gemini-4-hydrogen` uses `thinkingLevel="low"`, and `gemini-helium` uses `thinkingLevel="low"` (full page) / `thinkingLevel="minimal"` (zoomed crops).
2. **100% Archival Fidelity (Never Modernize, Never Silently Fix Source Typos):**
   - Never alter historical place names, archaic spellings, ditto marks (`,,`), leaders (`..`), or corroborated printer's errors in diplomatic outputs (`csv_diplomatic/`, `volume_full.md`, `pages.jsonl`).
   - Harmonized geography crosswalks, modern state reconstructions, and indicator dictionaries belong in separate tidy/concordance layers linked by ID and scan provenance.
3. **Anti-Goodharting, Evidence-First, Test-First (No Gimmicks, No Reward Hacking):**
   - **When in doubt, always do the hard thing. When in doubt, always do the right thing.**
   - Never reward-hack `math_pass_rate` (never silence checks, widen tolerances to hide errors, force totals, or add page-specific regex gimmicks). Inspect actual page scans/crops, diagnose the true root cause, write a deterministic test first, and verify on held-out pages.
   - Distinguish true zero (`0` / `Nil`), unavailable (`N.A.`), not applicable, straddled/spanned, and physically `[illegible]` cells — never guess unreadable digits.
   - Never prematurely disqualify a candidate model without controlling for provider-specific knobs (verified `0` thinking tokens, output `max_tokens` / band-splitting parity, and image resolution/format limits).
4. **Parallel Segregated `PaddleOCR` Corpus & Zero Repo Sprawl:**
   - Run `PaddleOCR-VL-1.8` across every document and store its secondary verification outputs **neatly segregated under `release/paddle_ocr/`** in multiple formats (`pages.jsonl`, `full_document.md`, `tables_html/`, `tables_csv/`, `paddle_tables.parquet`, and `witness_comparison.parquet`/`.csv`).
   - **Zero sprawl** across docs, tests, scripts, and folders: favor simplicity and robustness over cleverness and brittleness. Log experiments in `docs/LEARNING_LOG.md` (no standalone report `.md` files), keep `eval/` unified, keep `tests/` clean and modular, and run `uv run pytest && uv run ruff check src tests eval scripts` before claiming completion.
