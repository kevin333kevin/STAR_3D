# Reproduction without an LLM

The commands below run STAR-3D with the frozen policies and native EDA tools.

All design names accepted by the public interface come from `designs.json` and
match the TeX display names. The internal names and top modules are explicit.
Download the four data archives and extract them into `DATA_ROOT` as described
in [data layout](data.md).

```mermaid
flowchart LR
  A[RTL synthesis and native frontend] --> B[Legalization and clock processing]
  B --> C[Fixed unrouted algorithm input]
  C --> D[Four-policy early search]
  D --> E[Freeze at most eight final candidates]
  E --> F[Detailed routing]
  F --> G[RC extraction and independent STA]
  G --> H[Candidate selection and physical outputs]
```

The baseline and candidate branches share their approved inputs, constraints,
models, and tool identity. Reassignment starts from the fixed unrouted baseline.

## Open3DBench checkpoint entry

```bash
"$PYTHON_BIN" -B scripts/run.py --flow open3dbench --design aes \
  --start checkpoint --workspace "$WORKSPACE" --data-root "$DATA_ROOT" \
  --openroad "$WORKSPACE/Open3DBench/OpenROAD-3D-test/release-tools/openroad" \
  --image star3d/open3dbench:8396d086 --out /absolute/path/to/new/aes-open3dbench
```

This entry binds the saved unrouted fixed B, rebuilds the evaluator manifests,
and evaluates a new baseline before running V180. The algorithm uses four
policies with eight early slots each, followed by at most eight final candidates.

## TaiWei from RTL

```bash
"$PYTHON_BIN" -B scripts/run.py --flow taiwei --design aes \
  --start rtl --workspace "$WORKSPACE" --data-root "$DATA_ROOT" \
  --openroad "$WORKSPACE/TaiWei/TaiWei-pin-3d/cell_reassignment/tools/openroad-cts-sinks" \
  --out /absolute/path/to/new/aes-taiwei
```

The native order is 2D synthesis, floorplan, IO and partition, then 3D view
construction, split, macros, PDN, iterative tier placement, legalization, CTS,
CTS-post, GRT, DRT, extraction, STA and baseline validation. Reassignment begins
at the complete post-CTS handoff, before the first candidate signal GRT.
The budget4 launcher generates fresh features and uses four slots per policy.

Use `--start checkpoint` to bind the archived post-CTS and GRT inputs instead.
This mode loads the saved baseline measurements and their input identities.

The standard launchers enforce their shared 128,000,000,000-byte, no-swap
envelope through systemd user services and cgroup v2. Use a working user
manager for the bounded launchers.
The saved native thread counts, 8 or 16, are retained per design.

## Open3DBench from RTL

```bash
"$PYTHON_BIN" -B scripts/run.py --flow open3dbench --design aes \
  --start rtl --workspace "$WORKSPACE" --data-root "$DATA_ROOT" \
  --openroad "$WORKSPACE/Open3DBench/OpenROAD-3D-test/release-tools/openroad" \
  --image star3d/open3dbench:8396d086 --placer-config /absolute/path/to/placers.json \
  --out /absolute/path/to/new/aes-open3dbench-rtl
```

Copy `configs/placers.example.json` to a local `placers.json` and set each
`argv` to the command used by your installed upstream placer. Arguments remain
separate JSON strings; `{input}`, `{output}`, `{method}`, and `{design}` are
substituted literally. An optional `cwd` sets the tool's working directory.
Set the executable and flags to match the installed upstream placer.
Placer executables are upstream dependencies.

Alternatively, `--placer-driver` accepts an executable adapter with this exact
argument contract:

```text
DRIVER INPUT_PATH OUTPUT_PATH METHOD DESIGN
```

It must invoke the requested original contest placer and write its native text
output to `OUTPUT_PATH`. The method is fixed by the recipe: cadb1051, cadb1021,
cadb0013, or cadb1049. The adapter is the boundary for externally distributed
placer command-line conventions. Executable availability is checked before
synthesis.

The RTL entry synthesizes new logic, exports its 2D IO floorplan, converts that
topology to LoL input, invokes the driver, converts its output to DEF, and then
uses the corrected baseline and V180 backend.
The release Dockerfile provides the pinned Yosys installation. Alternatively,
pass `--yosys-prefix /path/to/installation` containing `bin/yosys` and its
associated data files, built for the container ABI; the prefix is mounted
read-only into the container.

## Fast routed evaluation contract

Both flows use `end_iter=1`, `seed=0`, and `k=0` for fast comparative analysis.

- Open3DBench runs iter0 and iter1 independently from the same fresh GRT state.
  Only iter1 is extracted and used for the final comparison. Original ideal
  clock handling and the approved SDC are retained.
- TaiWei dispatches one DRT for each frozen final candidate, followed by
  extraction and STA. The selected routed output is returned directly.
- DRC values are full native iteration-1 counts.
- Search opportunity counts (8 or 4 per policy) are separate from DRT iterations.

The output has a `baseline` and `algorithm` tree plus `paper_selection.json`
and `paper_selected/`. These files contain the exported candidate identity, measurements, and
physical implementation. `--baseline-only` stops
after baseline preparation. Existing output directories are rejected.
