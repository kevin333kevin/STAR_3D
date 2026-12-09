# Results

`results/ppa.csv` and `results/ppa.json` contain the 54 flow/design cases in
`results/result_table_revised_v3.tex`, with Baseline_opt and STAR-3D timing,
power, area, DRC, policy, and candidate identity.

| Quantity | Unit |
| --- | --- |
| Setup and hold timing | ns |
| Power | W |
| Physical cell area | square micrometers |
| DRC | Native iteration-1 count |
| Timing gain and physical reduction | percent |

Timing gain is `100 * (X_ours - X_baseline) / abs(X_baseline)` for negative
baseline WNS or TNS. Power, area, and DRC reduction is
`100 * (X_baseline - X_ours) / X_baseline`. Positive values indicate timing
improvement or physical reduction. JSON and CSV retain the available numeric
precision; TeX provides the displayed values.

## Candidate records

`results/candidates.json` contains candidate status, physical/timing checks,
measurements, native-call counts, and selection fields. Dataset files under
`candidates/` contain the corresponding descriptions, migration sets, and
portfolio metadata. `ours/migrations.json` records actual cross-tier master
changes. `results/artifact-inventory.csv` lists file counts and sizes by case.

The selection records include `original_selected`, `table_selected`, and
`selection_origin`. Runtime outputs include `paper_selection.json` and
`paper_selected/`, which identify the exported result and its physical files.

## Verification

```bash
"$PYTHON_BIN" -B scripts/verify_release.py
"$PYTHON_BIN" -B scripts/verify_selection.py
```

Use these commands to check result-table coverage, source checksums, and
candidate selection.
