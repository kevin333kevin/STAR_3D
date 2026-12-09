# Data layout and archive installation

Extract the four archives into one data root. They contain the 12 Open3DBench
and 42 TaiWei cases listed in `designs.json`.

```text
DATA_ROOT/
  open3dbench/<table-design>/
    inputs/          RTL, constraints, placement inputs, model snapshots
    checkpoint/      Unrouted fixed B and approved SDC
    baseline_opt/    final.v, final.def, final.odb, final.sdc, final.spef, ppa.json
    ours/            Selected physical outputs and candidate input
    candidates/      Descriptors, migration sets, portfolio, final metrics
  taiwei/<table-design>/
    inputs/          RTL, headers, constraints, configurations, model snapshots
    checkpoint/      B_postcts, B_grt, environment template
    baseline_opt/    Final physical files and ppa.json
    ours/            Selected final physical files and ppa.json
    candidates/      Descriptors, migration sets, portfolio, final metrics
```

The input archives contain `inputs/` and `checkpoint/`. The result archives
contain `baseline_opt/`, `ours/`, and `candidates/`. Archive SHA-256 values are
in `release.json`; extracted file sizes and hashes are in
the Zenodo `FILES.json` file list.

## Metrics and candidate identities

PPA summaries contain timing in ns, power in W, physical area in square
micrometers, and full iteration-1 DRC counts. Candidate records preserve status,
physical/timing checks, native-call counts, and selection identities. Reused
final states include their source identities and hashes.

`ours/migrations.json` records instance names and source/target masters for
actual cross-tier changes. The 54 cases contain 978 changes in total.
Final outputs include routed ODB, DEF, Verilog, SDC, SPEF, and PPA summaries.

## Extraction

Use `scripts/data.py` to verify each archive and extract it into `DATA_ROOT`.
The extractor verifies the archive checksum and streams decompression.

Download `FILES.json` alongside the archives. After extraction:

```bash
"$PYTHON_BIN" -B scripts/verify_release.py --data-root "$DATA_ROOT" --data-manifest /downloads/FILES.json
```

