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
6. **Nil/zero leaders (`......`, `..`, `—`, `-`)** — must map to `null` / `0` cleanly in math checks without tripping numeric parsing.
7. **Ink blots & bi-tonal DLI thresholding** (`1872 n0497` Akalkote Total Females col 7) — must be marked `[illegible]` or flagged by arithmetic reconciliation, never silently guessed.

## 3. Built-in Mathematical Ground Truths

- **Horizontal sex identity:** `Males + Females == Total` (`1872 n0321`)
- **Horizontal economic-status identity:** `Total Males == Self-supporting Males + Earning dependants Males` (`1951 n0120`)
- **Horizontal percentage identity:** `sum(age_bracket_percentages) == 100.00 ± 0.10` (`1872 n0497`)
- **Vertical group & grand total sums:** `sum(child_rows) == Total_row` (`1872 n0321`, `1891 n0153`, `1951 n0120`)
