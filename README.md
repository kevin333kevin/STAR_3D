# STAR-3D

Cell reassignment algorithms, flow integrations, and datasets for 12
Open3DBench and 42 TaiWei cases. Results are provided in
`results/result_table_revised_v3.tex`.

GitHub contains the algorithm code, tool patches, configurations, scripts,
documentation, development prompt, and compact result summaries. All design
inputs and physical implementation results are hosted on Zenodo, including
RTL, SDC, pre-reassignment checkpoints, Baseline_opt outputs, STAR-3D outputs,
and the final candidate sets.

| Resource | Address |
| --- | --- |
| STAR-3D Paper Url | https://arxiv.org/abs/2612.23895 |
| STAR-3D GitHub repository | https://github.com/kevin333kevin/STAR_3D |
| STAR-3D Zenodo data | [Download dataset](https://zenodo.org/records/24978724?preview=1&token=eyJhbGciOiJIUzUxMiJ9.eyJpZCI6ImU1MTUyY2MzLTllMjAtNDI3ZS1hODBkLTU1N2RlYjg1ZjZkMiIsImRhdGEiOnt9LCJyYW5kb20iOiJmZGNlOGFlYTdiZTE0YWY5ODUyNmZkYzhiOTY0NmU4NCJ9.pSUbBaveXfupDpLE5OO4U4njVv9iflCIiA1EmZwzBeF5X4kT5_mCmudvbzvkeJuNSfUVYqzUfoVZ5oDGfflAaQ) |

Upstream download URLs and revisions are specified in `upstream.lock.json`.

## Contents

- Open3DBench V180 (`v1.8.0-dev`) and TaiWei budget4
  (`V003_fast_v5_budget4_v1`) source overlays.
- Prerequisite tool fixes, build scripts, exact upstream commits, and per-design
  configuration files. Complete upstream tools are downloaded separately.
- PPA measurements and final-candidate selection summaries.
- [Prompt for discovering a cell reassignment algorithm](prompts/README.md).

The four Zenodo archives total approximately **7.44 GB** compressed. Extracting
all four into one data directory produces approximately **41.62 GB
(38.76 GiB)** of files. Keeping both the archives and extracted files requires
approximately **49.05 GB (45.68 GiB)**.

STAR-3D uses four policies: joint partition (J), paired
interaction (I), endpoint coloring (C), and native repair (R).

| Flow | Early slots per policy | Total early slots | Final candidate cap |
| --- | ---: | ---: | ---: |
| Open3DBench V180 | 8 | 32 | 8 |
| TaiWei budget4 | 4 | 16 | 8 |

Each dispatched proposal consumes one slot. The final candidate set is fixed
before detailed routing; the selected routed output is returned directly.

## Setup

Use Linux, CPython 3.9, a C++17 compiler, NumPy 1.26.4, and SciPy 1.13.1.
Open3DBench requires Docker. The default TaiWei launchers require a functioning
systemd user manager and cgroup v2 for their bounded execution envelope.

```bash
export RELEASE=/absolute/path/to/STAR-3D
export WORKSPACE=/absolute/path/to/new/workspace
export DATA_ROOT=/absolute/path/to/extracted/data
export PYTHON_BIN=/absolute/path/to/python3.9
cd "$RELEASE"
"$PYTHON_BIN" -m pip install -r requirements-test.txt
"$PYTHON_BIN" -B scripts/verify_release.py
```

Download the archives named in `release.json` and the dataset file list
`FILES.json` from Zenodo.
Verify and extract each archive into the same `DATA_ROOT`:

```bash
"$PYTHON_BIN" -B scripts/data.py --archive /downloads/star3d-open3dbench-inputs-v1.tar.zst --out "$DATA_ROOT"
"$PYTHON_BIN" -B scripts/data.py --archive /downloads/star3d-open3dbench-results-v1.tar.zst --out "$DATA_ROOT"
"$PYTHON_BIN" -B scripts/data.py --archive /downloads/star3d-taiwei-inputs-v1.tar.zst --out "$DATA_ROOT"
"$PYTHON_BIN" -B scripts/data.py --archive /downloads/star3d-taiwei-results-v1.tar.zst --out "$DATA_ROOT"
"$PYTHON_BIN" -B scripts/verify_release.py --data-root "$DATA_ROOT" --data-manifest /downloads/FILES.json
```

See [installation](docs/installation.md), [reproduction](docs/reproduction.md),
[data layout](docs/data.md), and [result interpretation](docs/results.md).
The [tool correction map](docs/tool-fixes.md) identifies each prerequisite fix.

The runtime optimizer executes the algorithm code with native EDA feedback.
See [reproduction](docs/reproduction.md) for commands.

## Licensing

Original STAR-3D code is distributed under MIT. Upstream patches, helper code,
libraries, and benchmark RTL retain their original license terms. See
[NOTICE](NOTICE.md), `licenses/`, and notices in individual source files.
