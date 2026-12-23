# Historical Census of India — Empirical Layout & Defect Taxonomy

Derived directly from visual inspection of multi-era official scans (`1872`, `1881`, `1891`, `1941`, `1951`) stored in `data/canary_scans/`.

## 1. Page Classes (Router Targets)

Every scanned page must be classified into one of these classes before table extraction:

| Class | Empirical Example | Pipeline Action |
|---|---|---|
| `statistical_table_single` | `1951_vol1_pt2b_dli/n0120.jpg` | Strict JSON table extraction + math reconciliation |
| `statistical_table_spread_verso` | `1872_bombay_oxford/n0321.jpg` | Extract + pair with facing `n+1` recto before full horizontal math |
| `statistical_table_spread_recto` | `1872_bombay_oxford/n0322.jpg` | Extract + stitch onto preceding `n-1` verso row keys |
| `prose_with_inset_table` | `1891_general_report_cornell/n0153.jpg` | Extract prose (with margin notes) AND structured inset table separately |
| `prose_only` | `1872_bengal_dli/n0165.jpg`, `1881_british_india_wbsl/n0150.jpg` | Fast Tier-1 prose extraction (preserving footnotes & margin side-notes) |
| `blank_or_library_slip` | `1941_vol1_dli/n0165.jpg` (`UNIVERSAL LIBRARY OU_172586`) | Skip extraction; log in manifest |
| `front_matter_toc_or_map` | Title pages, TOCs, fold-out maps | Metadata/index capture or archival image link |

## 2. Structural & Typographic Challenges Observed

1. **Multi-level hierarchical column headers + explicit column indices** (`1872 n0497`: `HINDOOS. > PERCENTAGE ON TOTAL HINDOO POPULATION. > Above 1 and not exceeding 6 years. (col 3)`).
2. **Rotated 90° vertical headers and vertical row-group labels** (`1872 n0321`: `Males.`, `Females.`, `Total.` and `KURRACHEE.`).
3. **Hierarchical row grouping via curly braces `{` or bold/indented parent rows** (`1872 n0321` Taluka braces; `1951 n0120` bold State rows summing indented Natural Divisions).
4. **Victorian raised mid-dot decimals** (`4·88`, `14·96` in `1872 n0497`) — must normalize `·` → `.` in the numeric parser while preserving verbatim in the Diplomatic layer.
5. **Ditto marks (`,,`, `"`, `do.`)** (`1891 n0153`: `,, Múrmi` inheriting `Nipáli`). Must stay verbatim in Diplomatic CSV and expand in Tidy CSV.
6. **Nil/zero leaders vs. semantic missingness** — Nil/zero (`......`, `..`, `—`, `-`, `Nil`) normalized to `0.0` / `is_nil=True` (`.a` in Stata `.dta`); unavailable (`N.A.`, `.d` in Stata) and not applicable (`N.App.`, `.e` in Stata) kept distinct from physical `[illegible]` (`.b`) and straddled placeholders (`.c`), while all raw text is preserved verbatim in Diplomatic CSV.
7. **Ink blots, tight spine edges & trimmed margins** (`1872 n0344` col 29, `n0350` col 29, `n0497`) — retried on native `_w3000` crops; unrecoverable physical losses remain `[illegible]` (`.b` in Stata), never guessed.
8. **Sterling Colonial Currency (`Rs. a. p.`)** (`1872 n0318`, `n0320`, `n0324` municipal receipts/expenditure: `12,487 12 6`) — converted to exact Rupee rationals (`1 Rupee = 16 Annas = 192 Pies`) before vertical summation.
9. **Straddled / Unsexed Pairs & Sex-Stratified Totals** (`1872 n0329`, `n0330`, `n0333`, `n0137`) — encoded cleanly with `[unsexed]`/`[spanned]` tags (`is_straddled=True`, `.c` in Stata) and audited via spanned sums (`_detect_straddled_spans_for_group`), `[Males, Females, Total]` 3-row blocks, `Approximate Sexual` splits, and `Total Males / Total Females / Grand Total` blocks.
10. **Multi-Block Section Resets, Spine-Straddling Superheaders & Headerless Continuations** (`1872 n0051`, `n0135–136`, `1961–1981 PCAs`) — subtotal accumulators reset per `total` block (including unlabelled 2-row `Total.. { [Males], [Females] } -> Grand Total` collectorate blocks); spine-straddling superheaders (`Buddhist.`, `Others.`) are repaired across verso/recto gutters; headerless multi-page continuation pages inherit active column schemas; and local PDFs are audited for 1-bit `/JBIG2Decode` lossy symbol-swap risk.

## 3. Built-in Mathematical Ground Truths

- **Horizontal sex & currency/area identity:** `Males + Females == Total`, `(Persons, Males, Females)` (`P == M + F`), `Rs. a. p.` currency sums, and `A. G. A.` land-area sums
- **Stacked & horizontal sector identity (1951–1981+ PCAs):** `Total == Rural + Urban` (`T/R/U` 3-row blocks + sector-preserving district/state rollups)
- **Horizontal economic-status identity:** `Total Males == Self-supporting Males + Earning dependants Males` (`1951 n0120`)
- **Horizontal percentage identity:** `sum(age_bracket_percentages) == 100.00 ± 0.10` (`1872 n0347–n0350`, skipped if subset groups incomplete)
- **Horizontal cross-religion & literacy identity:** `Hindoos + Mahomedans + Buddhists + Christians + Others == Total All Religions` (`1872 II.A`, `III.A`, guarded against partial subsets)
- **Vertical block, sex-stratified, and grand total sums:** `sum(child_rows) == subtotal / total / grand_total`
- **Cross-table algebraic & pagination checks:** `II.A (counts) <-> II.B (%)` (`diff <= 0.05 pp`), `III.A (literacy counts) <-> III.B (%)`, and `check_printed_page_continuity` (`printed_col_num` + `printed_page_number` continuity)
